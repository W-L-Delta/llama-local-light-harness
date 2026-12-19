# -*- coding: utf-8 -*-
"""精调探针 fixture、响应指标与 duel 判定（纯函数，无 I/O）。"""
from __future__ import annotations

import math

from core.tuner_types import DEFAULT_THRESHOLD_PCT, PROBE_NAMES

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
