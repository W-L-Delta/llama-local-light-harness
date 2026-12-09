"""搜索结果融合主流程：缓存、相关性打分、RRF 融合与 web_search()。

结果解析/清洗在 core.search_parse，引擎池与健康度/熔断在 core.search_engines；
本模块从两个子模块显式 import 需要复用的名字，保持原有对外接口不变。
"""
from __future__ import annotations

import concurrent.futures
import re
import time
import urllib.parse

from core import net
from core.search_engines import (
    _ENGINE_STATE,          # noqa: F401  保留为 core.search 属性：测试与调用方直接访问
    _fetch_pool,
    engine_label_of,
    engine_note,
    engine_ready,
    engine_status,          # noqa: F401  保留：调用方从 core.search 导入
    provider_chain,
)
from core.search_parse import _parse_html, _parse_rss, _pick_excerpts, _variants
from core.webconf import WEB


_SEARCH_CACHE: dict[str, tuple[float, str]] = {}


def clear_search_cache() -> None:
    _SEARCH_CACHE.clear()
SEARCH_CACHE_TTL = 600          # 同一查询 10 分钟内复用，减少被限流
RELEVANCE_FLOOR = 0.34          # 低于此值认为结果不可信


def _query_tokens(query: str) -> set[str]:
    tokens = {w.lower() for w in re.findall(r"[a-z0-9_.+#-]{2,}", query.lower())}
    # 中文按标点/空格切成词块，只在块内做 bigram，避免生成跨词伪 token
    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        if len(run) == 1:
            tokens.add(run)
            continue
        for i in range(len(run) - 1):
            tokens.add(run[i:i + 2])
    return tokens


def _row_score(query: str, row: tuple[str, str, str]) -> float:
    tokens = _query_tokens(query)
    if not tokens:
        return 1.0
    blob = " ".join(row).lower()
    return sum(1 for t in tokens if t in blob) / len(tokens)


def _filter_rows(query: str, rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """丢掉与该行内容无关的条目，同一域名最多留 2 条。"""
    scored = [(_row_score(query, r), i, r) for i, r in enumerate(rows)]
    keep = [x for x in scored if x[0] >= 0.20]
    if not keep:
        # 一条都不达标时保留得分最高的几条，让上层按 _relevance 决定要不要用，
        # 而不是直接丢掉（同义改写常被判低分但其实是正确答案）
        keep = sorted(scored, key=lambda x: -x[0])[:3]
        if keep and keep[0][0] <= 0:
            return []
    keep.sort(key=lambda x: (-x[0], x[1]))
    seen: dict[str, int] = {}
    out = []
    for _score, _i, r in keep:
        try:
            host = urllib.parse.urlsplit(r[1]).netloc.split(":")[0]
        except Exception:  # noqa: BLE001
            host = ""
        if seen.get(host, 0) >= 2:
            continue
        seen[host] = seen.get(host, 0) + 1
        out.append(r)
    return out


def _relevance(query: str, rows: list[tuple[str, str, str]]) -> float:
    tokens = _query_tokens(query)
    if not tokens or not rows:
        return 0.0
    blob = " ".join(f"{t} {u} {s}" for t, u, s in rows).lower()
    hit = sum(1 for t in tokens if t in blob)
    return hit / len(tokens)


def _rrf_merge(rankings: list[list[tuple[str, str, str]]], k: int = 60) -> list[tuple[str, str, str]]:
    """Reciprocal Rank Fusion：score = Σ 1/(k + 排名)。

    多个引擎的排序各自有效但不可比，RRF 只用「名次」就能稳定融合，
    比直接拼接或按各自分数相加更鲁棒。
    """
    scores: dict[str, float] = {}
    keep: dict[str, tuple[str, str, str]] = {}
    for rows in rankings:
        for rank, row in enumerate(rows, 1):
            key = row[1].split("#")[0]
            keep.setdefault(key, row)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    order = sorted(scores, key=lambda u: scores[u], reverse=True)
    return [keep[u] for u in order]


def _fetch_rows(query: str, n: int) -> tuple[list[tuple[str, str, str]], str]:
    """先试 RSS，再试 HTML；两个市场各一次。返回 (rows, 最终 URL)。"""
    q = urllib.parse.quote(query)
    attempts = [
        ("https://cn.bing.com/search?format=rss&q=" + q, "rss"),
        ("https://www.bing.com/search?format=rss&q=" + q, "rss"),
        ("https://cn.bing.com/search?q=" + q + "&count=" + str(n + 3), "html"),
    ]
    best: tuple[list[tuple[str, str, str]], str] = ([], "")
    for url, kind in attempts:
        try:
            final, _ctype, body = net._http_get(url)
        except Exception:  # noqa: BLE001
            continue
        rows = _parse_rss(body, n) if kind == "rss" else _parse_html(body, n)
        if rows and (not best[0] or len(rows) > len(best[0])):
            best = (rows, final)
        if rows and _relevance(query, rows) >= RELEVANCE_FLOOR:
            return rows, final
    return best


def _evict_cache() -> None:
    """清理过期与超量条目。

    并发搜索时另一个线程可能刚好删掉候选键，`pop(next(iter(...)))` 会抛 KeyError
    让整次搜索 500（审计 P2-5）；这里用 `pop(key, None)` + 空表兜底。
    """
    now = time.time()
    for key in [k for k, v in list(_SEARCH_CACHE.items()) if now - v[0] > SEARCH_CACHE_TTL]:
        _SEARCH_CACHE.pop(key, None)
    while len(_SEARCH_CACHE) > 64:
        oldest = next(iter(_SEARCH_CACHE), None)
        if oldest is None:
            break
        _SEARCH_CACHE.pop(oldest, None)


def web_search(query: str, count: int = 5) -> str:
    q = (query or "").strip()
    if not q:
        raise ValueError("搜索词为空")
    n = max(1, min(int(count or 5), int(WEB.get("max_results", 5))))
    pages = max(1, int(WEB.get("scan_pages", 3)))

    # 缓存 key 必须包含影响结果的参数，否则改 count / 引擎池后会命中旧结果
    cache_key = "|".join([
        q, str(n), str(pages), ",".join(provider_chain(q)),
        "1" if WEB.get("jina", True) else "0",
        "1" if WEB.get("site_api", True) else "0",
        str(WEB.get("searxng") or ""), str(WEB.get("custom_api") or ""),
    ])
    cached = _SEARCH_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < SEARCH_CACHE_TTL:
        return cached[1]
    # 顺手清理过期条目与超量条目，避免长跑进程内存只涨不降
    if len(_SEARCH_CACHE) > 64:
        _evict_cache()

    engines = provider_chain(q) or ["bing"]
    cooled = [e for e in engines if not engine_ready(e)]
    engines = [e for e in engines if engine_ready(e)]
    if not engines:                     # 全都在熔断：这次照旧试一遍
        engines = provider_chain(q) or ["bing"]
        cooled = []

    budget = float(WEB.get("search_budget", 90) or 90)
    deadline = time.time() + budget

    def scan(engine: str) -> dict:
        """单个引擎：主查询 + 若干关键词变体，返回该引擎最好的一批结果。"""
        best = {"rows": [], "final": "", "score": 0.0, "query": q, "pool": 0}
        tried: list[str] = []
        last_error = ""
        responded = False          # 该引擎是否至少成功完成过一次请求
        for k, alt in enumerate([q] + _variants(q)):
            if best["score"] >= RELEVANCE_FLOOR:
                break
            if time.time() > deadline:
                break
            if k:
                time.sleep(0.4)
            tried.append(alt)
            try:
                pool_rows, final = _fetch_pool(alt, pages if not k else max(1, pages - 1),
                                               engine, note=False)
            except Exception as exc:  # noqa: BLE001
                if not last_error:
                    last_error = f"{engine}: {type(exc).__name__}: {exc}"[:160]
                continue
            responded = True
            kept = _filter_rows(alt, pool_rows)
            sc = _relevance(alt, kept) if kept else 0.0
            if kept and sc > best["score"]:
                best = {"rows": kept, "final": final, "score": sc, "query": alt, "pool": len(pool_rows)}
        return {"engine": engine, **best, "tried": tried,
                "error": last_error, "responded": responded}

    # 引擎并行：谁慢都不拖累其它引擎
    results: list[dict] = []
    if len(engines) == 1:
        results = [scan(engines[0])]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(engines))) as pool:
            for item in pool.map(scan, engines):
                results.append(item)

    for item in results:
        # 把引擎这次失败的原因一起交给健康度：控制台「最后错误」才有内容可看。
        # 以前只传 bool(rows)，失败原因（网络/反爬/401…）到 engine_status 就丢了，
        # 用户只能看到「失败 1 次」却不知道原因（审计 P2-25）。
        err = str(item.get("error") or "")
        if not item["rows"] and not err:
            err = "有响应但没有结果"
        engine_note(item["engine"], bool(item["rows"]), err)
    tried_queries: list[str] = [tq for item in results for tq in item["tried"]]

    # RRF 融合：score = Σ 1/(k + 排名)，k 取 60（业界常用）
    rankings = [item["rows"] for item in results if item["rows"]]
    fused = _rrf_merge(rankings) if rankings else []
    fused_score = _relevance(q, fused) if fused else 0.0

    best = {"rows": [], "final": "", "score": 0.0, "engine": "", "query": q, "pool": 0}
    if fused and fused_score >= RELEVANCE_FLOOR:
        # 用融合结果；引擎归属取贡献最大的那个
        top_url = fused[0][1].split("#")[0]
        owner = ""
        for item in results:
            if any(r[1].split("#")[0] == top_url for r in item["rows"][:(n * 2)]):
                owner = item["engine"]
                break
        best = {"rows": fused, "final": (results[0]["final"] if results else ""),
                "score": fused_score, "engine": owner or (results[0]["engine"] if results else ""),
                "query": q, "pool": sum(item["pool"] for item in results)}
    else:
        # 融合后仍不够相关：退回「单引擎最好成绩」，保持旧行为
        for item in sorted(results, key=lambda x: x["score"], reverse=True):
            if item["rows"]:
                best = {"rows": item["rows"], "final": item["final"], "score": item["score"],
                        "engine": item["engine"], "query": item["query"], "pool": item["pool"]}
                break

    if not best["rows"] or best["score"] < RELEVANCE_FLOOR:
        tried = "、".join(dict.fromkeys(tried_queries))
        errs = [e for e in (item.get("error") for item in results) if e]
        responded = any(item.get("responded") for item in results)
        if results and not responded and errs:
            # 所有引擎都失败：这是网络/反爬故障，不能告诉模型"网上没有"
            raise ValueError("搜索引擎全部失败（网络或反爬故障，不是「网上没有」）："
                             + "；".join(str(e)[:100] for e in errs[:2]))
        text = (f"搜索：{q}\n"
                f"（已尝试「{tried}」，引擎有响应但没有足够相关的内容；结果已丢弃。"
                f"建议换「主体 事件」两个词再试，或直接说明无法核实）")
        _SEARCH_CACHE[cache_key] = (time.time(), text)
        return text

    picked = best["rows"][:n]
    label = engine_label_of(best["engine"])
    lines = []
    if best["query"] != q:
        lines.append(f"（原查询「{q}」相关性不足，已自动改用「{best['query']}」重试）")
    if best["engine"] != engines[0]:
        lines.append(f"（{engine_label_of(engines[0])} 无可用结果，已自动切到 {label}）")
    if cooled:
        cooled_note = "、".join(engine_label_of(c) for c in cooled)
        lines.append(f"（{cooled_note} 连续失败已临时停用，稍后自动恢复）")
    used = "、".join(dict.fromkeys([engine_label_of(x["engine"]) for x in results if x["rows"]]))
    fused_note = f"{used} 融合" if len([x for x in results if x["rows"]]) > 1 else label
    lines.append(f"搜索：{best['query']}（{fused_note}，候选 {best['pool']} 条，采用 {len(picked)} 条）")
    src = best["final"] or f"（{label} 接口）"
    lines.append(f"来源：{src}")
    lines.append("")
    for i, (title, link, desc) in enumerate(picked, 1):
        lines.append(f"{i}. {title}")
        lines.append(f"   {link}")
        if desc:
            lines.append(f"   {desc[:220]}")

    want = max(0, min(int(WEB.get("fetch_pages", 2)), len(picked)))
    if want:
        excerpts = _pick_excerpts(picked, want, int(WEB.get("fetch_chars", 1600)))
        if excerpts:
            lines.append("")
            lines.append("【正文摘录】")
            lines.extend(excerpts)
            lines.append("")

    text = "\n".join(lines).rstrip()
    _SEARCH_CACHE[cache_key] = (time.time(), text)
    return text
