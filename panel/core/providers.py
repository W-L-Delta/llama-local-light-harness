"""搜索 provider 层：自建 SearXNG、自定义 JSON API、垂类公开接口。

设计原则
--------
- 本模块只负责「一次查询 → [(title, url, snippet), ...]」；
  失败一律抛 RuntimeError，让上层区分「网络/配置故障」和「确实没结果」。
- **不 import core.search**，避免循环依赖；健康度/熔断/缓存都由上层
  （``core.search.engine_note`` / ``engine_ready``）统一处理。
- 所有 provider 都可以用 ``core.net._http_get`` 打桩，便于测试。

支持的 provider
---------------
``searxng``  自建 SearXNG（零 key，本地优先）。需要 settings.yml 里
             ``search.formats`` 含 ``json``，否则 ``format=json`` 会 403。
``custom``   用户自填的 JSON 搜索接口：URL 模板里 ``{q}`` / ``{n}`` 会被替换，
             可选 ``custom_api_headers`` 传鉴权头（``Name: value; Name2: value2``）。
``wiki``     Wikipedia 搜索 API（意图命中「百科/是什么/定义」时）。
``github``   GitHub 仓库搜索（意图命中「仓库/代码/开源」时）。
``arxiv``    arXiv Atom 接口（意图命中「论文/预印本」时）。
``hn``       Hacker News(Algolia)（意图命中「Hacker News/技术新闻」时）。
"""
from __future__ import annotations

import html as html_mod
import json
import re
import urllib.parse

from core import net
from core.webconf import WEB

Row = tuple[str, str, str]


# --------------------------------------------------------------------------
# 通用解析
# --------------------------------------------------------------------------
def _clean(text) -> str:
    text = html_mod.unescape(str(text or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _url_ok(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://")


def rows_from_payload(payload, n: int) -> list[Row]:
    """从任意「结果列表」形状的 JSON 里取 (title, url, snippet)。

    容忍：裸数组；``results`` / ``data`` / ``items`` / ``hits``；
    ``web: {results: [...]}``；``value: [...]``（Bing 风格）。
    """
    items = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("results", "data", "items", "hits", "value", "web", "entries"):
            val = payload.get(key)
            if isinstance(val, list):
                items = val
                break
            if isinstance(val, dict):
                for inner in ("results", "items", "value", "entries"):
                    if isinstance(val.get(inner), list):
                        items = val[inner]
                        break
                if items:
                    break
    out: list[Row] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        link = item.get("url") or item.get("link") or item.get("html_url") or item.get("href")
        title = item.get("title") or item.get("name") or item.get("full_name") or ""
        snippet = (item.get("content") or item.get("snippet") or item.get("description")
                   or item.get("story_text") or item.get("summary") or item.get("text") or "")
        link = str(link or "").strip()
        if not _url_ok(link):
            continue
        out.append((_clean(title)[:160], link, _clean(snippet)[:400]))
        if len(out) >= n:
            break
    return out


def _json_body(body: str, who: str):
    try:
        return json.loads(body)
    except ValueError:
        raise RuntimeError(f"{who} 返回的不是 JSON（检查地址/鉴权，或接口是否改版）") from None


# 每个引擎可以有自己的超时：timeout_<engine> > 全局 [web] timeout > 15，夹在 2..120 秒。
# 为什么需要：SearXNG 是本机的、应当快失败（默认 8s）；而 arXiv/Wikipedia 走公网，
# 共用一个大超时会让"某个慢引擎"拖住整条链。

def engine_timeout(engine: str) -> float:
    raw = WEB.get(f"timeout_{engine}")
    if raw in (None, ""):
        raw = WEB.get("timeout", 15)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        val = 15.0
    return max(2.0, min(120.0, val))


def is_loopback(url: str) -> bool:
    """用户自己填的本机端点（127.0.0.1 / localhost）要放行 SSRF 拦截。"""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    except ValueError:
        return False
    return host in ("localhost", "::1") or host.startswith("127.")


# --------------------------------------------------------------------------
# SearXNG
# --------------------------------------------------------------------------
def searxng_base() -> str:
    return str(WEB.get("searxng") or "").strip().rstrip("/")


def searxng_fetch(query: str, n: int) -> list[Row]:
    base = searxng_base()
    if not base:
        raise RuntimeError("未配置 SearXNG 地址")
    url = (f"{base}/search?q={urllib.parse.quote(query)}"
           f"&format=json&safesearch=0&language=auto")
    try:
        _final, _ctype, body = net._http_get(
            url, timeout=engine_timeout("searxng"), trusted_local=is_loopback(base))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"SearXNG 请求失败：{type(exc).__name__}: {exc}"[:200]) from exc
    rows = rows_from_payload(_json_body(body, "SearXNG"), n)
    if not rows:
        raise RuntimeError("SearXNG 没有返回结果")
    return rows


# --------------------------------------------------------------------------
# 自定义 JSON API
# --------------------------------------------------------------------------
def custom_template() -> str:
    return str(WEB.get("custom_api") or "").strip()


def custom_headers() -> dict:
    raw = str(WEB.get("custom_api_headers") or "").strip()
    out: dict[str, str] = {}
    for part in re.split(r"[;\n]+", raw):
        if ":" not in part:
            continue
        key, value = part.split(":", 1)
        key = key.strip()
        if key:
            out[key] = value.strip()
    return out


def custom_fetch(query: str, n: int) -> list[Row]:
    tpl = custom_template()
    if not tpl:
        raise RuntimeError("未配置自定义搜索 API 地址")
    quoted = urllib.parse.quote(query)
    url = (tpl.replace("{q}", quoted)
              .replace("{query}", quoted)
              .replace("{n}", str(max(1, n))))
    if "{q}" not in tpl and "{query}" not in tpl:
        # 模板里没有占位符时，退化成把查询词拼到末尾，避免「配了却永远搜同一个词」
        url += ("&" if "?" in url else "?") + "q=" + quoted
    try:
        _final, _ctype, body = net._http_get(
            url, timeout=engine_timeout("custom"), headers=custom_headers())
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"自定义搜索 API 请求失败：{type(exc).__name__}: {exc}"[:200]) from exc
    rows = rows_from_payload(_json_body(body, "自定义搜索 API"), n)
    if not rows:
        raise RuntimeError("自定义搜索 API 没有返回可用结果（需要 JSON 数组，或 results/items/data 字段）")
    return rows


# --------------------------------------------------------------------------
# 垂类公开接口（按查询意图路由）
# --------------------------------------------------------------------------
_WIKI_HINT = re.compile(r"百科|维基|wiki|是谁|是什么|什么是|定义|词条|who\s+is|what\s+is|definition", re.I)
_GITHUB_HINT = re.compile(r"github|仓库|源码|源代码|开源项目|\brepo\b|\bcode\b|\blibrary\b|\bsdk\b", re.I)
_ARXIV_HINT = re.compile(r"arxiv|论文|预印本|\bpaper\b|preprint|文献|paper\b", re.I)
_HN_HINT = re.compile(r"hacker\s*news|\bhn\b|技术新闻|科技新闻", re.I)
_CJK = re.compile(r"[\u4e00-\u9fff]")


def vertical_hits(query: str) -> list[str]:
    """按查询意图挑垂类通道；最多两个，避免把超时叠加起来。"""
    q = query or ""
    hits: list[str] = []
    if _WIKI_HINT.search(q):
        hits.append("wiki")
    if _GITHUB_HINT.search(q):
        hits.append("github")
    if _ARXIV_HINT.search(q):
        hits.append("arxiv")
    if _HN_HINT.search(q):
        hits.append("hn")
    return hits[:2]


def wiki_fetch(query: str, n: int) -> list[Row]:
    lang = "zh" if _CJK.search(query) else "en"
    url = ("https://%s.wikipedia.org/w/api.php?action=query&list=search&srsearch=%s"
           "&format=json&srlimit=%d&utf8=1" % (lang, urllib.parse.quote(query), max(1, n)))
    try:
        _final, _ctype, body = net._http_get(url, timeout=engine_timeout("wiki"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Wikipedia 请求失败：{type(exc).__name__}: {exc}"[:200]) from exc
    payload = _json_body(body, "Wikipedia")
    rows: list[Row] = []
    for item in ((payload or {}).get("query") or {}).get("search") or []:
        title = str(item.get("title") or "")
        if not title:
            continue
        link = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
        rows.append((title, link, _clean(item.get("snippet"))))
        if len(rows) >= n:
            break
    if not rows:
        raise RuntimeError("Wikipedia 没有返回结果")
    return rows


def github_fetch(query: str, n: int) -> list[Row]:
    url = ("https://api.github.com/search/repositories?q=%s&per_page=%d"
           % (urllib.parse.quote(query), max(1, n)))
    try:
        _final, _ctype, body = net._http_get(
            url, timeout=engine_timeout("github"),
            headers={"Accept": "application/vnd.github+json"})
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"GitHub 请求失败：{type(exc).__name__}: {exc}"[:200]) from exc
    rows = rows_from_payload(_json_body(body, "GitHub"), n)
    if not rows:
        raise RuntimeError("GitHub 没有返回仓库")
    return rows


_ATOM_ENTRY = re.compile(
    r"<entry>(.*?)</entry>", re.S)
_ATOM_TITLE = re.compile(r"<title>(.*?)</title>", re.S)
_ATOM_ID = re.compile(r"<id>(.*?)</id>", re.S)
_ATOM_SUM = re.compile(r"<summary>(.*?)</summary>", re.S)


def arxiv_fetch(query: str, n: int) -> list[Row]:
    url = ("http://export.arxiv.org/api/query?search_query=all:%s&max_results=%d"
           % (urllib.parse.quote(query), max(1, n)))
    try:
        _final, _ctype, body = net._http_get(url, timeout=engine_timeout("arxiv"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"arXiv 请求失败：{type(exc).__name__}: {exc}"[:200]) from exc
    rows: list[Row] = []
    for block in _ATOM_ENTRY.findall(body or ""):
        title = _ATOM_TITLE.search(block)
        ident = _ATOM_ID.search(block)
        summary = _ATOM_SUM.search(block)
        link = (ident.group(1).strip() if ident else "")
        if not _url_ok(link):
            continue
        rows.append((_clean(title.group(1) if title else "")[:160], link,
                     _clean(summary.group(1) if summary else "")[:400]))
        if len(rows) >= n:
            break
    if not rows:
        raise RuntimeError("arXiv 没有返回论文")
    return rows


def hn_fetch(query: str, n: int) -> list[Row]:
    url = ("https://hn.algolia.com/api/v1/search?query=%s&hitsPerPage=%d"
           % (urllib.parse.quote(query), max(1, n)))
    try:
        _final, _ctype, body = net._http_get(url, timeout=engine_timeout("hn"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Hacker News 请求失败：{type(exc).__name__}: {exc}"[:200]) from exc
    payload = _json_body(body, "Hacker News")
    rows = rows_from_payload(payload, n)
    if not rows:
        # 纯讨论帖没有 url，用 HN 条目页兜底
        for hit in (payload or {}).get("hits") or []:
            oid = hit.get("objectID")
            if oid:
                rows.append((_clean(hit.get("title"))[:160],
                             f"https://news.ycombinator.com/item?id={oid}",
                             _clean(hit.get("story_text"))[:400]))
            if len(rows) >= n:
                break
    if not rows:
        raise RuntimeError("Hacker News 没有返回结果")
    return rows


# --------------------------------------------------------------------------
# 注册表
# --------------------------------------------------------------------------
PROVIDERS = {
    "searxng": searxng_fetch,
    "custom": custom_fetch,
    "wiki": wiki_fetch,
    "github": github_fetch,
    "arxiv": arxiv_fetch,
    "hn": hn_fetch,
}

LABELS = {
    "searxng": "SearXNG",
    "custom": "自定义 API",
    "wiki": "Wikipedia",
    "github": "GitHub",
    "arxiv": "arXiv",
    "hn": "Hacker News",
}


def fetch(name: str, query: str, n: int) -> list[Row]:
    fn = PROVIDERS.get(str(name or "").lower())
    if fn is None:
        raise RuntimeError(f"未知 provider：{name}")
    return fn(query, n)


def configured() -> list[str]:
    """用户显式配置过的 provider（按优先级）。"""
    out = []
    if searxng_base():
        out.append("searxng")
    if custom_template():
        out.append("custom")
    return out
