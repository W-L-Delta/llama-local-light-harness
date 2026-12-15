"""搜索结果的解析与清洗：RSS/360 正则抽取、关键词变体、正文摘录抓取。"""
from __future__ import annotations

import html as html_mod
import re
import urllib.parse

from core import htmltext, net


def _clean_snippet(text: str) -> str:
    text = html_mod.unescape(text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\u2002", " ").replace("\u2003", " ")
    return re.sub(r"\s+", " ", text).strip()


def _parse_rss(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for it in re.findall(r"<item>(.*?)</item>", body, re.S):
        t = re.search(r"<title>(.*?)</title>", it, re.S)
        l = re.search(r"<link>(.*?)</link>", it, re.S)
        d = re.search(r"<description>(.*?)</description>", it, re.S)
        title = _clean_snippet(t.group(1)) if t else ""
        link = (l.group(1) if l else "").strip()
        desc = _clean_snippet(d.group(1)) if d else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


CN_STOP = ("请问", "帮我", "查一下", "搜一下", "搜索", "一下", "怎么样", "怎么办",
           "为什么", "什么", "如何", "是否", "最新", "相关", "消息", "新闻")


YEAR_RE = re.compile(r"(?:19|20)\d{2}\s*年?|\d{2,4}\s*年")


def _variants(q: str) -> list[str]:
    """把长查询拆成更容易命中的短关键词组合。"""
    out: list[str] = []

    # 1) 去年份（含「2026年」这种紧跟中文的写法）
    v = YEAR_RE.sub(" ", q)
    v = re.sub(r"\s+", " ", v).strip(" ，,。.!?、")
    if v and v != q:
        out.append(v)

    # 2) 去掉疑问词/口语词
    v2 = v or q
    for w in CN_STOP:
        v2 = v2.replace(w, " ")
    v2 = re.sub(r"\s+", " ", v2).strip()
    if v2 and v2 not in out:
        out.append(v2)

    # 3) 长中文串：取「头 3 字 + 尾 3 字」，例如 黄仁勋离职英伟达 -> 黄仁勋 英伟达
    src = v2 or q
    made = []
    for run in re.findall(r"[\u4e00-\u9fff]{5,}", src):
        made.append(run[:3] + " " + run[-3:])
    if made:
        v3 = src
        for run in re.findall(r"[\u4e00-\u9fff]{5,}", src):
            v3 = v3.replace(run, run[:3] + " " + run[-3:])
        v3 = re.sub(r"\s+", " ", v3).strip()
        if v3 and v3 not in out:
            out.append(v3)
    parts = src.split()
    if len(parts) > 3:
        v3 = " ".join(parts[:3])
        if v3 not in out:
            out.append(v3)
    if len(parts) > 2:
        v4 = " ".join(parts[:2])
        if v4 not in out:
            out.append(v4)

    return [x for x in out if x and x != q][:4]


def _parse_360(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for b in re.findall(r'<li class="res-list.*?</li>', body, re.S):
        t = re.search(r"<h3[^>]*>(.*?)</h3>", b, re.S)
        u = re.search(r'data-mdurl="([^"]+)"', b)
        if not (t and u):
            continue
        title = _clean_snippet(t.group(1))
        link = u.group(1).strip()
        d = re.search(r'class="res-desc"[^>]*>(.*?)</(?:p|div|span)>', b, re.S)
        desc = _clean_snippet(d.group(1)) if d else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


def _excerpt(url: str, limit: int) -> str:
    """抓一页正文并截断，失败返回空串。"""
    try:
        final, ctype, body = net._http_get(url)
    except Exception as exc:  # noqa: BLE001
        return f"（抓取失败：{type(exc).__name__}）"
    is_html = "html" in (ctype or "").lower() or "<html" in body[:2000].lower()
    text = htmltext.extract_main_text(body) if is_html else body
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def _pick_excerpts(picked, want: int, limit: int) -> list[str]:
    """正文摘录：优先不同域名，避免全是同一篇文章的转载。"""
    out: list[str] = []
    used: dict[str, int] = {}
    for title, link, _desc in picked:
        if len(out) >= want:
            break
        try:
            host = urllib.parse.urlsplit(link).netloc.split(":")[0].lower()
        except Exception:  # noqa: BLE001
            host = ""
        if used.get(host, 0) >= 1:      # 同一域名只抓一篇
            continue
        body = _excerpt(link, limit)
        if not body or body.startswith("（抓取失败"):
            continue
        used[host] = used.get(host, 0) + 1
        out.append(f"— {title}\n  {link}\n{body}")
    return out
