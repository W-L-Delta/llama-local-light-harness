# -*- coding: utf-8 -*-
"""一键推荐结果写回：校验字段、合并额外参数守卫、备份后写配置（不重启）。"""
from __future__ import annotations

from config import backup_conf, parse_conf, update_conf
from core.drafthead import default_draft_n_max
from core.extra_args import apply_guard
from core.helpers import as_bool, max_tokens_cap
from core.panelpaths import log
from core.panelproc import CACHE_TYPES
from models import SAMPLING_KEYS, all_roles, as_int, build_models

def apply_recommend(payload: dict) -> dict:
    """把建议值写回这张卡（只写配置，不重启）。"""
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower()
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    section = "gpu" if role == "base" else role
    p = payload.get("apply") or {}
    if not isinstance(p, dict):
        raise ValueError("apply 必须是对象")

    def _int(key, lo, hi):
        v = as_int(p.get(key), lo)
        return max(lo, min(hi, v))

    ngl = _int("n_gpu_layers", 0, 256)
    ctx = _int("ctx_size", 512, 1048576)
    parallel = _int("parallel", 1, 16)
    info = build_models(values).get(role) or {}
    # max_tokens 现在只在聊天输入区的胶囊里改；旧调用方/一键推荐不再带这个键时
    # 保留卡上当前值，不能按 _int 的下限悄悄改成 16。
    max_tokens = (min(_int("max_tokens", 16, 131072), max_tokens_cap(ctx, parallel))
                  if "max_tokens" in p
                  else as_int(info.get("max_tokens"), 4096))
    ctk = str(p.get("cache_type_k") or "q8_0").lower()
    ctv = str(p.get("cache_type_v") or "q8_0").lower()
    if ctk not in CACHE_TYPES or ctv not in CACHE_TYPES:
        raise ValueError("KV cache 类型不支持")
    fa = "on" if str(p.get("flash_attn") or "on").lower() in ("on", "true", "1", "yes") else "off"
    vision = "true" if str(p.get("vision") or "false").lower() in ("true", "1", "yes", "on") else "false"
    # MoE 卸载（W7-07）：一键推荐把「专家放内存」写成一等字段，不再塞进 extra_args。
    # 只在 payload 真带了这两个键时才覆盖，避免旧调用方把卡上已有的值清掉。
    want_cpu_moe = str(p.get("cpu_moe") or "false").strip().lower() in ("true", "1", "yes", "on")
    want_n_cpu_moe = _int("n_cpu_moe", 0, 256)
    eff_cpu_moe = want_cpu_moe if "cpu_moe" in p else bool(info.get("cpu_moe"))
    eff_n_cpu_moe = want_n_cpu_moe if "n_cpu_moe" in p else as_int(info.get("n_cpu_moe"), 0)
    if eff_cpu_moe and eff_n_cpu_moe:
        raise ValueError("--cpu-moe 与 --n-cpu-moe 只能二选一")
    # CEN-01：MoE 专家 GPU 缓存（一等字段）；只在 payload 带键时写
    want_moe_cache_mib = _int("moe_cache_mib", 0, 1048576)
    want_moe_cache_share = str(p.get("moe_cache_cpu_share") or "").strip()
    if want_moe_cache_share:
        try:
            share_v = float(want_moe_cache_share)
        except ValueError:
            raise ValueError("--moe-cache-cpu-share 需是 0..1 之间的数字") from None
        if share_v != share_v or not 0.0 <= share_v <= 1.0:
            raise ValueError("--moe-cache-cpu-share 需在 0..1 之间")
    eff_moe_cache_mib = (want_moe_cache_mib if "moe_cache_mib" in p
                         else as_int(info.get("moe_cache_mib"), 0))
    eff_moe_cache_share = (want_moe_cache_share if "moe_cache_cpu_share" in p
                           else str(info.get("moe_cache_cpu_share") or "").strip())
    # CEN-03：精调会写 ubatch_size（搜索参数之一）；只在该键出现时写
    want_ubatch = str(p.get("ubatch_size") or "").strip()
    if want_ubatch:
        if not want_ubatch.isdigit() or not 1 <= int(want_ubatch) <= 8192:
            raise ValueError("微批（-ub）需在 1..8192 之间（留空 = llama.cpp 默认）")
        eff_batch = str(info.get("batch_size") or "").strip()
        batch_num = int(eff_batch) if eff_batch.isdigit() else 2048
        if int(want_ubatch) > batch_num:
            raise ValueError("微批（-ub）不能大于批大小（-b）：%d > %d" % (int(want_ubatch), batch_num))
    eff_ubatch = (want_ubatch if "ubatch_size" in p
                  else str(info.get("ubatch_size") or "").strip())
    want_engram = str(p.get("engram_mode") or "").strip().lower()
    if "engram_mode" in p and want_engram not in ("", "ssd", "ram", "vram"):
        raise ValueError("Engram 位置只能是 ssd / ram / vram")
    eff_engram = (want_engram if "engram_mode" in p
                  else str(info.get("engram_mode") or "").strip().lower())
    if vision == "true" and not info.get("vision_ok"):
        raise ValueError("这张卡没有可用的 mmproj，不能开视觉")
    extra_args = str(p.get("extra_args") or "").replace("\n", " ").strip()

    updates = {section: {
        "n_gpu_layers": str(ngl),
        "ctx_size": str(ctx),
        "cache_type_k": ctk,
        "cache_type_v": ctv,
        "flash_attn": fa,
        "max_tokens": str(max_tokens),
        "parallel": str(parallel),
        "vision": vision,
        "extra_args": extra_args,
    }}
    if "cpu_moe" in p:
        updates[section]["cpu_moe"] = "true" if eff_cpu_moe else "false"
    if "n_cpu_moe" in p:
        updates[section]["n_cpu_moe"] = str(eff_n_cpu_moe)
    if "moe_cache_mib" in p:
        updates[section]["moe_cache_mib"] = str(eff_moe_cache_mib)
    if "moe_cache_cpu_share" in p:
        updates[section]["moe_cache_cpu_share"] = eff_moe_cache_share
    if "ubatch_size" in p:
        updates[section]["ubatch_size"] = eff_ubatch
    # CEN-02/CEN-03：精调元数据（空值 = 清掉，回退公式基线时用）
    for meta_key in ("tuned_build", "tuned_at", "tuned_fp"):
        if meta_key in p:
            updates[section][meta_key] = str(p.get(meta_key) or "").strip()[:400]
    if "engram_mode" in p:
        updates[section]["engram_mode"] = eff_engram
    for key in SAMPLING_KEYS:
        raw = p.get(key)
        if raw in (None, ""):
            continue
        try:
            float(str(raw))
        except ValueError:
            raise ValueError(f"采样参数 {key} 不是数字：{raw}") from None
        updates[section][key] = str(raw).strip()

    # 额外启动参数优先：与 /api/apply 同一口径，有冲突先让确认（确认后带 force 重发）
    sampling_eff = dict(info.get("sampling") or {})
    sampling_eff.update({k: updates[section][k] for k in SAMPLING_KEYS if k in updates[section]})
    effective = {
        "model": str(info.get("path") or ""),
        "ctx": ctx, "ngl": ngl,
        "threads": info.get("threads") or 8,
        "parallel": parallel,
        "threads_batch": str(info.get("threads_batch") or ""),
        "batch_size": str(info.get("batch_size") or ""),
        "ubatch_size": eff_ubatch,
        "cont_batching": bool(info.get("cont_batching", True)),
        "ctk": ctk, "ctv": ctv, "fa": fa == "on",
        "sampling": sampling_eff,
        "mtp": bool(info.get("mtp")),
        "mtp_model": str(info.get("mtp_model") or ""),
        # 草稿头类型与 block size：冲突检测要按 DSpark 生成 draft-dspark / 正确默认 n-max
        "draft_type": str(info.get("draft_type") or "mtp"),
        "draft_block_size": as_int(info.get("draft_block_size"), 0),
        "draft_threads": str(info.get("draft_threads") or ""),
        "draft_threads_batch": str(info.get("draft_threads_batch") or ""),
        "draft_n_max": (str(info.get("draft_n_max") or "")
                        or default_draft_n_max(info.get("draft_type"),
                                               info.get("draft_block_size") or 0)),
        "draft_n_min": str(info.get("draft_n_min") or ""),
        "thinking_budget": as_int(info.get("think_max_tok"), 0),
        "no_kv_offload": bool(info.get("no_kv_offload")),
        "no_op_offload": bool(info.get("no_op_offload")),
        "mlock": bool(info.get("mlock")),
        "no_mmap": bool(info.get("no_mmap")),
        "cpu_moe": eff_cpu_moe,
        "n_cpu_moe": eff_n_cpu_moe,
        "moe_cache_mib": eff_moe_cache_mib,
        "moe_cache_cpu_share": eff_moe_cache_share,
        "engram_mode": eff_engram,
        "engram_path": str(info.get("engram_path_cfg") or ""),
    }
    guard = apply_guard(effective, extra_args, as_bool(payload.get("force")))
    if guard:
        return guard
    backup_conf()
    update_conf(updates)
    log(f"recommend applied: {role} ngl={ngl} ctx={ctx} parallel={parallel} kv={ctk}/{ctv} ")
    return {"ok": True, "role": role, "written": updates[section]}
