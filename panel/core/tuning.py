# -*- coding: utf-8 -*-
"""调参参考与一键推荐（门面 + 入口）。

按职责拆成三块（2026-12，行为零变化）：
* ``core.tuning_calc``：纯计算/显存预算（foreign_vram_mb、Engram 表位置、KV/offload/MoE 分摊）；
* ``core.tuning_recommend``：问卷归一化、建议值/预算/原因构建、extra_args 清理；
* ``core.tuning``（本模块）：对外 API 门面 + 入口与硬件探测，逐个 re-export 保持老导入点
  （``from core.tuning import ...``）不变。

**入口与探测函数不搬走**：运行期与测试会 monkeypatch 本模块命名空间里的
``parse_conf`` / ``hardware_snapshot`` / ``current_server_pids`` / ``load_bench`` 等名字
（见 tests/test_recommend*.py、test_engram_budget.py）；把入口挪到子模块会让这些 patch
失效，因此这里只把纯计算/纯构建的部分拆出去。

依赖：panelproc（池/端口）、panelhwinfo（显存/内存）、core.recommend（预算与估算）、
models（模型卡与参数）、panelsess（web_cfg）、panelpaths（log）。
bench.json 的读写拆到 core/bench.py，这里 re-export load_bench / save_bench 保持对外名字不变。
本模块只做计算与建议，不改进程状态。
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from config import (ROOT, parse_conf, cfg_get, backup_conf, update_conf,
                     resolve_path)
from core.bench import load_bench, save_bench  # noqa: F401  re-export：app/ops 仍从 core.tuning 导入
from core.engram import budget as engram_budget
from core.extra_args import apply_guard
from core.gguf import gguf_meta
from core.helpers import as_bool
from core.panelhwinfo import (gpu_info, gpu_process_mem, memory_channels, memory_info,
                              process_names)
from core.panelpaths import IS_WIN, PID_FILE, log
from core.panelproc import (CACHE_TYPES, pid_alive, pid_is_llama_server, pool_cfg,
                            pool_instance_info)
from core.panelsess import web_cfg
from core.systemd import unit_state
from core.recommend import (
    active_weights_mb,
    compute_buffer_mb,
    estimate_tps,
    gpu_share,
    kv_cache_mb,
    layer_count,
    moe_ram_budget,
    mtp_mb,
    need_mb as gpu_need_mb,
    params_b as estimate_params_b,
    pick_offload,
    quality_tier,
)
from models import (
    SAMPLING_KEYS,
    as_int,
    all_roles,
    build_models,
    card_settings,
    image_size,
)
from core.tuning_calc import (  # 拆分后仍从本模块 re-export，且入口内部要用
    _proc_pid,
    _rec_engram,
    _rec_moe,
    _rec_offload,
    foreign_vram_mb,
)
from core.tuning_recommend import (  # 拆分后仍从本模块 re-export，且入口内部要用
    PURPOSE_ORDER,
    PURPOSE_PROFILES,
    _INT_TOKEN_RE,
    _extra_with_moe,
    _extra_without_nmoe,
    _rec_answers,
    _rec_budget,
    _rec_current,
    _rec_no_gpu_result,
    _rec_proposed,
    _rec_ram_reserve,
    _rec_reasons,
    _rec_vision,
)

__all__ = [
    "PURPOSE_ORDER",
    "PURPOSE_PROFILES",
    "SAMPLING_KEYS",
    "apply_recommend",
    "card_parts_mb",
    "current_server_pids",
    "foreign_vram_mb",
    "hardware_snapshot",
    "load_bench",
    "recommend_card",
    "save_bench",
    "tuning_reference",
]

# PID 校验的实现只剩一份（core.proc_panel.pid_is_llama_server），这里保留旧名字：
# 池/推荐/控制台三处必须同一口径，「各自实现一份」正是审计 P1-1 的成因。
_pid_is_llama_server = pid_is_llama_server


MIB = 1024.0 * 1024.0


def card_parts_mb(info: dict) -> dict:
    """W3-08：卡的四分量（主干 / Engram / MTP / 投影）与合计，单位 MiB。

    用 `weights_size` 而不是 `size`：内置 Engram 表不混进主干参数/参数量。
    缺字段时回退到旧口径（`size`）以兼容旧调用/测试。
    """
    info = info or {}

    def mb(value):
        return float(value or 0) / MIB

    backbone = info.get("weights_size")
    if backbone is None:
        backbone = info.get("size") or 0
    out = {
        "backbone_mb": mb(backbone),
        "engram_mb": mb(info.get("engram_size")),
        "mtp_mb": mb(info.get("mtp_size")),
        "mmproj_mb": mb(info.get("mmproj_size")),
    }
    out["total_mb"] = sum(out.values())
    return out


def current_server_pids(values: dict, instances: dict | None = None) -> set[int]:
    """本机当前 llama-server 的 PID 集合（用于从「其它程序占显存」里排除自己）。

    来源与 ``ctl.resolve_pid_uptime`` 一致：
    * 常驻池：所有 running 实例各自在 ``logs/llama-server-<port>.pid`` 里记了 PID；
    * 单实例：启动脚本写的 ``logs/llama-server.pid``（systemd 前台启动也会写）；
      PID 文件缺失/残留时，Linux 再问一次 systemd 单元的主进程。
    """
    pids: set[int] = set()
    for inst in (instances or {}).values():
        if not inst.get("running"):
            continue
        try:
            pid = int(inst.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid > 0:
            pids.add(pid)
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8-sig").strip())
    except (OSError, ValueError):
        pid = 0
    if pid > 0 and _pid_is_llama_server(pid):
        pids.add(pid)
    if not IS_WIN and not pids:
        try:
            state = unit_state()
        except Exception:  # noqa: BLE001
            state = {}
        try:
            pid = int(state.get("main_pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if state.get("active") == "active" and pid > 0:
            pids.add(pid)
    return pids


def hardware_snapshot(exclude_role: str = "") -> dict:
    """探测硬件 + 算「这张卡能用多少显存」。

    口径：**总显存 − 别的常驻实例 − 非模型进程 − 预留**。
    本卡自己正在跑的那份不加回也不扣掉——本机 llama-server 的 PID 由
    `current_server_pids` 按 PID 排除在外，而重启会先释放它，所以等价于「加回自己」。
    """
    values = parse_conf()
    # 不要 force：/api/tuning-reference 是 2.5s 轮询，force 会每 2.5s spawn 一个
    # nvidia-smi（审计 P2-1）。gpu_info 自带 TTL 缓存，推荐对几秒的偏差不敏感。
    gpu = gpu_info() or {}
    mem = memory_info(0) or {}
    total = int(gpu.get("total_mb") or 0)
    others = 0
    instances: dict = {}
    if pool_cfg(values)["enabled"]:
        instances = pool_instance_info(values)
        for role, inst in instances.items():
            if role == exclude_role or not inst.get("running"):
                continue
            others += int(inst.get("vram_measured_mb") or inst.get("vram_mb")
                          or inst.get("vram_est_mb") or 0)
    try:
        procs = gpu_process_mem() or {}
    except Exception:  # noqa: BLE001
        procs = {}
    try:
        own_pids = current_server_pids(values, instances)
    except Exception:  # noqa: BLE001  探测失败不能把推荐打挂
        own_pids = set()
    wanted = [pid for pid in map(_proc_pid, (procs or {}))
              if pid and pid not in own_pids]
    try:
        proc_names = process_names(wanted) if wanted else {}
    except Exception:  # noqa: BLE001
        proc_names = {}
    foreign, foreign_names = foreign_vram_mb(procs, exclude_pids=own_pids, names=proc_names)
    try:
        ch = memory_channels()
    except Exception:  # noqa: BLE001
        ch = {"count": 0, "bandwidth_gbs": 0.0}
    try:
        free_disk = shutil.disk_usage(str(ROOT)).free / (1024 ** 3)
    except OSError:
        free_disk = 0.0
    return {
        "gpu_name": gpu.get("name") or "",
        "vram_total_mb": total,
        "vram_used_mb": int(gpu.get("used_mb") or 0),
        "vram_others_mb": others,
        "vram_foreign_mb": foreign,
        "vram_foreign_procs": foreign_names[:6],
        "vram_free_mb": max(0, total - others - foreign - 400),   # 留 400MB 给桌面
        "ram_total_gb": float(mem.get("total_gb") or 0),
        "ram_used_gb": float(mem.get("used_gb") or 0),
        "ram_channels": ch.get("count", 0),
        "ram_bw_gbs": ch.get("bandwidth_gbs", 0.0),
        "cpu_threads": os.cpu_count() or 0,
        "disk_free_gb": round(free_disk, 1),
    }


def tuning_reference(role: str = "") -> dict:
    """按本机硬件 + 当前模型/配置生成“调参参考”，不写配置、不依赖问卷。"""
    values = parse_conf()
    roles = all_roles(values)
    role = str(role or "").strip().lower() or cfg_get(values, "models", "active", "base")
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    info = build_models(values).get(role) or {}
    meta = gguf_meta(info.get("path") or "")
    cur = card_settings(values, role)
    hw = hardware_snapshot(exclude_role=role)
    layers = layer_count(meta)
    experts = int(meta.get("experts") or 0)
    experts_used = int(meta.get("experts_used") or 0)
    ctx_train = int(meta.get("ctx_train") or 0)
    ngl = as_int(info.get("ngl"), 0)
    ctx = as_int(info.get("ctx"), 0)
    parallel = as_int(cur.get("parallel"), 1)
    ctk = str(info.get("ctk") or "q8_0")
    ctv = str(info.get("ctv") or "q8_0")
    size_mb = (info.get("size") or 0) / (1024 * 1024)
    parts = card_parts_mb(info)
    # Engram（W3-05）：按 mode 拆主干/表；没配置位置时 budget() 保持旧口径（表当普通权重）
    split = engram_budget(info)
    weights_budget_mb = split["weights_mb"]
    share = min(1.0, (ngl / layers) if layers and ngl > 0 else 0.0)
    try:
        kv_mb = kv_cache_mb(meta, ctx, ctk, ctv) if ctx > 0 else 0.0
    except Exception:
        kv_mb = 0.0
    buffer_mb = compute_buffer_mb(ctx) if ctx > 0 else 0.0
    mmproj_mb = 0.0
    if info.get("vision_ok") and info.get("mmproj") and cur.get("vision"):
        mp = resolve_path(info["mmproj"])
        mmproj_mb = image_size(mp) / (1024 * 1024) if mp.exists() else 0.0
    draft_mb = mtp_mb(info)
    moe_cache_mib = max(0, as_int(info.get("moe_cache_mib"), 0))
    peak_mb = (weights_budget_mb * share + kv_mb * share + buffer_mb + mmproj_mb
               + split["gpu_mb"] + draft_mb + moe_cache_mib)
    total = int(hw.get("vram_total_mb") or 0)
    used = int(hw.get("vram_used_mb") or 0)
    used_pct = (used / total * 100.0) if total > 0 else 0.0
    extra = str(cur.get("extra_args") or "")
    # 一键推荐/控制台写的是卡的一等字段 cpu_moe / n_cpu_moe（在 build_models 的 info 里，
    # card_settings 不含它们）；旧版 extra_args 的 --cpu-moe / --n-cpu-moe 继续兼容。
    has_cpu_moe = (
        bool(info.get("cpu_moe"))
        or as_int(info.get("n_cpu_moe"), 0) > 0
        or bool(cur.get("cpu_moe"))
        or as_int(cur.get("n_cpu_moe"), 0) > 0
        or bool(re.search(r"(?:^|\s)--(?:n-cpu-moe|cpu-moe)(?:\s|=|$)", extra))
    )

    items = []
    def item(code, level, values=None):
        items.append({"code": code, "level": level, "values": values or {}})

    if not info:
        item("no_model", "warn")
    elif total <= 0:
        item("no_gpu", "warn")
    else:
        if layers <= 0:
            item("ngl_unknown", "info", {"ngl": ngl})
        elif ngl >= layers:
            item("ngl_all", "ok", {"ngl": ngl, "layers": layers})
        else:
            item("ngl_partial", "info", {"ngl": ngl, "layers": layers})
        if used_pct >= 85:
            item("vram_high", "warn", {"used": used, "total": total, "pct": round(used_pct)})
        elif used_pct and used_pct < 70:
            item("vram_headroom", "ok", {"free": max(0, total - used), "total": total})
        if ctx_train and ctx > ctx_train:
            item("ctx_over_train", "warn", {"ctx": ctx, "train": ctx_train})
        elif ctx >= 32768:
            item("ctx_large", "info", {"ctx": ctx, "kv": round(kv_mb)})
        q8 = ctk.startswith("q8") if ctk else False
        q4 = ctk.startswith("q4") if ctk else False
        if q8 and ctv.startswith("q8") and (used_pct >= 75 or ctx >= 32768):
            item("kv_quant", "info", {"kv": round(kv_mb), "ctk": ctk, "ctv": ctv})
        elif q4 and ctv.startswith("q4"):
            item("kv_low", "ok", {"ctk": ctk, "ctv": ctv})
        if not cur.get("flash_attn"):
            item("flash_off", "info")
        if experts > 1:
            if has_cpu_moe:
                item("moe_active", "ok", {"experts": experts})
            else:
                item("moe_hint", "info", {"experts": experts})
        if parallel > 1:
            item("parallel", "info", {"parallel": parallel, "ctx": ctx})
        bench = load_bench().get(role) or {}
        if bench.get("tps"):
            item("bench", "info", {"tps": round(float(bench["tps"]), 1), "ctx": bench.get("ctx") or "—"})
    # Engram（W3-05）：位置决定预算去向；没选位置也提示一句，避免按普通权重白算
    if split["engram_mb"] > 0:
        size_gb = round(split["engram_mb"] / 1024.0, 1)
        if split["mode"] == "ssd":
            item("engram_ssd", "ok", {"size": size_gb, "cache": round(split["ram_mb"])})
        elif split["mode"] == "ram":
            item("engram_ram", "info", {"size": size_gb})
        elif split["mode"] == "vram":
            item("engram_vram", "warn", {"size": size_gb})
        else:
            item("engram_mode_unset", "info", {"size": size_gb})
    item("recommend_hint", "info")

    # 只保留最有信息量的前 8 条；warn 优先
    order = {"warn": 0, "ok": 1, "info": 2}
    items = sorted(items, key=lambda x: order.get(x["level"], 3))[:8]
    return {
        "role": role,
        "label": info.get("label") or role,
        "facts": {
            "gpu": hw.get("gpu_name") or "",
            "vram_total": total,
            "vram_used": used,
            "vram_free": int(hw.get("vram_free_mb") or 0),
            "ram_total": round(float(hw.get("ram_total_gb") or 0), 1),
            "cpu_threads": int(hw.get("cpu_threads") or 0),
            "model": info.get("label") or role,
            "file": Path(info.get("path") or "").name if info.get("path") else "",
            "quant": info.get("quant") or "",
            "size_mb": round(size_mb),
            "backbone_mb": round(parts["backbone_mb"]),
            "mtp_size_mb": round(parts["mtp_mb"]),
            "mmproj_size_mb": round(parts["mmproj_mb"]),
            "bundle_mb": round(parts["total_mb"]),
            "layers": layers,
            "experts": experts,
            "ngl": ngl,
            "ctx": ctx,
            "ctx_train": ctx_train,
            "parallel": parallel,
            "ctk": ctk,
            "ctv": ctv,
            "flash_attn": bool(cur.get("flash_attn")),
            "kv_mb": round(kv_mb),
            "weights_mb": round(weights_budget_mb),
            "engram_mb": round(split["engram_mb"]),
            "engram_mode": split["mode"],
            "engram_gpu_mb": round(split["gpu_mb"]),
            "engram_ram_mb": round(split["ram_mb"]),
            "engram_vram_warning": bool(split["vram_warning"]),
            "engram_note": split["note"],
            "mtp_mb": round(draft_mb),
            "moe_cache_mib": moe_cache_mib,
            "peak_mb": round(peak_mb),
            "vram_pct": round(used_pct),
        },
        "items": items,
    }


def _rec_context(payload: dict, values: dict) -> tuple:
    """解析要推荐的那张卡：role / info / gguf 元数据 / 当前设置 / 真实量化。"""
    role = str(payload.get("model") or "").strip().lower() or cfg_get(values, "models", "active", "base")
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    info = build_models(values).get(role) or {}
    meta = gguf_meta(info.get("path") or "")
    cur = card_settings(values, role)
    # 这张卡的量化格式（build_models 从文件名解析，和扫描页同一口径）：
    # 反推参数量、质量档、激活权重都按真实量化算；以前字段缺失只能按 Q4 的
    # 0.58 bpp 硬估，Q5/Q8/F16 的卡参数量与质量/速度都会失真（审计 P2-22）。
    quant = str(info.get("quant") or "")
    return role, info, meta, cur, quant


def _rec_speed(role: str, info: dict, quant: str, weights_mb: float, experts: int,
               experts_used: int, hw: dict, ngl: int, layers: int, nmoe: int,
               ctx: int) -> tuple[float, str]:
    """速度估计：优先这张卡实测 tok/s，否则按量化/带宽粗估（MoE 按激活权重）。"""
    # 速度：优先用这张卡实测过的 tok/s（同一张卡，ctx 不同也给个数，只是标注出来）
    bench = load_bench().get(role) or {}
    tps_src = ""
    tps = 0.0
    if bench.get("tps"):
        tps = float(bench["tps"])
        bench_ctx = int(bench.get("ctx") or 0)
        tps_src = f"实测（ctx {bench_ctx or '—'}）"
        if ctx and bench_ctx and abs(bench_ctx - ctx) > max(4096, ctx // 4):
            tps_src += "，与当前 ctx 不同"
    else:
        active_mb = active_weights_mb(
            weights_mb, experts, experts_used,
            str(info.get("label") or "") + " " + str(info.get("file") or ""),
            quant,
        )
        tps, tps_src = estimate_tps(weights_mb, hw["gpu_name"], ngl, layers, nmoe,
                                    active_mb=active_mb,
                                    ram_bw_gbs=float(hw.get("ram_bw_gbs") or 0))
        if experts and not active_mb:
            # MoE 但既没有激活专家数、名字里也没有 A3B：宁可说「待实测」也不给错数
            tps, tps_src = 0.0, "MoE 激活参数未知，先跑一次对话测速"
    return tps, tps_src


def recommend_card(payload: dict) -> dict:
    """根据硬件 + 问卷，给这张卡一套建议值（只算不写）。"""
    values = parse_conf()
    role, info, meta, cur, quant = _rec_context(payload, values)
    (purposes, purpose, profile, quality, ctx_per, sessions, offload_ok,
     want_vision, want_web, notes, ctx, ctk, ctv) = _rec_answers(
        payload.get("answers") or {}, meta)
    ram_reserve_gb = _rec_ram_reserve(payload.get("answers") or {})
    hw = hardware_snapshot(exclude_role=role)
    if hw["vram_total_mb"] <= 0:
        return _rec_no_gpu_result(role, info, cur, purposes, quality, ctx_per,
                                  sessions, offload_ok, want_vision, want_web, hw, meta,
                                  ram_reserve_gb)
    avail = hw["vram_free_mb"]
    layers = layer_count(meta)
    experts = int(meta.get("experts") or 0)
    experts_used = int(meta.get("experts_used") or 0)
    cur_engram = str(info.get("engram_mode") or "").strip().lower()
    info, auto_engram, split = _rec_engram(info, hw, experts, notes)
    parts = card_parts_mb(info)
    weights_mb = split["weights_mb"]
    engram_gpu_mb = split["gpu_mb"]
    draft_mb = mtp_mb(info)
    if draft_mb:
        notes.append(f"MTP 草稿模型约占 {draft_mb:.0f} MiB 显存（已计入推荐预算）")
    mmproj_mb, vision = _rec_vision(info, want_vision, notes)
    # 卡上已有的 MoE GPU cache（CEN-01）：是一等字段，也是显存加项；推荐保留它并计入预算
    moe_cache_mib = max(0, as_int(info.get("moe_cache_mib"), 0))
    moe_cache_share = str(info.get("moe_cache_cpu_share") or "").strip()
    if moe_cache_mib:
        notes.append(f"MoE 专家 GPU 缓存 {moe_cache_mib} MiB（--moe-cache-mib）已计入显存峰值")
    ctx, ctx_per, kv_total, ngl, nmoe, peak = _rec_offload(
        meta, weights_mb, layers, experts, avail, ctx, ctx_per, sessions,
        offload_ok, mmproj_mb, engram_gpu_mb, draft_mb, notes, ctk, ctv,
        moe_cache_mib=moe_cache_mib)
    is_moe, cpu_moe, n_cpu_moe, share = _rec_moe(
        experts, experts_used, layers, nmoe, ngl, offload_ok, notes)
    # 内存侧：可用 = 总内存 − 当前已占用 − 用户在询问页设置的预留（默认 3 GiB）；
    # 超出就是 mmap/SSD 页缓存。只做预算展示和告警，不改变 llama.cpp 的加载方式。
    moe_ram = {}
    if experts > 1 and hw.get("ram_total_gb"):
        moe_ram = moe_ram_budget(weights_mb, share, hw.get("ram_total_gb"),
                                 ram_used_gb=hw.get("ram_used_gb"),
                                 system_room_gb=ram_reserve_gb)
        if moe_ram["ram_total_mb"] and moe_ram["ram_spill_mb"] > 0:
            notes.append(
                "CPU 侧专家约 %.1f GB，超出内存余量（总内存 − 当前占用 − %g GB 用户预留）约 %.1f GB："
                "超出部分会走 mmap/SSD 页缓存，速度会明显变慢"
                % (moe_ram["experts_ram_mb"] / 1024.0, ram_reserve_gb,
                   moe_ram["ram_spill_mb"] / 1024.0))

    if want_web and not web_cfg(values)["enabled"]:
        notes.append("全局联网默认是关的；这张卡会单独打开（全局只是默认值，卡上写了就按卡走）")
    if split["note"]:
        notes.append(split["note"])
    if split["vram_warning"]:
        notes.append("Engram 表放显存放不下时 llama-server 会启动失败；装不下就改 SSD 或内存。")

    # MoE 的专家口径只写字段；extra_args 里残留的 `--n-cpu-moe` / `--cpu-moe`
    # 必须清掉，否则启动器看到「手写优先」又会盖掉字段（W7-07 的坑）
    extra = (_extra_without_nmoe(str(cur.get("extra_args") or "")) if is_moe
             else str(cur.get("extra_args") or ""))

    tps, tps_src = _rec_speed(role, info, quant, weights_mb, experts, experts_used,
                              hw, ngl, layers, nmoe, ctx)
    # 质量档：参数量 × 量化（经验值）；W3-08 用主干权重，内置 Engram 表不算参数
    pb = estimate_params_b(parts["backbone_mb"], quant)
    tier = quality_tier(pb)

    vram_fits = bool(avail <= 0 or peak <= avail)
    # 「必须全上显存」时，光 vram 装得下不算数，得真的每层都在 GPU 上（专家也不能在内存）
    fits = bool(vram_fits and (offload_ok or (ngl >= layers and not nmoe)))
    proposed = _rec_proposed(profile, ngl, ctx, sessions, ctk, ctv, cpu_moe,
                             n_cpu_moe, extra, vision, want_web, auto_engram,
                             moe_cache_mib=moe_cache_mib,
                             moe_cache_cpu_share=moe_cache_share)
    reasons = _rec_reasons(purposes, purpose, profile, ctx_per, sessions, ctx,
                           quality, ctk, ctv, hw, cpu_moe, experts, experts_used)
    budget = _rec_budget(hw, avail, weights_mb, split, share, kv_total, ctx,
                         mmproj_mb, draft_mb, peak, fits, vram_fits,
                         moe_cache_mib=moe_cache_mib)
    budget.update(moe_ram)
    return {
        "role": role,
        "label": info.get("label") or role,
        "answers": {"purposes": purposes, "quality": quality, "ctx_per": ctx_per,
                    "sessions": sessions, "offload": offload_ok,
                    "vision": vision, "web": want_web,
                    "ram_reserve_gb": ram_reserve_gb},
        "hardware": hw,
        "gguf": meta,
        "current": _rec_current(info, cur, cur_engram),
        "proposed": proposed,
        "budget": budget,
        "estimate": {"tps": tps, "tps_src": tps_src,
                     "params_b": round(pb, 1), "quality_tier": tier},
        # 卡的四分量（MiB）；UI 用它显示「主干 + Engram + MTP + 投影 = 合计」
        "parts": {k: round(v) for k, v in parts.items()},
        "reasons": reasons,
        "notes": notes,
    }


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
    max_tokens = _int("max_tokens", 16, 32768)
    ctk = str(p.get("cache_type_k") or "q8_0").lower()
    ctv = str(p.get("cache_type_v") or "q8_0").lower()
    if ctk not in CACHE_TYPES or ctv not in CACHE_TYPES:
        raise ValueError("KV cache 类型不支持")
    fa = "on" if str(p.get("flash_attn") or "on").lower() in ("on", "true", "1", "yes") else "off"
    vision = "true" if str(p.get("vision") or "false").lower() in ("true", "1", "yes", "on") else "false"
    web = "true" if str(p.get("web") or "false").lower() in ("true", "1", "yes", "on") else "false"
    # MoE 卸载（W7-07）：一键推荐把「专家放内存」写成一等字段，不再塞进 extra_args。
    # 只在 payload 真带了这两个键时才覆盖，避免旧调用方把卡上已有的值清掉。
    want_cpu_moe = str(p.get("cpu_moe") or "false").strip().lower() in ("true", "1", "yes", "on")
    want_n_cpu_moe = _int("n_cpu_moe", 0, 256)
    info = build_models(values).get(role) or {}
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
        "web": web,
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
        "draft_threads": str(info.get("draft_threads") or ""),
        "draft_threads_batch": str(info.get("draft_threads_batch") or ""),
        "draft_n_max": str(info.get("draft_n_max") or "2"),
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
