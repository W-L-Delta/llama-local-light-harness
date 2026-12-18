# -*- coding: utf-8 -*-
"""一键精调（CEN-03/CEN-04/CEN-05）：预热、三类 probe、交替 duel、坐标搜索与写回。

设计约束（来自 2026-12-17 评估报告）：

* 不新增 llama-bench 依赖：用临时端口起候选 llama-server，走 ``/completion`` 测速；
* 每次会话先丢弃 2 次 completion 预热（时钟/缓存/热降频），并丢弃第一个正式结果；
* 三类 probe：短问答、长上下文续写、工具调用多轮；长上下文按当前上下文比例裁剪；
* 基线与候选**交替**测 ≥3 轮，配对中位数领先 >4% 才写回；否则保留公式基线；
* 只搜索 ``moe-cache-mib`` / ``n-cpu-moe`` / ``ubatch``，条件项 ``moe-cache-cpu-share``；
* 候选先过显存/内存闸门，不过不进测速；启动失败/OOM/日志溢出直接丢弃；
* Windows 结束候选用 ``terminate()`` + 等待退出（不照搬上游 SIGINT 崩溃路径）；
* 窗口里改参数用一次性临时 conf + 启动器 ``-PrintArgs``，不写正式配置，测完即删；
* 精调期间暂停保活、停掉正在运行的 llama-server（释放显存），结束后恢复。
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from config import (CONF, HEADER_RE, KV_RE, ROOT, cfg_get, parse_conf,
                    resolve_path)
from core import tuner_cache
from core.engram import budget as engram_budget
from core.llama_bin import server_info
from core.panelhwinfo import decode_bytes, gpu_info
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN, log as panel_log
from core.proc_panel import http_json
from core.proc_pool import (pool_cfg, pool_instance_cmd, port_in_use,
                            stop_pool_instance)
from core.proc_server import (control_cmd, health, keepalive_state,
                              launcher_cmd, server_port, set_keepalive)
from core.recommend import (compute_buffer_mb, gpu_share, kv_cache_mb,
                            moe_ram_budget, mtp_mb, need_mb)
from core.tuning import apply_recommend, hardware_snapshot
from models import all_roles, as_int, build_models, card_settings, gguf_meta, image_size

PROBES_VERSION = "v2:short200-long55-tools96"
PROBE_NAMES = ("short", "long", "tools")
DEFAULT_MINUTES = 20.0
DEFAULT_MAX_CANDIDATES = 16
DEFAULT_DUEL_ROUNDS = 3
DEFAULT_THRESHOLD_PCT = 4.0
WARMUP_REQUESTS = 2

# 搜索参数在 extra_args 里手写会覆盖模型卡字段（启动器「手写优先」），精调拒绝启动。
_RESERVED_FLAGS = (
    "--n-cpu-moe", "--cpu-moe", "--moe-cache-mib", "--moe-cache-cpu-share",
    "--ubatch-size", "-ub",
)


class TuneError(RuntimeError):
    """精调无法开始/进行（参数或环境不满足）。"""


class TuneBusy(TuneError):
    """已有精调/后台任务在进行。"""


# ---------------------------------------------------------------------------
#  探针（固定 fixture，长度按当前 ctx 裁剪）
# ---------------------------------------------------------------------------

_SHORT_PROMPT = (
    "You are a concise technical assistant helping a developer configure a local "
    "llama.cpp server. A user has a 30 GB mixture-of-experts model that does not fit "
    "into 8 GB of GPU memory. Prompt processing is limited by compute throughput, while "
    "token generation mostly reads the experts that are active for each token. Moving "
    "only some expert layers to system RAM can keep the attention layers on the card "
    "and still leave enough VRAM for the context cache and compute buffers, whereas "
    "moving the whole model to the CPU makes every token wait on the memory bus. "
    "Explain in a few sentences why moving only some expert layers to system RAM can be "
    "faster than moving the whole model to the CPU, and name one risk of setting the "
    "GPU expert cache too large: that cache competes with the KV cache and the compute "
    "buffers for the same VRAM. Keep the answer under 120 words and do not use bullet "
    "points.\nAnswer:"
)

_LONG_BASE = (
    "The following notes describe performance observations collected while tuning "
    "llama.cpp on a workstation with a small GPU and a large mixture-of-experts model. "
    "Prompt processing is limited by compute throughput, while token generation usually "
    "reads only the active experts for each token. When some expert layers stay in system "
    "memory, the processor must read those weights over the memory bus for every token, "
    "which is slower than reading them from the GPU but still much faster than streaming "
    "the entire file from the SSD page cache. A small GPU cache for CPU-resident experts "
    "can keep frequently used experts on the card, but that cache competes with the KV "
    "cache and the compute buffers for the same VRAM. Warm-up requests matter too: after "
    "a server starts, the first requests can look artificially fast because clocks ramped "
    "up, caches were empty, or the operating system still had the weights in page cache. "
    "Measurements should therefore discard the first results and alternate between the "
    "baseline and the candidate configuration so that drift affects both equally. "
)

_TOOLS_PROMPT = (
    "[system]\n"
    "You are an assistant that can call tools. Available tools:\n"
    '{"name":"search_docs","description":"Search local project documentation",'
    '"parameters":{"type":"object","properties":{"query":{"type":"string"}},'
    '"required":["query"]}}\n'
    '{"name":"read_file","description":"Read one line range of a source file",'
    '"parameters":{"type":"object","properties":{"path":{"type":"string"},'
    '"start_line":{"type":"integer"},"end_line":{"type":"integer"}},'
    '"required":["path"]}}\n'
    "[conversation]\n"
    "user: Find where the panel computes the VRAM budget, and check whether MoE cache "
    "is included.\n"
    'assistant: {"tool_call":{"name":"search_docs","arguments":{"query":"VRAM budget '
    'MoE cache"}}}\n'
    'tool: [{"path":"panel/core/recommend.py","score":0.91},'
    '{"path":"panel/core/tuning.py","score":0.74}]\n'
    'assistant: {"tool_call":{"name":"read_file","arguments":{"path":'
    '"panel/core/recommend.py","start_line":95,"end_line":150}}}\n'
    'tool: [{"line":102,"text":"def need_mb(...): ..."},'
    '{"line":119,"text":"return (weights_mb * share + ... + draft_mb)"}]\n'
    "user: The cache term is missing. What should we change, and which test should we add?\n"
    "assistant:"
)


def _target_chars(tokens: int, chars_per_token: float = 4.5) -> int:
    """按字符/token 估长 prompt 长度；正式测量前会用 /tokenize 标定真实比例。"""
    return max(1, int(tokens * max(1.0, float(chars_per_token or 4.5))))


def _long_prompt(target_tokens: int, chars_per_token: float = 4.5) -> str:
    prefix = "Reference material:\n\n"
    suffix = ("\n\nQuestion: Summarize the reference material in one sentence and name "
              "the main trade-off it describes.\nAnswer:")
    body = max(0, _target_chars(target_tokens, chars_per_token) - len(prefix) - len(suffix))
    if body <= 0:
        return prefix + suffix
    reps = max(1, body // max(1, len(_LONG_BASE)) + 1)
    text = (_LONG_BASE * reps)[:body]
    return prefix + text + suffix


def probe_specs(ctx: int, parallel: int = 1) -> list[dict]:
    """三类 probe；长上下文目标为每会话 ctx 的 55%（clip 到合理区间）。

    长 prompt 的字符/token 比例因分词器而异，``_ProbeSession`` 启动后会先用
    ``/tokenize`` 把实际 token 数校准到目标附近（50%~70% 区间），避免估短了只测到
    30% 上下文、估长了又超上下文。
    """
    slot = max(1024, int(ctx or 8192) // max(1, int(parallel or 1)))
    long_tokens = max(512, min(65536, int(slot * 0.55)))
    return [
        {"name": "short", "prompt": _SHORT_PROMPT, "n_predict": 128, "timeout": 240},
        {"name": "long", "prompt": _long_prompt(long_tokens), "n_predict": 128,
         "timeout": 1200, "target_tokens": long_tokens},
        {"name": "tools", "prompt": _TOOLS_PROMPT, "n_predict": 96, "timeout": 420},
    ]


def _f(value, default=0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out else default


def parse_completion(data: dict, elapsed_s: float) -> dict:
    """把 llama.cpp ``/completion`` 响应归一成统一指标；缺字段时用耗时回算。"""
    data = data if isinstance(data, dict) else {}
    timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    pred_n = int(_f(timings.get("predicted_n"), 0) or _f(usage.get("completion_tokens"), 0))
    prompt_n = int(_f(timings.get("prompt_n"), 0) or _f(usage.get("prompt_tokens"), 0))
    pred_ms = _f(timings.get("predicted_ms"), 0.0)
    prompt_ms = _f(timings.get("prompt_ms"), 0.0)
    decode_tps = _f(timings.get("predicted_per_second"), 0.0)
    prefill_tps = _f(timings.get("prompt_per_second"), 0.0)
    if not pred_ms and decode_tps > 0 and pred_n > 0:
        pred_ms = pred_n / decode_tps * 1000.0
    if not prompt_ms and prefill_tps > 0 and prompt_n > 0:
        prompt_ms = prompt_n / prefill_tps * 1000.0
    total_ms = prompt_ms + pred_ms
    if total_ms <= 0:
        total_ms = max(0.0, elapsed_s * 1000.0)
    if not pred_ms and total_ms > 0:
        pred_ms = max(0.0, total_ms - prompt_ms)
    if not prompt_ms:
        prompt_ms = max(0.0, total_ms - pred_ms)
    # 只有 usage、没有 timings 时：耗时全算在生成段（保守），再用 token 数回算
    if not decode_tps and pred_ms > 0 and pred_n > 0:
        decode_tps = pred_n / (pred_ms / 1000.0)
    if not prefill_tps and prompt_ms > 0 and prompt_n > 0:
        prefill_tps = prompt_n / (prompt_ms / 1000.0)
    return {
        "ok": bool(pred_n > 0 and decode_tps > 0),
        "prompt_n": prompt_n,
        "predicted_n": pred_n,
        "decode_tps": round(decode_tps, 3),
        "prefill_tps": round(prefill_tps, 3),
        "ttft_ms": round(prompt_ms, 1),
        "predicted_ms": round(pred_ms, 1),
        "total_ms": round(total_ms, 1),
        "error": "" if pred_n > 0 and decode_tps > 0 else "响应里没有可用的生成速度",
    }


def probe_metric(name: str, result: dict) -> float:
    """单个 probe 的标量速度（越高越好）；跨 probe 用比值比较，避免量纲问题。"""
    if not result or not result.get("ok"):
        return 0.0
    if name == "short":
        return max(0.0, _f(result.get("decode_tps")))
    if name == "long":
        d = max(0.0, _f(result.get("decode_tps")))
        p = max(0.0, _f(result.get("prefill_tps")))
        return math.sqrt(d * p) if d > 0 and p > 0 else max(d, p)
    # 工具调用多轮：首 token 延迟 + 总耗时 → 端到端 token/s（prefill 与 decode 都算进去）
    total_ms = max(0.0, _f(result.get("total_ms")))
    total_tokens = max(0, int(_f(result.get("prompt_n"))) + int(_f(result.get("predicted_n"))))
    return (total_tokens / (total_ms / 1000.0)) if total_ms > 0 and total_tokens > 0 else 0.0


def metrics_from_probes(probes: dict) -> dict:
    return {name: probe_metric(name, probes.get(name) or {}) for name in PROBE_NAMES}


def score_metrics(metrics: dict) -> float:
    vals = [metrics.get(name, 0.0) for name in PROBE_NAMES]
    if not vals or any(v <= 0 for v in vals):
        return 0.0
    return math.exp(sum(math.log(v) for v in vals) / len(vals))


def _median(values: list[float]) -> float:
    vals = sorted(values)
    if not vals:
        return 0.0
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0


# ---------------------------------------------------------------------------
#  duel 判定（纯函数）
# ---------------------------------------------------------------------------

def duel_verdict(base_rounds: list[dict], cand_rounds: list[dict],
                 threshold_pct: float = DEFAULT_THRESHOLD_PCT) -> dict:
    """配对交替测的结果判定。

    ``base_rounds``/``cand_rounds`` 每项是一轮的 ``{probe: result}``。每轮按
    「三个 probe 速度比的几何平均」算整体倍率，再对轮次取中位数。

    写回条件（全部满足）：
    * 整体中位数领先 > threshold；
    * 多数轮次为正（稳定，不是靠某一轮拉高）；
    * 没有任何 probe 的中位退步超过 3%（不能让短问答变快、长上下文变慢）。
    """
    out = {
        "accepted": False, "delta_pct": 0.0, "probe_deltas": {},
        "round_ratios": [], "overall_ratios": [], "threshold_pct": float(threshold_pct),
        "majority_positive": False, "worst_probe_delta_pct": 0.0, "reason": "",
        "rounds": 0,
    }
    if not base_rounds or not cand_rounds or len(base_rounds) != len(cand_rounds):
        out["reason"] = "配对数不足"
        return out
    per_probe: dict[str, list[float]] = {name: [] for name in PROBE_NAMES}
    overall: list[float] = []
    for b_round, c_round in zip(base_rounds, cand_rounds, strict=True):
        bm = metrics_from_probes(b_round or {})
        cm = metrics_from_probes(c_round or {})
        ratios = {}
        for name in PROBE_NAMES:
            if bm[name] <= 0 or cm[name] <= 0:
                out["reason"] = f"{name} probe 数据不完整，无法配对"
                return out
            ratios[name] = cm[name] / bm[name]
            per_probe[name].append(ratios[name])
        overall.append(math.exp(sum(math.log(r) for r in ratios.values()) / len(ratios)))
    out["rounds"] = len(overall)
    out["overall_ratios"] = [round(r, 5) for r in overall]
    out["round_ratios"] = [
        {name: round(c / b, 5) for name, b, c in zip(
            PROBE_NAMES,
            [metrics_from_probes(br)[n] for n in PROBE_NAMES],
            [metrics_from_probes(cr)[n] for n in PROBE_NAMES], strict=True)}
        for br, cr in zip(base_rounds, cand_rounds, strict=True)
    ]
    med_overall = _median(overall)
    out["delta_pct"] = round((med_overall - 1.0) * 100.0, 2)
    probe_deltas = {}
    for name in PROBE_NAMES:
        probe_deltas[name] = round((_median(per_probe[name]) - 1.0) * 100.0, 2)
    out["probe_deltas"] = probe_deltas
    out["worst_probe_delta_pct"] = min(probe_deltas.values()) if probe_deltas else 0.0
    positive = sum(1 for r in overall if r > 1.0)
    out["majority_positive"] = positive * 2 > len(overall)
    if out["worst_probe_delta_pct"] < -3.0:
        out["reason"] = (f"有 probe 明显退步（{out['worst_probe_delta_pct']:+.2f}%），"
                         "保留公式基线")
        return out
    if not out["majority_positive"]:
        out["reason"] = "多数轮次没有领先（结果不稳定），保留公式基线"
        return out
    if out["delta_pct"] <= float(threshold_pct):
        out["reason"] = (f"中位领先 {out['delta_pct']:+.2f}% 未超过 {threshold_pct:g}% 门槛，"
                         "保留公式基线")
        return out
    out["accepted"] = True
    out["reason"] = (f"配对中位领先 {out['delta_pct']:+.2f}%（>{threshold_pct:g}%），"
                     "写入并标记精调构建")
    return out


def summarize_probe_rounds(rounds: list[dict]) -> dict:
    """把多轮 probe 结果压成中位数摘要（进 bench.json，体积可控）。"""
    out = {}
    for name in PROBE_NAMES:
        results = [(r or {}).get(name) or {} for r in (rounds or [])]
        results = [r for r in results if r.get("ok")]
        if not results:
            out[name] = {"ok": False}
            continue
        out[name] = {
            "ok": True,
            "rounds": len(results),
            "decode_tps": round(_median([_f(r.get("decode_tps")) for r in results]), 2),
            "prefill_tps": round(_median([_f(r.get("prefill_tps")) for r in results]), 2),
            "ttft_ms": round(_median([_f(r.get("ttft_ms")) for r in results]), 1),
            "total_ms": round(_median([_f(r.get("total_ms")) for r in results]), 1),
            "prompt_n": int(_median([_f(r.get("prompt_n")) for r in results])),
            "predicted_n": int(_median([_f(r.get("predicted_n")) for r in results])),
        }
    return out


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
    vals = [v for v in values if v > 0]
    if not vals or len(vals) != len(list(values)):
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
        return {"ok": False, "error": "基线测量失败：" + str(base_check.get("error") or ""),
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
        nonlocal current, current_score, used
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

    # 2) n-cpu-moe：粗扫 0 / 1/3 / 2/3 / layers，再爬山 ±1/±2
    if moe:
        nmoe_now = layers if current["cpu_moe"] else current["n_cpu_moe"]
        cands = [make_candidate({**_with_layers(current, layers), "n_cpu_moe": n})
                 for n in nmoe_candidates(nmoe_now, layers)]
        run_phase("n-cpu-moe", cands, "n-cpu-moe")
        nmoe_best = layers if current["cpu_moe"] else current["n_cpu_moe"]
        cands = [make_candidate({**_with_layers(current, layers), "n_cpu_moe": n})
                 for n in nmoe_neighbors(nmoe_best, layers)]
        run_phase("爬坡", cands, "hill-climb")

    # 3) ubatch：256/512/1024/2048，且不超过批大小与公式计算缓冲（fits 闸门）
    ub_cands = []
    for v in ubatch_candidates(current["ubatch_size"]):
        try:
            iv = int(v)
        except ValueError:
            continue
        if 1 <= iv <= max(1, int(ubatch_max)):
            ub_cands.append(make_candidate(current, ubatch=v))
    run_phase("ubatch", ub_cands, "ubatch")

    # 4) 条件项：只在 MoE 且后端支持且启用了 cache 时搜
    if moe and share_supported and current["moe_cache_mib"] > 0:
        cands = [make_candidate(current, share=s) for s in
                 share_candidates(current["moe_cache_cpu_share"])]
        run_phase("cpu-share", cands, "moe-cache-cpu-share")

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


# ---------------------------------------------------------------------------
#  临时配置 + 候选进程 + 测速
# ---------------------------------------------------------------------------

_BUFFER_RE = re.compile(r"buffer size\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*MiB", re.I)
_SPILL_RE = re.compile(r"(out of memory|failed to allocate|cudaMalloc failed|"
                       r"CUDA error:.*memory|ggml_backend_cuda.*failed)", re.I)


def rewrite_conf_text(text: str, updates: dict) -> str:
    """按 section/key 改值（用于生成一次性候选 conf；不改正式配置）。"""
    newline = "\r\n" if "\r\n" in text else "\n"
    pending = {str(k).lower(): {str(kk).lower(): str(vv) for kk, vv in v.items()}
               for k, v in (updates or {}).items()}
    found: set[tuple[str, str]] = set()
    out: list[str] = []
    section = "global"
    last_pos: dict[str, int] = {}
    for line in text.splitlines():
        header = HEADER_RE.match(line)
        if header:
            section = header.group(1).strip().lower()
            out.append(line)
            last_pos[section] = len(out) - 1
            continue
        m = KV_RE.match(line)
        if m and section in pending:
            key = m.group(2).strip().lower()
            if key in pending[section]:
                found.add((section, key))
                line = f"{m.group(1)}{m.group(2)}{m.group(3)}{pending[section][key]}"
        out.append(line)
        last_pos[section] = len(out) - 1
    inserts = []
    for sec, items in pending.items():
        missing = {k: v for k, v in items.items() if (sec, k) not in found}
        if not missing:
            continue
        lines = [f"{k} = {v}" for k, v in missing.items()]
        if sec in last_pos:
            inserts.append((last_pos[sec] + 1, lines))
        else:
            inserts.append((len(out), ["", f"[{sec}]"] + lines))
    for pos, lines in sorted(inserts, key=lambda x: x[0], reverse=True):
        out[pos:pos] = lines
    body = newline.join(out)
    if text.endswith(("\n", "\r\n")):
        body += newline
    return body


def _section_for(role: str) -> str:
    return "gpu" if role == "base" else role


def _params_conf_updates(role: str, params: dict) -> dict:
    p = normalized_params(params)
    return {_section_for(role): {
        "cpu_moe": "true" if p["cpu_moe"] else "false",
        "n_cpu_moe": str(p["n_cpu_moe"]),
        "moe_cache_mib": str(p["moe_cache_mib"]),
        "moe_cache_cpu_share": p["moe_cache_cpu_share"],
        "ubatch_size": p["ubatch_size"],
    }}


def write_candidate_conf(dst: Path, conf_path: Path, role: str, params: dict) -> None:
    raw = conf_path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    body = rewrite_conf_text(text, _params_conf_updates(role, params))
    data = body.encode("utf-8")
    dst.write_bytes((b"\xef\xbb\xbf" + data) if bom else data)


def _free_port(values: dict, start: int = 18090) -> int:
    # 仅在单个 Tuner 的唯一候选流程里调用（Tuner.start 已先占位串行化，审计 #2），
    # 因此不会有两个精调线程同时“查空闲→启动”。外部进程在探测后抢占端口的窗口
    # 属于 OS 级固有 TOCTOU，启动失败会由候选进程提前退出的错误路径暴露。
    taken = {server_port(values)}
    try:
        pool = pool_cfg(values)
        if pool.get("enabled"):
            from core.proc_pool import pool_port_map
            taken |= set(pool_port_map(values).values())
    except Exception:  # noqa: BLE001
        pass
    for port in range(int(start), 65000):
        if port in taken:
            continue
        if not port_in_use(port):
            return port
    raise TuneError("找不到可用的临时端口（18090..65000）")


def _write_candidate_argv(role: str, conf: Path, port: int) -> list[str]:
    if IS_WIN:
        args = ["-PrintArgs", "-ConfOverride", str(conf), "-InstanceRole", role,
                "-InstancePort", str(port)]
    else:
        args = ["--print-args", "--conf", str(conf), "--instance-role", role,
                "--instance-port", str(port)]
    cmd = launcher_cmd(args)
    kwargs = {"cwd": str(ROOT), "capture_output": True, "timeout": 180}
    if IS_WIN:
        kwargs["creationflags"] = CREATE_NO_WINDOW
    done = subprocess.run(cmd, **kwargs)
    if done.returncode != 0:
        raise TuneError("启动器生成候选参数失败：" + decode_bytes(done.stderr or b"")[-500:])
    argv = [ln.rstrip("\r\n") for ln in decode_bytes(done.stdout or b"").splitlines()
            if ln.strip()]
    if not argv:
        raise TuneError("启动器没有输出候选 argv")
    return argv


def _stop_process(proc) -> None:
    """终止候选进程并等待退出（Windows 用 terminate + wait，不发送 SIGINT）。"""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=15)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            proc.kill()
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
    except OSError:
        pass


def parse_buffer_mb(log_text: str) -> float:
    total = 0.0
    for m in _BUFFER_RE.finditer(log_text or ""):
        total += _f(m.group(1))
    return total


def spill_detected(log_text: str, free_before_mb: float, weights_gpu_mb: float) -> dict:
    """日志里的 GPU buffer 总量 + 权重估算 vs 启动前空闲显存 → 溢出判定。

    Windows CUDA Sysmem Fallback 可能显示「显存正常、无报错」但实际把权重换出；
    这里用 spilltune 的思路做二次检查（阈值放宽 768 MiB，避免公式误差误杀）。
    """
    buffers = parse_buffer_mb(log_text)
    free = max(0.0, _f(free_before_mb))
    weights = max(0.0, _f(weights_gpu_mb))
    detail = {
        "buffers_mb": round(buffers, 1), "weights_gpu_mb": round(weights, 1),
        "free_before_mb": round(free, 1), "overflow": False, "reason": "",
    }
    if _SPILL_RE.search(log_text or ""):
        detail["overflow"] = True
        detail["reason"] = "日志出现显存分配失败/溢出关键字"
        return detail
    if buffers <= 0 or free <= 0:
        detail["reason"] = "日志里没有 buffer size 或拿不到空闲显存，跳过二次判定"
        return detail
    if weights + buffers > free + 768.0:
        detail["overflow"] = True
        detail["reason"] = (f"GPU 权重+缓冲约 {weights + buffers:.0f} MiB > "
                            f"启动前空闲 {free:.0f} MiB + 768 MiB 余量")
    return detail


class _ProbeSession:
    """持有本次精调的 exe、硬件参数与当前候选进程。"""

    def __init__(self, role: str, values: dict, info: dict, meta: dict, hw: dict,
                 specs: list[dict], *, cancel_event: threading.Event,
                 deadline: float, log_fn):
        self.role = role
        self.values = values
        self.info = info
        self.meta = meta
        self.hw = hw
        self.specs = specs
        self.cancel_event = cancel_event
        self.deadline = deadline
        self.log = log_fn
        self.layers = int(meta.get("layers") or 0) or 99
        self.experts = int(meta.get("experts") or 0)
        self.ngl = int(info.get("ngl") or self.layers)
        self._lock = threading.Lock()
        self._proc = None
        self._log_path: Path | None = None
        self._tmp: Path | None = None
        self._current_spill: dict = {}
        self.build = ""

    # ---- 环境 ----
    def exe_path(self) -> str:
        info = server_info(self.values)
        path = str(info.get("path") or "")
        if not path or not info.get("executable"):
            raise TuneError("找不到可用的 llama-server：" + str(info.get("error") or ""))
        return path

    def _weight_gpu_mb(self, params: dict) -> float:
        p = normalized_params(params)
        nmoe = self.layers if p["cpu_moe"] else p["n_cpu_moe"]
        weights_mb = float(engram_budget(self.info)["weights_mb"])
        return weights_mb * gpu_share(self.ngl, self.layers, nmoe=nmoe,
                                      experts=self.experts)

    # ---- 进程 ----
    def kill_current(self) -> None:
        with self._lock:
            proc = self._proc
        _stop_process(proc)

    def _check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise TuneError("已取消")
        if time.time() > self.deadline:
            raise TuneError("时间预算用完")

    def _start(self, params: dict) -> tuple[int, Path]:
        self._check_cancel()
        port = _free_port(self.values)
        tmp = Path(tempfile.mkdtemp(prefix="tlh-tune-"))
        conf = tmp / "candidate.ini"
        write_candidate_conf(conf, CONF, self.role, params)
        try:
            argv = _write_candidate_argv(self.role, conf, port)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        exe = self.exe_path()
        log_path = tmp / "server.log"
        env = tuner_cache.env_without_llama_args()
        try:
            before = gpu_info(force=True) or {}
            free_before = max(0.0, _f(before.get("total_mb")) - _f(before.get("used_mb")))
        except Exception:  # noqa: BLE001
            free_before = 0.0
        logf = open(log_path, "wb")
        kwargs = {"cwd": str(ROOT), "stdout": logf, "stderr": subprocess.STDOUT, "env": env}
        if IS_WIN:
            kwargs["creationflags"] = CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen([exe, *argv], **kwargs)
        except OSError as exc:
            logf.close()
            shutil.rmtree(tmp, ignore_errors=True)
            raise TuneError(f"启动候选 llama-server 失败：{exc}") from exc
        finally:
            try:
                logf.close()
            except OSError:
                pass
        with self._lock:
            self._proc = proc
            self._tmp = tmp
            self._log_path = log_path
        self.log(f"候选进程 PID {proc.pid} 端口 {port} 启动中…")
        self._wait_ready(proc, port, timeout=360)
        try:
            props = http_json(f"http://127.0.0.1:{port}/props", 3.0) or {}
        except Exception:  # noqa: BLE001
            props = {}
        build = str(props.get("build_info") or "")
        self.build = build
        spill = spill_detected(self._read_log(), free_before, self._weight_gpu_mb(params))
        self._current_spill = spill
        if spill.get("overflow"):
            raise TuneError("检测到显存溢出：" + str(spill.get("reason") or ""))
        return port, build

    def _read_log(self) -> str:
        path = self._log_path
        if not path:
            return ""
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def _wait_ready(self, proc, port: int, timeout: float = 360.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.cancel_event.is_set():
                raise TuneError("已取消")
            if time.time() > self.deadline:
                raise TuneError("时间预算用完")
            if proc.poll() is not None:
                tail = self._read_log()[-1200:]
                raise TuneError(f"候选进程提前退出（code {proc.returncode}）：{tail}")
            if health(port):
                return
            time.sleep(0.5)
        raise TuneError("等待候选 llama-server 就绪超时")

    def _stop(self) -> None:
        with self._lock:
            proc, tmp = self._proc, self._tmp
            self._proc, self._tmp, self._log_path = None, None, None
        _stop_process(proc)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    def _completion(self, port: int, prompt: str, n_predict: int, timeout: float) -> dict:
        started = time.time()
        data = http_json(f"http://127.0.0.1:{port}/completion", timeout=timeout, payload={
            "prompt": prompt, "n_predict": int(n_predict), "temperature": 0.0,
            "top_k": 1, "cache_prompt": False, "stream": False, "ignore_eos": True,
        })
        return parse_completion(data, time.time() - started)

    def _warmup(self, port: int) -> None:
        for _ in range(WARMUP_REQUESTS):
            self._check_cancel()
            self._completion(port, "Hello", 8, 120)

    def _tokenize_len(self, port: int, text: str) -> int:
        """用 llama-server 的 ``/tokenize`` 取真实 token 数；不支持时返回 0 走回退。"""
        try:
            data = http_json(f"http://127.0.0.1:{port}/tokenize", timeout=30.0,
                             payload={"content": text})
            tokens = data.get("tokens") if isinstance(data, dict) else None
            return len(tokens) if isinstance(tokens, list) else 0
        except Exception:  # noqa: BLE001
            return 0

    def _calibrated_long_prompt(self, port: int, spec: dict) -> str:
        """把长上下文 prompt 的实际 token 数校准到目标（ctx 的 55% 附近）。"""
        prompt = spec.get("prompt") or ""
        target = int(spec.get("target_tokens") or 0)
        if target <= 0:
            return prompt
        sample = _LONG_BASE * 3
        sample_n = self._tokenize_len(port, sample)
        if sample_n <= 0:
            return prompt
        chars_per_token = len(sample) / float(sample_n)
        prompt = _long_prompt(target, chars_per_token)
        for _ in range(2):
            n = self._tokenize_len(port, prompt)
            if n <= 0:
                break
            if 0.92 * target <= n <= 1.12 * target:
                break
            chars_per_token *= target / float(n)
            prompt = _long_prompt(target, chars_per_token)
        return prompt

    def measure(self, params: dict) -> dict:
        """一次候选会话：启动 → 2 次预热 → 丢弃首个正式结果 → 三类 probe → 停止。"""
        try:
            port, build = self._start(params)
        except Exception as exc:  # noqa: BLE001
            self._stop()
            return {"ok": False, "error": str(exc), "params": params}
        try:
            self._warmup(port)
            # 冷启动那次正式结果一律丢弃
            self._check_cancel()
            self._completion(port, self.specs[0]["prompt"], 16, float(self.specs[0]["timeout"]))
            probes = {}
            for spec in self.specs:
                self._check_cancel()
                prompt = spec["prompt"]
                if spec.get("target_tokens"):
                    prompt = self._calibrated_long_prompt(port, spec)
                result = self._completion(port, prompt, spec["n_predict"],
                                          float(spec["timeout"]))
                if not result.get("ok"):
                    result["error"] = result.get("error") or "probe 失败"
                    raise TuneError(f"{spec['name']} probe 失败：{result.get('error') or ''}")
                probes[spec["name"]] = result
            return {"ok": True, "params": normalized_params(params), "build": build,
                    "probes": probes, "metrics": metrics_from_probes(probes),
                    "spill": self._current_spill, "probe_version": PROBES_VERSION}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "params": normalized_params(params)}
        finally:
            self._stop()


def _search_flags_in_extra(values: dict, role: str) -> list[str]:
    section = _section_for(role)
    texts = [str(cfg_get(values, section, "extra_args", "") or ""),
             str(cfg_get(values, "extra", "args", "") or "")]
    found = []
    for text in texts:
        tokens = text.split()
        for tok in tokens:
            low = tok.lower()
            base = low.split("=", 1)[0]
            if base in _RESERVED_FLAGS and base not in found:
                found.append(base)
    return found


def _help_flags(exe: str) -> set[str]:
    try:
        st = Path(exe).stat()
        key = (str(exe), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        key = (str(exe), 0, 0)
    with _HELP_LOCK:
        if key in _HELP_CACHE:
            return set(_HELP_CACHE[key])
    try:
        kwargs = {"capture_output": True, "timeout": 20}
        if IS_WIN:
            kwargs["creationflags"] = CREATE_NO_WINDOW
        done = subprocess.run([exe, "--help"], **kwargs)
        text = decode_bytes(done.stdout or b"") + "\n" + decode_bytes(done.stderr or b"")
    except Exception:  # noqa: BLE001
        text = ""
    flags = set(re.findall(r"--[a-z0-9][a-z0-9-]*", text))
    with _HELP_LOCK:
        if len(_HELP_CACHE) > 32:
            _HELP_CACHE.clear()
        _HELP_CACHE[key] = frozenset(flags)
    return flags


_HELP_LOCK = threading.Lock()
_HELP_CACHE: dict[tuple, frozenset] = {}


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("true", "1", "yes", "on")


def base_params_from_info(info: dict) -> dict:
    """从模型卡当前生效值取精调基线（启动器口径：n_cpu_moe 优先于 cpu_moe）。"""
    n_cpu = max(0, as_int(info.get("n_cpu_moe"), 0))
    cpu = bool(info.get("cpu_moe")) and n_cpu == 0
    return normalized_params({
        "cpu_moe": cpu, "n_cpu_moe": n_cpu,
        "moe_cache_mib": as_int(info.get("moe_cache_mib"), 0),
        "moe_cache_cpu_share": str(info.get("moe_cache_cpu_share") or ""),
        "ubatch_size": str(info.get("ubatch_size") or ""),
    })


def _gate_context(values: dict, role: str, info: dict, meta: dict, hw: dict,
                  ram_reserve_gb: float):
    layers = int(meta.get("layers") or 0) or 99
    experts = int(meta.get("experts") or 0)
    ctx = max(512, as_int(info.get("ctx"), 8192))
    ctk = str(info.get("ctk") or "q8_0")
    ctv = str(info.get("ctv") or "q8_0")
    split = engram_budget(info)
    weights_mb = float(split["weights_mb"])
    draft_mb = mtp_mb(info)
    cur = card_settings(values, role)
    mmproj_mb = 0.0
    if info.get("vision_ok") and info.get("mmproj") and cur.get("vision"):
        p = resolve_path(info["mmproj"])
        mmproj_mb = image_size(p) / (1024 * 1024) if p.exists() else 0.0
    kv_total = kv_cache_mb(meta, ctx, ctk, ctv)
    avail = int(hw.get("vram_free_mb") or 0)
    ngl = int(info.get("ngl") or layers) or layers
    base_buffer = compute_buffer_mb(ctx)

    def need(p: dict, *, cache: float | None = None, ubatch: int | None = None) -> float:
        p = normalized_params(p)
        nmoe = layers if p["cpu_moe"] else p["n_cpu_moe"]
        ub = ubatch if ubatch is not None else (int(p["ubatch_size"]) if p["ubatch_size"].isdigit() else 512)
        buf = base_buffer * max(1.0, ub / 512.0)
        return need_mb(weights_mb, kv_total, ngl, layers, nmoe=nmoe, experts=experts,
                       buffer_mb=buf, mmproj_mb=mmproj_mb,
                       extra_gpu_mb=float(split["gpu_mb"]), draft_mb=draft_mb,
                       moe_cache_mib=(p["moe_cache_mib"] if cache is None else cache))

    def fits(p: dict) -> tuple[bool, str]:
        p = normalized_params(p)
        used = need(p)
        if used > avail:
            return False, f"显存超出 {used - avail:.0f} MiB（需 {used:.0f} / 可用 {avail}）"
        if experts > 1 and hw.get("ram_total_gb"):
            nmoe = layers if p["cpu_moe"] else p["n_cpu_moe"]
            share = gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
            ram = moe_ram_budget(weights_mb, share, hw.get("ram_total_gb"),
                                 ram_used_gb=hw.get("ram_used_gb"),
                                 system_room_gb=ram_reserve_gb)
            if ram["ram_total_mb"] and ram["ram_spill_mb"] > 0:
                return False, (f"内存溢出 {ram['ram_spill_mb'] / 1024:.1f} GB"
                               f"（CPU 专家约 {ram['experts_ram_mb'] / 1024:.1f} GB）")
        return True, ""

    base = search_params_from_base(base_params_from_info(info))
    headroom = max(0.0, avail - need(base, cache=0.0))
    headroom = min(headroom, 1048576.0)
    batch = as_int(info.get("batch_size"), 0) or 2048
    ubatch_max = min(2048, max(256, batch))
    return {"fits": fits, "need": need, "avail": avail, "layers": layers,
            "experts": experts, "headroom_mb": headroom, "ubatch_max": ubatch_max,
            "base": base, "weights_mb": weights_mb, "ngl": ngl}


# ---------------------------------------------------------------------------
#  精调会话（线程 + 状态）
# ---------------------------------------------------------------------------

class Tuner:
    def __init__(self):
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._session: _ProbeSession | None = None
        self._state = {
            "running": False, "role": "", "phase": "idle", "used": 0,
            "max_candidates": DEFAULT_MAX_CANDIDATES, "log": [], "result": None,
            "error": "", "started": 0, "finished": 0, "cancelling": False,
            "phase_finished": False,
        }

    def snapshot(self) -> dict:
        with self._lock:
            state = dict(self._state)
            state["log"] = list(state.get("log") or [])
            state["result"] = _copy_simple(state.get("result"))
            return state

    def _log(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + str(msg)
        with self._lock:
            lines = list(self._state.get("log") or [])
            lines.append(line)
            self._state["log"] = lines[-200:]
            panel_log("tune: " + str(msg))

    def _set(self, **kwargs) -> None:
        with self._lock:
            self._state.update(kwargs)

    def start(self, role: str, options: dict | None = None) -> dict:
        from core.jobrunner import JOB
        from models import all_roles as _all_roles
        options = options or {}
        role = str(role or "").strip().lower()
        # 先在锁内占住唯一槽位：parse_conf / build_models / _search_flags_in_extra 可能要读
        # GGUF 元数据、耗时几百毫秒。若把 running 置位留到这些工作之后，两个并发 start
        # 会同时通过检查并各自启动一个精调线程（审计 2026-12-19 #2）。
        with self._lock:
            if self._state.get("running"):
                raise TuneBusy("已有精调在进行中")
            previous_state = self._state
            previous_cancel = self._cancel
            previous_thread = self._thread
            reserved_state = {
                "running": True, "role": role, "phase": "准备", "used": 0,
                "max_candidates": DEFAULT_MAX_CANDIDATES, "log": [], "result": None,
                "error": "", "started": time.time(), "finished": 0,
                "cancelling": False, "phase_finished": False,
            }
            reserved_cancel = threading.Event()
            self._state = reserved_state
            self._cancel = reserved_cancel
        try:
            if JOB.snapshot().get("running"):
                raise TuneBusy("后台有启动/重启任务在进行，稍后再精调")
            values = parse_conf()
            if role not in _all_roles(values):
                raise TuneError("未知模型：" + role)
            info = build_models(values).get(role) or {}
            if not info.get("exists"):
                raise TuneError("这张模型卡没有可用的模型文件")
            flags = _search_flags_in_extra(values, role)
            if flags:
                raise TuneError("额外启动参数里手写了 %s；它们会覆盖模型卡字段，请先从 "
                                "extra_args（或 [extra] args）删掉再精调" % " / ".join(flags))
            try:
                minutes = max(0.5, min(120.0, float(options.get("minutes", DEFAULT_MINUTES))))
            except (TypeError, ValueError):
                minutes = DEFAULT_MINUTES
            try:
                max_candidates = max(1, min(40, int(options.get("max_candidates",
                                                                   DEFAULT_MAX_CANDIDATES))))
            except (TypeError, ValueError):
                max_candidates = DEFAULT_MAX_CANDIDATES
            try:
                duel_rounds = max(1, min(5, int(options.get("duel_rounds",
                                                              DEFAULT_DUEL_ROUNDS))))
            except (TypeError, ValueError):
                duel_rounds = DEFAULT_DUEL_ROUNDS
            try:
                threshold = max(0.0, min(50.0, float(options.get(
                    "threshold_pct", DEFAULT_THRESHOLD_PCT))))
            except (TypeError, ValueError):
                threshold = DEFAULT_THRESHOLD_PCT
            try:
                reserve = max(0.0, min(256.0, float(options.get("ram_reserve_gb", 3.0))))
            except (TypeError, ValueError):
                reserve = 3.0
            opts = {"minutes": minutes, "max_candidates": max_candidates,
                    "duel_rounds": duel_rounds, "threshold_pct": threshold,
                    "ram_reserve_gb": reserve,
                    "stop_service": bool(options.get("stop_service", True))}
            with self._lock:
                # 校验期间只可能是 cancel() 修改过 cancelling；占位状态仍是同一个对象。
                reserved_state["max_candidates"] = max_candidates
                thread = threading.Thread(target=self._run, args=(role, opts),
                                          name="tlh-tuner", daemon=True)
                self._thread = thread
                thread.start()
        except BaseException:
            with self._lock:
                # 只回滚自己占的槽位；异常路径不能把别人后来设置的状态覆盖掉。
                if self._state is reserved_state:
                    self._state = previous_state
                    self._cancel = previous_cancel
                    self._thread = previous_thread
            raise
        return self.snapshot()

    def cancel(self) -> dict:
        with self._lock:
            if not self._state.get("running"):
                return self.snapshot()
            self._cancel.set()
            self._state["cancelling"] = True
            session = self._session
        if session is not None:
            try:
                session.kill_current()
            except Exception:  # noqa: BLE001
                pass
        return self.snapshot()

    def _run(self, role: str, opts: dict) -> None:
        values = parse_conf()
        info = build_models(values).get(role) or {}
        hw = {}
        keepalive = None
        stopped: list[tuple[str, str]] = []
        try:
            meta = gguf_meta(str(info.get("path") or ""))
            hw = hardware_snapshot(exclude_role=role)
            layers = int(meta.get("layers") or 0) or 99
            experts = int(meta.get("experts") or 0)
            is_moe = experts > 1
            self._log(f"开始精调 {role}：{info.get('label') or role}")
            exe = server_info(values).get("path") or ""
            flags = _help_flags(exe) if exe else set()
            cache_supported = "--moe-cache-mib" in flags
            share_supported = "--moe-cache-cpu-share" in flags
            if is_moe and not cache_supported:
                self._log("当前 llama-server 构建不支持 --moe-cache-mib，跳过 MoE 缓存搜索")
            gate = _gate_context(values, role, info, meta, hw, opts["ram_reserve_gb"])
            self._log(f"可用显存 {gate['avail']} MiB；MoE={is_moe}；"
                      f"cache 搜索={is_moe and cache_supported}；"
                      f"CPU 份额搜索={is_moe and cache_supported and share_supported}")
            specs = probe_specs(as_int(info.get("ctx"), 8192),
                                as_int(info.get("parallel"), 1))
            self._log("probe：" + " / ".join(
                f"{s['name']}≈{s['prompt'][:0]}{len(s['prompt'])}字符×{s['n_predict']}"
                for s in specs))
            # 暂停保活，避免精调期间被自动拉起
            if opts.get("stop_service"):
                try:
                    ka = keepalive_state(force=True)
                    keepalive = {"was_on": bool(ka.get("enabled")), "changed": False}
                    if keepalive["was_on"]:
                        out = set_keepalive(False)
                        keepalive["changed"] = bool(out.get("ok"))
                        self._log("精调期间暂停保活" + ("" if out.get("ok") else "（失败，继续）"))
                except Exception as exc:  # noqa: BLE001
                    keepalive = {"was_on": False, "changed": False, "error": str(exc)}
                self._set(phase="暂停当前服务")
                stopped = self._stop_running(values)
                self._log(f"已暂时停止 {len(stopped)} 个运行中的 llama-server")

            deadline = time.time() + opts["minutes"] * 60.0
            session = _ProbeSession(role, values, info, meta, hw, specs,
                                    cancel_event=self._cancel, deadline=deadline,
                                    log_fn=self._log)
            self._session = session

            def evaluate(params: dict) -> dict:
                self._set(phase="测量候选")
                try:
                    return session.measure(params)
                except Exception as exc:  # noqa: BLE001
                    return {"ok": False, "error": str(exc), "params": params}

            def duel(base_p: dict, cand_p: dict, rounds: int) -> dict:
                self._set(phase=f"最终复测（{rounds} 轮交替）")
                base_rounds, cand_rounds = [], []
                for r in range(rounds):
                    if self._cancel.is_set():
                        return {"ok": False, "error": "已取消"}
                    if time.time() > deadline:
                        return {"ok": False, "error": "时间预算用完"}
                    self._log(f"复测第 {r + 1}/{rounds} 轮：基线")
                    rb = evaluate(base_p)
                    if not rb.get("ok"):
                        return {"ok": False, "error": "基线测量失败：" + str(rb.get("error"))}
                    self._log(f"复测第 {r + 1}/{rounds} 轮：候选")
                    rc = evaluate(cand_p)
                    if not rc.get("ok"):
                        return {"ok": False, "error": "候选测量失败：" + str(rc.get("error"))}
                    base_rounds.append(rb.get("probes") or {})
                    cand_rounds.append(rc.get("probes") or {})
                return {"ok": True, "base_rounds": base_rounds,
                        "cand_rounds": cand_rounds}

            def budget_left() -> bool:
                return time.time() < deadline

            self._set(phase="搜索")
            result = run_search(
                gate["base"], layers=layers, moe=is_moe,
                cache_supported=cache_supported, share_supported=share_supported,
                headroom_mb=gate["headroom_mb"], ubatch_max=gate["ubatch_max"],
                max_candidates=opts["max_candidates"], threshold_pct=opts["threshold_pct"],
                duel_rounds=opts["duel_rounds"], fits=gate["fits"], evaluate=evaluate,
                duel=duel, budget_left=budget_left, is_cancelled=self._cancel.is_set,
                log=self._log,
                progress=lambda phase, used: self._set(phase=phase, used=used))
            if not result.get("ok"):
                raise TuneError(str(result.get("error") or "精调失败"))

            accepted = bool(result.get("accepted"))
            baseline = normalized_params(gate["base"])
            winner = normalized_params(result.get("winner") or baseline)
            base_actual = base_params_from_info(info)
            baseline_actual = _actual_params(baseline, base_actual)
            winner_actual = _actual_params(winner, base_actual)
            build = session.build or ""
            if accepted:
                fp = tuner_cache.make_fingerprint(info, hw, build, PROBES_VERSION)
                now = int(time.time())
                payload = _card_apply_payload(values, role, info, winner_actual, {
                    "tuned_build": fp["build"], "tuned_at": str(now),
                    "tuned_fp": tuner_cache.cache_key(fp)})
                self._set(phase="写回精调结果")
                written = apply_recommend({"model": role, "apply": payload})
                if isinstance(written, dict) and written.get("need_confirm"):
                    raise TuneError("写回被阻断：额外启动参数与卡片参数冲突（"
                                    + str(written.get("conflicts")) + "）")
                old_entry = (tuner_cache.read_all() or {}).get(role) or {}
                old_rec = tuner_cache.tuned_record(old_entry)
                formula_baseline = old_rec.get("formula_baseline") or old_rec.get("baseline") or baseline_actual
                rec_entry = tuner_cache.tune_entry(
                    old_entry, fp, baseline_actual, winner_actual,
                    result.get("delta_pct", 0.0), result.get("probes") or {},
                    accepted=True)
                rec_entry["tune"]["formula_baseline"] = formula_baseline
                rec_entry["tune"]["reason"] = result.get("reason") or ""
                rec_entry["tune"]["threshold_pct"] = opts["threshold_pct"]
                rec_entry["tune"]["probes_version"] = PROBES_VERSION
                tuner_cache.merge_entry(role, rec_entry)
                result["written"] = winner_actual
                result["tuned_build"] = fp["build"]
            else:
                fp = tuner_cache.make_fingerprint(info, hw, build, PROBES_VERSION)
                rec = {
                    "schema_version": tuner_cache.SCHEMA_VERSION,
                    "model_fp": fp["model_fp"], "hw_fp": fp["hw_fp"],
                    "build": fp["build"], "probes": fp["probes"],
                    "at": int(time.time()), "accepted": False,
                    "delta_pct": result.get("delta_pct", 0.0),
                    "baseline": baseline_actual,
                    "winner": winner_actual,
                    "reason": result.get("reason") or "",
                    "probe_results": result.get("probes") or {},
                    "threshold_pct": opts["threshold_pct"],
                    "probes_version": PROBES_VERSION,
                }
                tuner_cache.merge_entry(role, {"last_tune": rec})
            result["baseline"] = baseline
            result["winner"] = winner
            self._set(result=result, phase="完成", phase_finished=True)
            self._log("精调完成：" + str(result.get("reason") or ""))
        except Exception as exc:  # noqa: BLE001
            self._set(error=str(exc), phase="失败", phase_finished=True)
            self._log("精调失败：" + str(exc))
        finally:
            self._session = None
            self._cancel.clear()
            if opts.get("stop_service"):
                try:
                    self._set(phase="恢复服务")
                    self._restore_running(stopped)
                except Exception as exc:  # noqa: BLE001
                    self._log("恢复 llama-server 失败：" + str(exc))
            if keepalive and keepalive.get("was_on") and keepalive.get("changed"):
                try:
                    set_keepalive(True)
                    self._log("保活已恢复")
                except Exception as exc:  # noqa: BLE001
                    self._log("恢复保活失败：" + str(exc))
            with self._lock:
                cancelling = bool(self._state.get("cancelling"))
                self._state["running"] = False
                self._state["finished"] = time.time()
                self._state["cancelling"] = False
                if cancelling:
                    self._state["phase"] = "已取消"
                elif self._state.get("error"):
                    self._state["phase"] = "失败"
                else:
                    self._state["phase"] = "完成"

    def _stop_running(self, values: dict) -> list[tuple[str, str]]:
        stopped: list[tuple[str, str]] = []
        try:
            pool = pool_cfg(values)
        except Exception:  # noqa: BLE001
            pool = {"enabled": False, "models": []}
        if pool.get("enabled") and pool.get("models"):
            from core.proc_pool import pool_port_map
            ports = pool_port_map(values)
            for r in pool["models"]:
                port = int(ports.get(r) or 0)
                if not port or not (health(port) or port_in_use(port)):
                    continue
                if stop_pool_instance(port):
                    stopped.append(("pool", r))
                    self._wait_port_down(port)
            return stopped
        port = server_port(values)
        if health(port):
            cmd = control_cmd("stop")
            self._run_cmd(cmd, 120)
            if self._wait_port_down(port):
                stopped.append(("single", ""))
            else:
                raise TuneError("停不掉当前 llama-server（端口 %s 仍被占用）" % port)
        return stopped

    def _restore_running(self, stopped: list[tuple[str, str]]) -> None:
        for kind, role in stopped:
            if kind == "pool":
                cmd = pool_instance_cmd(role, "start")
                self._run_cmd(cmd, 300)
                self._log(f"已启动常驻实例 {role}")
            else:
                cmd = control_cmd("start")
                self._run_cmd(cmd, 360)
                self._log("已恢复单实例 llama-server")

    def _run_cmd(self, cmd: list[str], timeout: float) -> None:
        """跑启动/停止命令；**不要用 capture_output**。

        ``-EnsureRunning`` 会派生长期运行的 llama-server；如果父进程把 stdout/stderr
        管道继承给子进程，``subprocess.run(capture_output=True)`` 会一直等到管道 EOF
        （即服务器退出）才返回，表现为「精调已结束但一直停在恢复服务」。改用临时
        文件收集输出，既不阻塞又能保留失败时的日志尾部。
        """
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            kwargs = {"cwd": str(ROOT), "stdout": out, "stderr": err,
                      "stdin": subprocess.DEVNULL, "timeout": timeout}
            if IS_WIN:
                kwargs["creationflags"] = CREATE_NO_WINDOW
            done = subprocess.run(cmd, **kwargs)
            if done.returncode != 0:
                out.seek(0)
                err.seek(0)
                tail = (decode_bytes(out.read()) + "\n" + decode_bytes(err.read())).strip()[-600:]
                raise TuneError("命令失败：" + tail)

    def _wait_port_down(self, port: int, timeout: float = 30.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if not port_in_use(port):
                return True
            time.sleep(0.4)
        return False


def _copy_simple(obj):
    if isinstance(obj, dict):
        return {k: _copy_simple(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_copy_simple(v) for v in obj]
    return obj


def _actual_params(params: dict, base_actual: dict) -> dict:
    """搜索内部口径（512 / 0）还原成配置口径（继承基线的空值）。"""
    p = normalized_params(params)
    base = normalized_params(base_actual)
    if p["ubatch_size"] == "512" and not base["ubatch_size"]:
        p["ubatch_size"] = ""
    if p["moe_cache_cpu_share"] in ("0", "0.0") and not base["moe_cache_cpu_share"]:
        p["moe_cache_cpu_share"] = ""
    return p


def _card_apply_payload(values: dict, role: str, info: dict, overrides: dict,
                        extra_apply: dict | None = None) -> dict:
    cur = card_settings(values, role)
    p = normalized_params(overrides)
    payload = {
        "n_gpu_layers": as_int(info.get("ngl"), 0),
        "ctx_size": as_int(info.get("ctx"), 8192),
        "parallel": as_int(cur.get("parallel"), 1),
        "cache_type_k": info.get("ctk") or "q8_0",
        "cache_type_v": info.get("ctv") or "q8_0",
        "flash_attn": "on" if cur.get("flash_attn") else "off",
        "max_tokens": as_int(info.get("max_tokens"), 4096),
        "vision": "true" if cur.get("vision") else "false",
        "web": "true" if cur.get("web") else "false",
        "extra_args": str(cur.get("extra_args") or ""),
        "cpu_moe": "true" if p["cpu_moe"] else "false",
        "n_cpu_moe": str(p["n_cpu_moe"]),
        "moe_cache_mib": str(p["moe_cache_mib"]),
        "moe_cache_cpu_share": p["moe_cache_cpu_share"],
        "ubatch_size": p["ubatch_size"],
        "engram_mode": str(info.get("engram_mode") or ""),
    }
    payload.update(info.get("sampling") or {})
    if extra_apply:
        payload.update(extra_apply)
    return payload


def _tune_overview(role: str) -> dict:
    values = parse_conf()
    roles = all_roles(values)
    role = str(role or "").strip().lower()
    if role not in roles:
        raise ValueError("未知模型：" + role)
    info = build_models(values).get(role) or {}
    hw = hardware_snapshot(exclude_role=role)
    si = server_info(values) or {}
    build = si.get("running_version") or si.get("version") or si.get("version_raw") or ""
    fp = tuner_cache.make_fingerprint(info, hw, build, PROBES_VERSION)
    entry = (tuner_cache.read_all() or {}).get(role) or {}
    tune = tuner_cache.tuned_record(entry)
    reasons = tuner_cache.stale_reasons(entry, fp)
    if tune and isinstance(tune.get("winner"), dict) and tune.get("winner"):
        try:
            if params_key(base_params_from_info(info)) != params_key(tune.get("winner")):
                reasons.append("模型卡上的精调参数已被改动（与上次精调结果不一致）")
        except Exception:  # noqa: BLE001 - 旧记录缺字段时不阻断状态返回
            pass
    rec = tune or {}
    baseline = rec.get("formula_baseline") or rec.get("baseline") or {}
    return {
        "role": role,
        "tuned": tune or None,
        "last_tune": entry.get("last_tune") if isinstance(entry.get("last_tune"), dict) else None,
        "stale": bool(reasons),
        "stale_reasons": reasons,
        "current_build": tuner_cache.build_key(build),
        "fingerprint": fp,
        "has_baseline": bool(baseline),
        "baseline": baseline,
        "threshold_pct": DEFAULT_THRESHOLD_PCT,
        "probes_version": PROBES_VERSION,
    }


# ---------------------------------------------------------------------------
#  对外入口（app 命名空间；路由调用）
# ---------------------------------------------------------------------------

TUNER = Tuner()


def tune_start(role: str = "", options: dict | None = None) -> dict:
    role = str(role or "").strip().lower()
    if not role:
        role = str(cfg_get(parse_conf(), "models", "active", "base") or "base")
    state = TUNER.start(role, options or {})
    return {"ok": True, "state": state}


def tune_status(role: str = "") -> dict:
    state = TUNER.snapshot()
    overview = None
    # 精调进行中不探测硬件/服务器：轮询每 1.5s 一次，此时还会把候选进程误当外来占用
    if role and not state.get("running"):
        try:
            overview = _tune_overview(role)
        except ValueError:
            overview = None
    state["overview"] = overview
    return state


def tune_cancel() -> dict:
    return {"ok": True, "state": TUNER.cancel()}


def tune_revert(role: str = "") -> dict:
    role = str(role or "").strip().lower()
    values = parse_conf()
    if role not in all_roles(values):
        raise ValueError("未知模型：" + role)
    entry = (tuner_cache.read_all() or {}).get(role) or {}
    rec = tuner_cache.tuned_record(entry)
    if not rec:
        raise ValueError("这张卡还没有已采纳的精调结果，无法回退")
    baseline = rec.get("formula_baseline") or rec.get("baseline")
    if not isinstance(baseline, dict):
        raise ValueError("精调记录里没有可用的公式基线")
    info = build_models(values).get(role) or {}
    base_p = normalized_params(baseline)
    payload = _card_apply_payload(values, role, info, base_p, {
        "tuned_build": "", "tuned_at": "", "tuned_fp": "",
    })
    result = apply_recommend({"model": role, "apply": payload})
    if isinstance(result, dict) and result.get("need_confirm"):
        return result
    tuner_cache.clear_tune(role)
    return {"ok": True, "role": role, "reverted_to": base_p,
            "written": (result or {}).get("written")}
