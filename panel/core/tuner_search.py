# -*- coding: utf-8 -*-
"""精调搜索空间：参数归一化、候选生成与搜索主循环（依赖注入，无 I/O）。"""
from __future__ import annotations

import math

from core.tuner_metrics import duel_verdict, score_metrics, summarize_probe_rounds
from core.tuner_types import PROBES_VERSION

# ---------------------------------------------------------------------------
#  参数与候选（纯函数）
# ---------------------------------------------------------------------------

def normalized_params(params: dict) -> dict:
    params = params or {}
    return {
        "cpu_moe": bool(params.get("cpu_moe")),
        "n_cpu_moe": max(0, int(params.get("n_cpu_moe") or 0)),
        "moe_cache_mib": max(0, int(params.get("moe_cache_mib") or 0)),
        "moe_cache_cpu_share": str(params.get("moe_cache_cpu_share") or "").strip(),
        "ubatch_size": str(params.get("ubatch_size") or "").strip(),
    }


def _share_value(text) -> float:
    try:
        return round(max(0.0, float(str(text or "").strip() or 0.0)), 4)
    except ValueError:
        return 0.0


def params_key(params: dict) -> tuple:
    p = normalized_params(params)
    ub = p["ubatch_size"] or "512"
    return (p["cpu_moe"], p["n_cpu_moe"], p["moe_cache_mib"],
            _share_value(p["moe_cache_cpu_share"]), ub)


def make_candidate(base: dict, *, nmoe=None, cache=None, ubatch=None, share=None) -> dict:
    """从当前参数派生一个候选；n_cpu_moe 用完所有层时落成 cpu_moe（启动器口径）。"""
    p = normalized_params(base)
    layers = int(base.get("_layers") or 0) if isinstance(base, dict) else 0
    if nmoe is not None:
        n = max(0, int(nmoe))
        if layers and n >= layers:
            p["cpu_moe"] = True
            p["n_cpu_moe"] = 0
        else:
            p["cpu_moe"] = False
            p["n_cpu_moe"] = n
    if cache is not None:
        p["moe_cache_mib"] = max(0, int(cache))
    if ubatch is not None:
        p["ubatch_size"] = str(ubatch)
    if share is not None:
        p["moe_cache_cpu_share"] = str(share)
    return p


def cache_candidates(base_cache: int, headroom_mb: float) -> list[int]:
    """公式初值 → 粗扫 3~4 点：0、1/3、2/3、headroom（256 MiB 对齐向下取整）。"""
    headroom = max(0.0, float(headroom_mb or 0))
    vals = {max(0, int(base_cache or 0))}
    vals.add(0)
    for frac in (1 / 3, 2 / 3, 1.0):
        v = int((headroom * frac) // 256) * 256
        vals.add(max(0, v))
    return sorted(v for v in vals if v >= 0)


def nmoe_candidates(base_nmoe: int, layers: int) -> list[int]:
    layers = max(0, int(layers))
    vals = {max(0, min(layers, int(base_nmoe or 0))), 0, layers // 3, (2 * layers) // 3, layers}
    return sorted(vals)


def nmoe_neighbors(nmoe: int, layers: int) -> list[int]:
    """爬山微调：先 ±1 再 ±2（截到 0..layers）。"""
    out = []
    for d in (1, -1, 2, -2):
        v = int(nmoe) + d
        if 0 <= v <= layers and v not in out:
            out.append(v)
    return out


def ubatch_candidates(base_ubatch: str) -> list[str]:
    base = str(base_ubatch or "").strip() or "512"
    vals = {"256", "512", "1024", "2048"}
    vals.add(base)
    return sorted(vals, key=lambda x: (len(x), x))


def share_candidates(base_share: str) -> list[str]:
    vals = {"0", "0.5", "0.95"}
    if str(base_share or "").strip():
        vals.add(str(base_share).strip())
    return sorted(vals, key=lambda x: _share_value(x))


def _geomean(values) -> float:
    vals_all = list(values)
    vals = [v for v in vals_all if v > 0]
    if not vals or len(vals) != len(vals_all):
        return 0.0
    return math.exp(sum(math.log(v) for v in vals) / len(vals))


def search_params_from_base(base: dict) -> dict:
    """搜索内部统一口径：空 ubatch = 512；空 cpu-share = 0。"""
    p = normalized_params(base)
    if not p["ubatch_size"]:
        p["ubatch_size"] = "512"
    if not p["moe_cache_cpu_share"]:
        p["moe_cache_cpu_share"] = "0"
    return p


# ---------------------------------------------------------------------------
#  搜索主循环（依赖注入：fits / evaluate / duel，便于单测与真实测速共用）
# ---------------------------------------------------------------------------

def run_search(base_params: dict, *, layers: int, moe: bool,
               cache_supported: bool, share_supported: bool,
               headroom_mb: float, ubatch_max: int, max_candidates: int,
               threshold_pct: float, duel_rounds: int,
               fits, evaluate, duel, budget_left, is_cancelled,
               log=lambda msg: None, progress=lambda phase, used: None) -> dict:
    """公式初值 → 粗扫 → 爬山 → 交替 duel → >4% 才采纳。

    ``evaluate(params)`` 返回 ``{"ok", "error", "probes", "metrics"}``（一次会话：启动、
    预热、丢弃首个结果、三类 probe、停止）；``duel(base, cand, rounds)`` 返回
    ``{"ok", "error", "base_rounds": [...], "cand_rounds": [...]}``；``fits(params)``
    返回 ``(bool, reason)``。搜索阶段的 ``evaluate`` 只测 1 轮，噪声由最终 duel 过滤。
    """
    base = search_params_from_base(base_params)
    base_score = 0.0
    base_check = evaluate(base)
    if not base_check.get("ok"):
        prefix = "LoRA 加载失败，已中止精调：" if base_check.get("fatal") else "基线测量失败："
        return {"ok": False, "error": prefix + str(base_check.get("error") or ""),
                "baseline": base, "baseline_score": 0.0}
    base_score = score_metrics(base_check.get("metrics") or {})
    if base_score <= 0:
        return {"ok": False, "error": "基线探针数据不完整（得分 0），无法比较",
                "baseline": base, "baseline_score": 0.0}
    log(f"基线测量完成：得分 {base_score:.2f}")

    current = dict(base)
    current_score = base_score
    used = 0
    evaluated = {params_key(base)}
    seen_invalid: set = set()
    records: list[dict] = []
    stop_reason = ""
    fatal_result = None

    def _stop_now() -> str:
        nonlocal stop_reason
        if is_cancelled():
            stop_reason = "cancelled"
            return "cancelled"
        if not budget_left():
            stop_reason = "time"
            return "time"
        if used >= max_candidates:
            stop_reason = "candidates"
            return "candidates"
        return ""

    def run_phase(label: str, cands: list[dict], phase_key: str) -> None:
        nonlocal current, current_score, used, fatal_result
        progress(phase_key, used)
        best, best_score = current, current_score
        for cand in cands:
            p = search_params_from_base(cand)
            k = params_key(p)
            if k in evaluated or k in seen_invalid:
                continue
            why_stop = _stop_now()
            if why_stop:
                break
            ok, why = fits(p)
            if not ok:
                seen_invalid.add(k)
                log(f"跳过候选 {describe_params(p)}：{why}")
                records.append({"phase": label, "params": p, "ok": False,
                                "skipped": why})
                continue
            used += 1
            progress(phase_key, used)
            log(f"[{used}/{max_candidates}] 测量 {describe_params(p)}（{label}）")
            res = evaluate(p)
            evaluated.add(k)
            if not res.get("ok"):
                if res.get("fatal"):
                    # LoRA 加载失败是环境/配置问题，不是该参数组合不行：立即中止并暴露真实错误
                    fatal_result = {"ok": False, "fatal": True,
                                    "error": "LoRA 加载失败，已中止精调："
                                             + str(res.get("error") or ""),
                                    "baseline": base}
                    return
                records.append({"phase": label, "params": p, "ok": False,
                                "error": str(res.get("error") or "测量失败")})
                log(f"  失败：{res.get('error')}")
                continue
            score = score_metrics(res.get("metrics") or {})
            records.append({"phase": label, "params": p, "ok": True, "score": round(score, 3),
                            "metrics": res.get("metrics") or {}})
            log(f"  得分 {score:.2f}")
            if score > best_score:
                best, best_score = p, score
        if best is not current:
            current, current_score = best, best_score
            log(f"阶段 {label} 暂时领先：{describe_params(current)}（得分 {current_score:.2f}）")

    # 1) moe-cache-mib：0 / 1/3 / 2/3 / headroom
    if moe and cache_supported:
        cands = [make_candidate({**_with_layers(current, layers), "moe_cache_mib": c})
                 for c in cache_candidates(current["moe_cache_mib"], headroom_mb)]
        run_phase("moe-cache", cands, "moe-cache")
        if fatal_result:
            return fatal_result

    # 2) n-cpu-moe：粗扫 0 / 1/3 / 2/3 / layers，再爬山 ±1/±2
    if moe:
        nmoe_now = layers if current["cpu_moe"] else current["n_cpu_moe"]
        cands = [make_candidate({**_with_layers(current, layers), "n_cpu_moe": n})
                 for n in nmoe_candidates(nmoe_now, layers)]
        run_phase("n-cpu-moe", cands, "n-cpu-moe")
        if fatal_result:
            return fatal_result
        nmoe_best = layers if current["cpu_moe"] else current["n_cpu_moe"]
        cands = [make_candidate({**_with_layers(current, layers), "n_cpu_moe": n})
                 for n in nmoe_neighbors(nmoe_best, layers)]
        run_phase("爬坡", cands, "hill-climb")
        if fatal_result:
            return fatal_result

    # 3) ubatch：256/512/1024/2048，且不超过批大小与公式计算缓冲（fits 闸门）。
    # 只给 MoE 搜：实测 dense 全 GPU 在 ub>=512 后 prefill 已平台、加大 ub 只费显存；
    # dense 的自动精调只测基线，跳过这一阶段以免白耗时间/误选更慢的 ub。
    if moe:
        ub_cands = []
        for v in ubatch_candidates(current["ubatch_size"]):
            try:
                iv = int(v)
            except ValueError:
                continue
            if 1 <= iv <= max(1, int(ubatch_max)):
                ub_cands.append(make_candidate(current, ubatch=v))
        run_phase("ubatch", ub_cands, "ubatch")
        if fatal_result:
            return fatal_result

    # 4) 条件项：只在 MoE 且后端支持且启用了 cache 时搜
    if moe and share_supported and current["moe_cache_mib"] > 0:
        cands = [make_candidate(current, share=s) for s in
                 share_candidates(current["moe_cache_cpu_share"])]
        run_phase("cpu-share", cands, "moe-cache-cpu-share")
        if fatal_result:
            return fatal_result

    winner = current
    winner_score = current_score
    result = {
        "ok": True, "baseline": base, "baseline_score": round(base_score, 3),
        "search_winner": winner, "search_winner_score": round(winner_score, 3),
        "winner": base, "accepted": False, "delta_pct": 0.0,
        "verdict": {}, "records": records, "used": used,
        "stop_reason": stop_reason, "probes": {"version": PROBES_VERSION},
        "baseline_probes": base_check.get("probes") or {},
    }
    if params_key(winner) == params_key(base) or winner_score <= base_score:
        result["reason"] = "公式基线已足够好（搜索阶段没有找到更快的候选）"
        log(result["reason"])
        return result

    # 最终必须重新测基线和赢家，不能沿用筛选阶段的数字
    if is_cancelled():
        result["reason"] = "已取消，未进入最终复测"
        return result
    if not budget_left():
        result["reason"] = "时间预算用完，未进入最终复测；保留公式基线"
        return result
    progress("duel", used)
    log(f"进入最终复测：赢家 {describe_params(winner)} 对 基线 {describe_params(base)}，"
        f"交替 {duel_rounds} 轮")
    try:
        dv = duel(base, winner, max(1, int(duel_rounds)))
    except Exception as exc:  # noqa: BLE001
        dv = {"ok": False, "error": str(exc)}
    if not dv.get("ok"):
        if dv.get("fatal"):
            result.update({"ok": False, "fatal": True,
                           "error": "LoRA 加载失败，已中止精调："
                                    + str(dv.get("error") or "")})
            return result
        result["reason"] = "最终复测失败：" + str(dv.get("error") or "未知错误")
        log(result["reason"])
        return result
    verdict = duel_verdict(dv.get("base_rounds") or [], dv.get("cand_rounds") or [],
                           threshold_pct)
    result["verdict"] = verdict
    result["winner"] = winner if verdict["accepted"] else base
    result["accepted"] = bool(verdict["accepted"])
    result["delta_pct"] = verdict["delta_pct"]
    result["reason"] = verdict["reason"]
    result["probes"] = {
        "version": PROBES_VERSION,
        "baseline": summarize_probe_rounds(dv.get("base_rounds") or []),
        "winner": summarize_probe_rounds(dv.get("cand_rounds") or []),
    }
    result["duel_rounds"] = verdict.get("rounds", 0)
    log(result["reason"])
    return result


def _with_layers(params: dict, layers: int) -> dict:
    p = dict(params)
    p["_layers"] = layers
    return p


def describe_params(params: dict) -> str:
    p = normalized_params(params)
    nmoe = "all" if p["cpu_moe"] else str(p["n_cpu_moe"])
    share = p["moe_cache_cpu_share"] or "默认"
    ub = p["ubatch_size"] or "默认"
    return (f"n-cpu-moe={nmoe}, moe-cache={p['moe_cache_mib']}MiB, "
            f"cpu-share={share}, ubatch={ub}")
