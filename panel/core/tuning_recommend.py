# -*- coding: utf-8 -*-
"""推荐与落盘辅助：问卷归一化、建议值/预算/原因构建、extra_args 清理（供 core.tuning 门面使用）。"""
from __future__ import annotations

import os
import re

from config import resolve_path
from core.panelproc import CACHE_TYPES
from core.recommend import compute_buffer_mb
from models import SAMPLING_KEYS, as_int, image_size

PURPOSE_PROFILES = {
    "chat": {
        "max_tokens": 4096,
        "sampling": {"temp": "0.80", "top_p": "0.95", "top_k": "40", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.05", "repeat_last_n": "64"},
    },
    "code": {
        "max_tokens": 8192,
        "sampling": {"temp": "0.25", "top_p": "0.90", "top_k": "20", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.03", "repeat_last_n": "64"},
    },
    "longtext": {
        "max_tokens": 8192,
        "sampling": {"temp": "0.60", "top_p": "0.90", "top_k": "30", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.05", "repeat_last_n": "128"},
    },
    "translate": {
        "max_tokens": 4096,
        "sampling": {"temp": "0.20", "top_p": "0.90", "top_k": "20", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.03", "repeat_last_n": "64"},
    },
    "rp": {
        "max_tokens": 4096,
        "sampling": {"temp": "1.00", "top_p": "0.98", "top_k": "60", "min_p": "0.02",
                     "presence_penalty": "0.30", "frequency_penalty": "0.10",
                     "repeat_penalty": "1.08", "repeat_last_n": "128"},
    },
}
PURPOSE_ORDER = ("code", "translate", "longtext", "rp", "chat")


_INT_TOKEN_RE = re.compile(r"^[+-]?\d+$")


def _extra_without_nmoe(text: str) -> str:
    """删掉 extra_args 里的 ``--n-cpu-moe`` / ``--cpu-moe``（包括它们带的数值）。

    以前只按 token 前缀删 flag，``--n-cpu-moe 37`` 会留下孤立的 ``37``；第二次
    推荐把它一起写回去（``"37 --n-cpu-moe 37"``），启动脚本按空白切分后
    llama-server 把 ``37`` 当未知参数直接退出。这里按「flag + 可选值」消费 token。
    """
    tokens = str(text or "").split()
    out: list[str] = []
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low == "--n-cpu-moe":
            # 空格形式的 ``--n-cpu-moe 37``：下一个 token 是整数就一起吃掉；
            # 不是整数（配置写坏了/后面紧跟别的 flag）就只删 flag，别误删参数
            if i + 1 < len(tokens) and _INT_TOKEN_RE.match(tokens[i + 1]):
                i += 2
            else:
                i += 1
            continue
        if low.startswith("--n-cpu-moe=") or low.startswith("--cpu-moe=") or low == "--cpu-moe":
            # 等号形式 ``--n-cpu-moe=37`` 是单个 token；``--cpu-moe`` 是布尔 flag
            i += 1
            continue
        out.append(tokens[i])
        i += 1
    return " ".join(out)


def _extra_with_moe(extra: str, nmoe: int) -> str:
    """清掉旧的 CPU-MoE 参数后，按需写回唯一一个 ``--n-cpu-moe N``。

    重复推荐必须幂等：先整段消费旧值，再写新值，不能残留旧数字或重复 flag。
    """
    cleaned = _extra_without_nmoe(extra)
    if nmoe:
        return (cleaned + f" --n-cpu-moe {int(nmoe)}").strip()
    return cleaned


def _rec_ram_reserve(ans: dict) -> float:
    """推荐询问页的「系统内存预留（GB）」；缺省/非法回落 3，范围 0~256。"""
    default = 3.0
    try:
        v = float(ans.get("ram_reserve_gb", default))
    except (TypeError, ValueError):
        v = default
    if v != v:                         # NaN
        v = default
    return round(max(0.0, min(256.0, v)), 2)


def _rec_answers(ans: dict, meta: dict) -> tuple:
    """问卷 → 用途/质量/上下文/开关；按训练上下文收窄每会话 ctx（-c 是总量）。"""
    purposes = [p for p in (ans.get("purposes") or ["chat"]) if p in PURPOSE_PROFILES] or ["chat"]
    purpose = next((p for p in PURPOSE_ORDER if p in purposes), "chat")
    profile = PURPOSE_PROFILES[purpose]
    quality = max(0, min(100, as_int(ans.get("quality"), 60)))
    ctx_per = max(2048, min(as_int(ans.get("ctx_per"), 32768), 262144))
    sessions = max(1, min(as_int(ans.get("sessions"), 1), 8))
    offload_ok = bool(ans.get("offload"))
    want_vision = bool(ans.get("vision"))
    want_web = bool(ans.get("web"))

    notes = []
    ctx_train = int(meta.get("ctx_train") or 0)
    if ctx_train and ctx_per * sessions > ctx_train:
        ctx_per = max(2048, ctx_train // sessions)
        notes.append(f"模型训练上下文只有 {ctx_train}，每会话上下文收到 {ctx_per}")
    # llama.cpp 的 -c 是总量：每会话 × 并发
    ctx = ctx_per * sessions

    # 高级选项 KV：显式选择则 K/V 都写该类型（与 /api/apply 同一份 CACHE_TYPES）。
    # auto 只选对称档：质量 ≥33 先用 q8_0/q8_0，<33 用省显存的 q4_0/q4_0。
    # 中间质量档的 q8_0/q8_0 若全上卡装不下请求的上下文，recommend_card 会在预算闸门处
    # 退回 q4_0/q4_0；不再自动推荐实测更慢的混合 q8_0/q4_0。
    kv_choice = str(ans.get("kv") or "auto").strip().lower()
    if kv_choice in CACHE_TYPES:
        ctk, ctv = kv_choice, kv_choice
    elif quality < 33:
        ctk, ctv = "q4_0", "q4_0"
    else:
        ctk, ctv = "q8_0", "q8_0"
    return (purposes, purpose, profile, quality, ctx_per, sessions, offload_ok,
            want_vision, want_web, notes, ctx, ctk, ctv)


def _rec_no_gpu_result(role: str, info: dict, cur: dict, purposes: list, quality: int,
                       ctx_per: int, sessions: int, offload_ok: bool, want_vision: bool,
                       want_web: bool, hw: dict, meta: dict,
                       ram_reserve_gb: float = 3.0) -> dict:
    """探测不到 NVIDIA 显存时保留当前值并说明，不瞎给一套更差的参数。"""
    # 探测不到 NVIDIA 显存（没独显 / 驱动没装 / nvidia-smi 不在 PATH）：
    # 不要瞎给一套更差的参数（以前会一路缩到 ngl=0、ctx=2048），保留当前值并说明
    keep = {
        "n_gpu_layers": str(info.get("ngl", "")),
        "ctx_size": str(info.get("ctx", "")),
        "parallel": str(cur["parallel"]),
        "cache_type_k": info.get("ctk") or "q8_0",
        "cache_type_v": info.get("ctv") or "q8_0",
        "flash_attn": "on" if cur["flash_attn"] else "off",
        "max_tokens": str(info.get("max_tokens", "")),
        "extra_args": cur.get("extra_args") or "",
        "vision": "true" if cur["vision"] else "false",
        "moe_cache_mib": str(as_int(info.get("moe_cache_mib"), 0)),
        "moe_cache_cpu_share": str(info.get("moe_cache_cpu_share") or ""),
    }
    return {
        "role": role,
        "label": info.get("label") or role,
        "answers": {"purposes": purposes, "quality": quality, "ctx_per": ctx_per,
                    "sessions": sessions, "offload": offload_ok,
                    "vision": want_vision, "web": want_web,
                    "ram_reserve_gb": ram_reserve_gb},
        "hardware": hw,
        "gguf": meta,
        "current": dict(keep),
        "proposed": keep,
        "budget": {"vram_total_mb": 0, "vram_others_mb": 0, "reserve_mb": 400,
                   "available_mb": 0, "weights_mb": 0, "weights_gpu_mb": 0,
                   "kv_mb": 0, "kv_gpu_mb": 0, "buffer_mb": 0, "mmproj_mb": 0,
                   "mtp_mb": 0, "moe_cache_mib": 0,
                   "engram_mb": 0, "engram_mode": "", "engram_gpu_mb": 0,
                   "engram_ram_mb": 0, "engram_note": "", "vram_warning": False,
                   "peak_mb": 0, "gpu_share": 1, "fits": False, "vram_fits": False},
        "estimate": {"tps": 0, "tps_src": "探测不到显存", "params_b": 0, "quality_tier": "未知"},
        "reasons": [],
        "notes": ["探测不到 NVIDIA 显存（nvidia-smi 不可用 / 没有可用的独显驱动），算不出预算。"
                  "已保留当前参数、不做改动；装好驱动后重试，或手动调 CPU 参数。"],
        "gpu_missing": True,
    }


def _rec_vision(info: dict, want_vision: bool, notes: list) -> tuple[float, bool]:
    """算视觉投影显存；这张卡没有可用 mmproj 时提示并保持关闭。"""
    mmproj_mb = 0.0
    vision = False
    if want_vision:
        if info.get("vision_ok") and info.get("mmproj"):
            p = resolve_path(info["mmproj"])
            mmproj_mb = image_size(p) / (1024 * 1024) if p.exists() else 0
            vision = True
            notes.append(f"视觉投影约占 {mmproj_mb:.0f} MiB 显存（{os.path.basename(info['mmproj'])}）")
        else:
            notes.append("这张卡没有可用的 mmproj，视觉已关闭：" + (info.get("vision_reason") or "未配置投影"))
    return mmproj_mb, vision


def _rec_proposed(profile: dict, ngl: int, ctx: int, sessions: int, ctk: str, ctv: str,
                  cpu_moe: bool, n_cpu_moe: int, extra: str, vision: bool,
                  want_web: bool, auto_engram: str, moe_cache_mib: int = 0,
                  moe_cache_cpu_share: str = "", ubatch_size: str = "") -> dict:
    """一键推荐要写进配置卡段的值（采样参数按用途档追加）。"""
    proposed = {
        "n_gpu_layers": str(ngl),
        "ctx_size": str(ctx),
        "parallel": str(sessions),
        "cache_type_k": ctk,
        "cache_type_v": ctv,
        "flash_attn": "on",
        "max_tokens": str(profile["max_tokens"]),
        "cpu_moe": "true" if cpu_moe else "false",
        "n_cpu_moe": str(n_cpu_moe),
        # CEN-01：MoE 缓存是一等字段；一键推荐不擅自关掉/改写它
        "moe_cache_mib": str(int(moe_cache_mib or 0)),
        "moe_cache_cpu_share": str(moe_cache_cpu_share or ""),
        "extra_args": extra,
        "vision": "true" if vision else "false",
    }
    # 只有 CPU 专家 MoE 需要自动调 ub（dense 全 GPU / MoE 全上卡不写这个键）。
    if ubatch_size:
        proposed["ubatch_size"] = str(ubatch_size)
    proposed.update(profile["sampling"])
    if auto_engram:
        proposed["engram_mode"] = auto_engram
    return proposed


def _rec_current(info: dict, cur: dict, cur_engram: str) -> dict:
    """卡上当前的生效值（用于推荐前后对比）。"""
    return {
        "n_gpu_layers": str(info.get("ngl")),
        "ctx_size": str(info.get("ctx")),
        "parallel": str(cur["parallel"]),
        "cache_type_k": info.get("ctk"),
        "cache_type_v": info.get("ctv"),
        "flash_attn": "on" if cur["flash_attn"] else "off",
        "max_tokens": str(info.get("max_tokens")),
        "cpu_moe": "true" if info.get("cpu_moe") else "false",
        "n_cpu_moe": str(as_int(info.get("n_cpu_moe"), 0)),
        "moe_cache_mib": str(as_int(info.get("moe_cache_mib"), 0)),
        "moe_cache_cpu_share": str(info.get("moe_cache_cpu_share") or ""),
        "ubatch_size": str(info.get("ubatch_size") or ""),
        "engram_mode": cur_engram,
        "extra_args": cur.get("extra_args") or "",
        "vision": "true" if cur["vision"] else "false",
        "web": "true" if cur["web"] else "false",
        **{k: (info.get("sampling") or {}).get(k, "") for k in SAMPLING_KEYS},
    }


def _rec_budget(hw: dict, avail: int, weights_mb: float, split: dict, share: float,
                kv_total: float, ctx: int, mmproj_mb: float, draft_mb: float,
                peak: float, fits: bool, vram_fits: bool,
                moe_cache_mib: float = 0.0, buffer_mb: float | None = None,
                kv_share: float | None = None) -> dict:
    """显存预算明细（界面「预算」一栏）。

    `share` 是**权重**在 GPU 上的比例（MoE 专家下 CPU 时会变小）；KV 另按
    `kv_share = min(1, ngl / layers)` 算：`--n-cpu-moe` 只把专家挪走，注意力层仍在
    GPU，KV 不能跟 `share` 一起折（否则界面权重+KV+buffer 之和凑不出 `peak_mb`）。
    """
    buffer_used = compute_buffer_mb(ctx) if buffer_mb is None else buffer_mb
    kv_gpu_share = share if kv_share is None else kv_share
    return {
        "vram_total_mb": hw["vram_total_mb"],
        "vram_others_mb": hw["vram_others_mb"],
        "vram_foreign_mb": hw.get("vram_foreign_mb", 0),
        "vram_foreign_procs": hw.get("vram_foreign_procs", []),
        "reserve_mb": 400,
        "available_mb": round(avail),
        "weights_mb": round(weights_mb),
        "engram_mb": round(split["engram_mb"]),
        "engram_mode": split["mode"],
        "engram_gpu_mb": round(split["gpu_mb"]),
        "engram_ram_mb": round(split["ram_mb"]),
        "engram_note": split["note"],
        "vram_warning": bool(split["vram_warning"]),
        "weights_gpu_mb": round(weights_mb * share),
        "kv_mb": round(kv_total),
        "kv_gpu_mb": round(kv_total * kv_gpu_share),
        "buffer_mb": round(buffer_used),
        "mmproj_mb": round(mmproj_mb),
        "mtp_mb": round(draft_mb),
        "moe_cache_mib": round(float(moe_cache_mib or 0)),
        "peak_mb": round(peak),
        "gpu_share": round(share, 3),
        "fits": fits,
        "vram_fits": vram_fits,
    }


def _rec_reasons(purposes: list, purpose: str, profile: dict, ctx_per: int, sessions: int,
                 ctx: int, quality: int, ctk: str, ctv: str, hw: dict,
                 cpu_moe: bool, experts: int, experts_used: int) -> list:
    """推荐理由（写进界面「为什么」一栏）。"""
    reasons = [
        f"用途：{'/'.join(purposes)} → 采样偏向「{purpose}」，max_tokens {profile['max_tokens']}",
        f"每会话 {ctx_per} × 并发 {sessions} = 总上下文 {ctx}（llama.cpp 的 -c 是总量）",
        f"质量 {quality}% → KV 量化 {ctk}/{ctv}",
    ]
    if hw["vram_others_mb"]:
        reasons.append(f"已扣除其它常驻实例占用的 {hw['vram_others_mb']} MiB")
    if cpu_moe:
        reasons.append(f"整模型装不进显存 → 自动勾选「专家放内存」（{experts} 专家 / {experts_used} 激活），"
                       "注意力层仍全上 GPU；新手不用自己判断")
    return reasons
