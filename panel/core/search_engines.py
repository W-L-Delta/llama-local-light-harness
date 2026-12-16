"""搜索引荐池与引擎健康度：provider 链、熔断记录、按引擎翻页抓取（RSS/360/provider）。"""
from __future__ import annotations

import time
import urllib.parse

from core import net, providers
from core.search_parse import _parse_360, _parse_rss
from core.webconf import WEB


def _fetch_360_pool(query: str, pages: int) -> tuple[list[tuple[str, str, str]], str]:
    q = urllib.parse.quote(query)
    seen: set[str] = set()
    pool: list[tuple[str, str, str]] = []
    final = ""
    errors: list[str] = []
    got = False
    for idx in range(max(1, int(pages))):
        url = f"https://www.so.com/s?q={q}&pn={idx + 1}"
        try:
            final_url, _ctype, body = net._http_get(url)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}"[:160])
            continue
        got = True
        if not final:
            final = final_url
        for row in _parse_360(body, 10):
            key = row[1].split("#")[0].split("?")[0]
            if key in seen:
                continue
            seen.add(key)
            pool.append(row)
    if not got and not pool:
        # 全部分页都请求失败：必须抛出原因，调用方才能区分「网络故障」和「没有结果」
        detail = "；".join(errors[-2:]) or "无响应"
        raise RuntimeError(f"360 请求失败：{detail}")
    return pool, final


_ENGINE_STATE: dict = {}   # 引擎健康度：fails / until(冷却到什么时候) / ok


def engine_pool() -> list[str]:
    """主引擎 + 兜底，去重后组成引擎池。"""
    main = str(WEB.get("engine") or "bing").strip().lower()
    fb = str(WEB.get("fallback") or "").strip().lower()
    pool = [main] if main else []
    if fb and fb not in ("none", "off", "") and fb not in pool:
        pool.append(fb)
    return pool


PROVIDER_LABELS = {
    "bing": "Bing",
    "360": "360",
    **providers.LABELS,
}


def engine_label_of(name: str) -> str:
    """引擎 / provider 的展示名。"""
    key = str(name or "").strip().lower()
    return PROVIDER_LABELS.get(key, str(name or "未知"))


def provider_chain(query: str = "") -> list[str]:
    """按优先级排出一条搜索链：

    自建 SearXNG → 自定义 JSON API → 垂类定向（百科/GitHub/arXiv/HN）→ 网页引擎主/兜底。
    没配前两级时，行为与旧版完全一致（只有 bing / 360）。
    """
    chain: list[str] = []
    chain += providers.configured()
    chain += providers.vertical_hits(query or "")
    chain += engine_pool()
    seen: set[str] = set()
    out: list[str] = []
    for name in chain:
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def engine_ready(name: str) -> bool:
    st = _ENGINE_STATE.get(name) or {}
    return float(st.get("until", 0)) <= time.time()


def engine_note(name: str, ok: bool, error: str = "") -> None:
    """记录一次成败；连续失败达到阈值就冷却一段时间（熔断）。

    error：这次失败的简短原因（给控制台看，比如「SearXNG 403：settings.yml 未开 json」）。
    成功时清掉，避免界面一直挂着旧错误。
    """
    st = _ENGINE_STATE.setdefault(name, {"fails": 0, "until": 0.0, "ok": 0})
    st["lastAt"] = time.time()
    if ok:
        st["fails"] = 0
        st["until"] = 0.0          # 恢复正常就解除熔断
        st["ok"] = int(st.get("ok", 0)) + 1
        st.pop("lastError", None)
        return
    st["lastError"] = str(error or "")[:160]
    st["fails"] = int(st.get("fails", 0)) + 1
    limit = max(1, int(WEB.get("engine_fail_limit", 2)))
    if st["fails"] >= limit:
        st["until"] = time.time() + float(WEB.get("engine_cooldown", 300))
        st["fails"] = 0


def engine_status() -> dict:
    """引擎健康度：成功数 / 连续失败 / 是否熔断 / 最后一次失败的原因。

    SearXNG 即使**没配置**也会带一条 ``configured: False`` 的记录，
    否则控制台上「搜不到」和「根本没配」看起来一样。
    """
    now = time.time()
    out = {}
    chain = set(provider_chain(""))
    # 也要带上「有过健康记录但当前查询链里没有」的引擎（wiki/arxiv/hn 只在命中意图时才进链），
    # 否则它们的失败原因在界面上永远看不到。
    for name in sorted(chain | set(_ENGINE_STATE) | {"searxng"}):
        st = _ENGINE_STATE.get(name) or {}
        left = float(st.get("until", 0)) - now
        entry = {"ok": int(st.get("ok", 0)), "fails": int(st.get("fails", 0)),
                 "cooling": left > 0, "left": int(left) if left > 0 else 0,
                 # searxng 需要填地址，其它引擎是内置的
                 "configured": (name != "searxng") or (name in chain)}
        if st.get("lastError"):
            entry["lastError"] = st["lastError"]
        out[name] = entry
    return out


def _fetch_pool(query: str, pages: int, engine: str | None = None,
                note: bool = True, with_engine: bool = False):
    """按引擎翻多页抓候选（每页 10 条），按 URL 去重。

    默认返回 ``(rows, final_url)``；``with_engine=True`` 时多返回一个真实引擎名
    （调用方需要显示来源时用，别再拿 final_url 当引擎名）。
    """
    def _ret(rows, final, name):
        if with_engine:
            return rows, final, name
        return rows, final

    def _one(eng: str) -> tuple[list[tuple[str, str, str]], str]:
        if eng == "360":
            return _fetch_360_pool(query, pages)
        if eng in providers.PROVIDERS:
            # provider 只返回结果行、没有可展示的落地页；引擎名由上层补
            return providers.fetch(eng, query, max(10, int(pages) * 10)), ""
        q = urllib.parse.quote(query)
        seen: set[str] = set()
        rows: list[tuple[str, str, str]] = []
        final = ""
        got = False
        last_error = ""
        for idx in range(max(1, int(pages))):
            url = f"https://cn.bing.com/search?format=rss&q={q}&first={1 + idx * 10}"
            try:
                final_url, _ctype, body = net._http_get(url)
            except Exception as exc:  # noqa: BLE001
                # 以前这里引用的是 web_search.scan() 里的局部 last_error，直接 NameError
                last_error = f"{type(exc).__name__}: {exc}"[:160]
                continue
            got = True
            if not final:
                final = final_url
            for row in _parse_rss(body, 10):
                key = row[1].split("#")[0]
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
        if not got and not rows:
            raise RuntimeError(f"{eng} 请求失败：{last_error or '无响应'}")
        return rows, final

    if engine:
        # 显式指定引擎：按池里的一员看待，同样记健康
        name = str(engine).lower()
        try:
            rows, final = _one(name)
        except Exception as exc:  # noqa: BLE001
            if note:
                engine_note(name, False, str(exc))
            raise
        if note:
            engine_note(name, bool(rows))
        return _ret(rows, final, name)

    names = engine_pool() or ["bing"]
    last_exc = None
    for name in names:
        if not engine_ready(name):
            continue                      # 熔断中，直接跳过
        try:
            rows, final = _one(name)
        except Exception as exc:  # noqa: BLE001
            if note:
                engine_note(name, False, str(exc))
            last_exc = exc
            continue
        if rows:
            if note:
                engine_note(name, True)
            return _ret(rows, final, name)
        if note:
            engine_note(name, False, "有响应但没有结果")   # 有响应但没结果，也算不健康
    if last_exc is not None:
        raise last_exc
    return _ret([], "", "")
