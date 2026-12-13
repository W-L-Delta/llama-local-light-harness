"""调参参考与一键推荐（从 app.py 抽出）。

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

def _proc_pid(key) -> int:
    """进程表 key → 正整数 PID；不是数字（旧式 name→MiB）返回 0。"""
    try:
        pid = int(key)
    except (TypeError, ValueError):
        return 0
    return pid if pid > 0 else 0


def foreign_vram_mb(procs: dict, exclude_pids=(), names: dict | None = None) -> tuple[int, list]:
    """非本机 llama-server 进程占的显存（游戏、浏览器、桌面色偏等）。

    ``procs`` 是 ``gpu_process_mem()`` 返回的 **pid→MiB**；``exclude_pids`` 是本机
    当前 llama-server 的 PID 集合（单实例 + 常驻池所有 running 实例）。以前按名字
    筛 ``llama-server``，可 nvidia-smi 给的是 PID 表、名字根本不在 key 里，于是服务
    自己的显存被当成「其它程序」重复扣掉两次。

    ``names`` 是 pid→进程名，仅用于界面展示；拿不到名字时 ``name`` 留空（前端显示
    「PID n」），绝不把纯数字 PID 当程序名。

    这些占用不会随「应用并重启」释放，必须从预算里扣掉；而 llama-server
    自己占的那部分会在重启时先释放，所以不扣——两种模式都适用。
    """
    exclude = set()
    for raw in exclude_pids or ():
        pid = _proc_pid(raw)
        if pid:
            exclude.add(pid)
    names = names or {}
    total, rows = 0, []
    for key, mb in (procs or {}).items():
        pid = _proc_pid(key)
        if pid and pid in exclude:
            continue
        try:
            mb = int(mb or 0)
        except (TypeError, ValueError):
            continue
        if mb <= 0:
            continue
        name = ""
        if pid:
            name = str(names.get(pid) or names.get(str(pid)) or "")
        elif isinstance(key, str):
            # 兼容旧式 name→MiB 调用：key 本身就是程序名（不作为 PID 排除的依据）
            name = key.strip()
            low = name.lower()
            if "llama-server" in low or "llama_server" in low:
                continue
        total += mb
        rows.append({"pid": pid, "name": name, "mb": mb})
    rows.sort(key=lambda x: -x["mb"])
    return total, rows


# PID 校验的实现只剩一份（core.proc_panel.pid_is_llama_server），这里保留旧名字：
# 池/推荐/控制台三处必须同一口径，「各自实现一份」正是审计 P1-1 的成因。
_pid_is_llama_server = pid_is_llama_server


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
    layers = int(meta.get("layers") or 0)
    experts = int(meta.get("experts") or 0)
    experts_used = int(meta.get("experts_used") or 0)
    ctx_train = int(meta.get("ctx_train") or 0)
    ngl = as_int(info.get("ngl"), 0)
    ctx = as_int(info.get("ctx"), 0)
    parallel = as_int(cur.get("parallel"), 1)
    ctk = str(info.get("ctk") or "q8_0")
    ctv = str(info.get("ctv") or "q8_0")
    size_mb = (info.get("size") or 0) / (1024 * 1024)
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
    peak_mb = weights_budget_mb * share + kv_mb * share + buffer_mb + mmproj_mb + split["gpu_mb"]
    total = int(hw.get("vram_total_mb") or 0)
    used = int(hw.get("vram_used_mb") or 0)
    used_pct = (used / total * 100.0) if total > 0 else 0.0
    extra = str(cur.get("extra_args") or "")
    has_cpu_moe = bool(re.search(r"(?:^|\s)--(?:n-cpu-moe|cpu-moe)(?:\s|=|$)", extra))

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
            "peak_mb": round(peak_mb),
            "vram_pct": round(used_pct),
        },
        "items": items,
    }


def recommend_card(payload: dict) -> dict:
    """根据硬件 + 问卷，给这张卡一套建议值（只算不写）。"""
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower() or cfg_get(values, "models", "active", "base")
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    info = build_models(values).get(role) or {}
    meta = gguf_meta(info.get("path") or "")
    cur = card_settings(values, role)
    ans = payload.get("answers") or {}
    # 这张卡的量化格式（build_models 从文件名解析，和扫描页同一口径）：
    # 反推参数量、质量档、激活权重都按真实量化算；以前字段缺失只能按 Q4 的
    # 0.58 bpp 硬估，Q5/Q8/F16 的卡参数量与质量/速度都会失真（审计 P2-22）。
    quant = str(info.get("quant") or "")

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

    if quality >= 66:
        ctk, ctv = "q8_0", "q8_0"
    elif quality >= 33:
        ctk, ctv = "q8_0", "q4_0"
    else:
        ctk, ctv = "q4_0", "q4_0"

    hw = hardware_snapshot(exclude_role=role)
    if hw["vram_total_mb"] <= 0:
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
            "web": "true" if cur["web"] else "false",
        }
        return {
            "role": role,
            "label": info.get("label") or role,
            "answers": {"purposes": purposes, "quality": quality, "ctx_per": ctx_per,
                        "sessions": sessions, "offload": offload_ok,
                        "vision": want_vision, "web": want_web},
            "hardware": hw,
            "gguf": meta,
            "current": dict(keep),
            "proposed": keep,
            "budget": {"vram_total_mb": 0, "vram_others_mb": 0, "reserve_mb": 400,
                       "available_mb": 0, "weights_mb": 0, "weights_gpu_mb": 0,
                       "kv_mb": 0, "kv_gpu_mb": 0, "buffer_mb": 0, "mmproj_mb": 0,
                       "engram_mb": 0, "engram_mode": "", "engram_gpu_mb": 0,
                       "engram_ram_mb": 0, "engram_note": "", "vram_warning": False,
                       "peak_mb": 0, "gpu_share": 1, "fits": False, "vram_fits": False},
            "estimate": {"tps": 0, "tps_src": "探测不到显存", "params_b": 0, "quality_tier": "未知"},
            "reasons": [],
            "notes": ["探测不到 NVIDIA 显存（nvidia-smi 不可用 / 没有可用的独显驱动），算不出预算。"
                      "已保留当前参数、不做改动；装好驱动后重试，或手动调 CPU 参数。"],
            "gpu_missing": True,
        }
    avail = hw["vram_free_mb"]
    layers = int(meta.get("layers") or 0) or 99
    experts = int(meta.get("experts") or 0)
    experts_used = int(meta.get("experts_used") or 0)
    # Engram 表位置（2026-12-13 用户规则）：内存能同时装下「专家 + 整张表」就全放内存，
    # 装不下就整张表走 SSD 分页（不把表塞进显存——那是 W3-05 的 vram_warning 场景）。
    engram_mb = float(info.get("engram_size") or 0) / (1024.0 * 1024.0)
    cur_engram = str(info.get("engram_mode") or "").strip().lower()
    auto_engram = ""
    experts_ram_mb = 0.0
    if info.get("engram_present") and engram_mb > 0:
        backbone_mb = float(info.get("weights_size") or 0) / (1024.0 * 1024.0)
        experts_ram_mb = 0.9 * backbone_mb if experts > 1 else 0.0
        ram_total_mb = float(hw.get("ram_total_gb") or 0) * 1024.0
        ram_used_mb = float(hw.get("ram_used_gb") or 0) * 1024.0
        # 留出系统/面板余量：至少 1 GiB，机器越大按 10% 留
        ram_reserve_mb = max(1024.0, 0.1 * ram_total_mb)
        ram_free_mb = max(0.0, ram_total_mb - ram_used_mb - ram_reserve_mb)
        auto_engram = "ram" if experts_ram_mb + engram_mb <= ram_free_mb else "ssd"
        info = dict(info, engram_mode=auto_engram)
    # Engram（W3-05）：主干权重与表分开；表放显存的部分不随 ngl 缩放
    split = engram_budget(info)
    weights_mb = split["weights_mb"]
    engram_gpu_mb = split["gpu_mb"]
    if auto_engram == "ram":
        with_whom = "，和专家一起" if experts > 1 else ""
        notes.append(f"Engram 表（{engram_mb / 1024:.1f} GB）内存装得下{with_whom}："
                     "整张表放内存，不走 SSD 分页")
    elif auto_engram == "ssd":
        notes.append(f"Engram 表（{engram_mb / 1024:.1f} GB）放不进内存"
                     f"（专家已占约 {experts_ram_mb / 1024:.1f} GB）→ 整张表走 SSD 分页")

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

    kv_total = kv_cache_mb(meta, ctx, ctk, ctv)

    def need_mb(ngl: int, nmoe: int) -> float:
        """GPU 侧占用：权重（按上卡比例）+ 对应层 KV + 计算缓冲 + 投影 + 常驻表。"""
        return gpu_need_mb(weights_mb, kv_total, ngl, layers, nmoe=nmoe,
                           experts=experts, buffer_mb=compute_buffer_mb(ctx),
                           mmproj_mb=mmproj_mb, extra_gpu_mb=engram_gpu_mb)

    config: dict = {}
    while True:
        config = pick_offload(weights_mb, kv_total, layers, experts, avail,
                              compute_buffer_mb(ctx), mmproj_mb, offload_ok,
                              extra_gpu_mb=engram_gpu_mb)
        if config:
            break
        if ctx_per > 2048:
            ctx_per //= 2
            ctx = ctx_per * sessions
            kv_total = kv_cache_mb(meta, ctx, ctk, ctv)
            notes.append(f"显存放不下，每会话上下文缩到 {ctx_per}")
            continue
        config = {"ngl": 0, "nmoe": 0}
        break

    ngl, nmoe = config["ngl"], config["nmoe"]
    # MoE 的卸载口径落到一等字段（cpu_moe / n_cpu_moe，W7-07）：
    # 以前写成 extra_args 里的 `--n-cpu-moe N`，界面「专家放内存」永远是 false/0，
    # 而启动器又按「手写优先」忽略字段——用户看到的和实际跑的不是一回事。
    is_moe = bool(experts > 1)
    cpu_moe = bool(is_moe and nmoe >= layers)
    n_cpu_moe = int(nmoe) if (is_moe and not cpu_moe and nmoe > 0) else 0
    # GPU 份额：砍 ngl 时按层数比例；MoE 下把专家放 CPU 后只剩注意力/输出层
    share = gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
    if cpu_moe:
        notes.append(f"检测到 MoE（{experts} 专家 / {experts_used} 激活）："
                     f"专家默认放内存，{ngl}/{layers} 层注意力仍在 GPU")
    elif nmoe and experts:
        notes.append(f"专家层部分放 CPU（--n-cpu-moe {nmoe}/{layers}）：显存换速度，注意力层仍全在 GPU")
    if ngl < layers and not nmoe:
        notes.append(f"显存只够 {ngl}/{layers} 层上 GPU，其余走 CPU")
    if not offload_ok and ngl < layers:
        notes.append("按「必须全上显存」放不下：最多只能 %d/%d 层。建议允许溢出到内存，或换更小的量化"
                     % (ngl, layers))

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

    # 质量档：参数量 × 量化（经验值）；量化取这张卡文件名里的真实格式
    pb = estimate_params_b(weights_mb, quant)
    tier = quality_tier(pb)

    peak = need_mb(ngl, nmoe)
    vram_fits = bool(avail <= 0 or peak <= avail)
    # 「必须全上显存」时，光 vram 装得下不算数，得真的每层都在 GPU 上
    fits = bool(vram_fits and (offload_ok or ngl >= layers))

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
        "extra_args": extra,
        "vision": "true" if vision else "false",
        "web": "true" if want_web else "false",
    }
    proposed.update(profile["sampling"])
    if auto_engram:
        proposed["engram_mode"] = auto_engram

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

    return {
        "role": role,
        "label": info.get("label") or role,
        "answers": {"purposes": purposes, "quality": quality, "ctx_per": ctx_per,
                    "sessions": sessions, "offload": offload_ok,
                    "vision": vision, "web": want_web},
        "hardware": hw,
        "gguf": meta,
        "current": {
            "n_gpu_layers": str(info.get("ngl")),
            "ctx_size": str(info.get("ctx")),
            "parallel": str(cur["parallel"]),
            "cache_type_k": info.get("ctk"),
            "cache_type_v": info.get("ctv"),
            "flash_attn": "on" if cur["flash_attn"] else "off",
            "max_tokens": str(info.get("max_tokens")),
            "cpu_moe": "true" if info.get("cpu_moe") else "false",
            "n_cpu_moe": str(as_int(info.get("n_cpu_moe"), 0)),
            "engram_mode": cur_engram,
            "extra_args": cur.get("extra_args") or "",
            "vision": "true" if cur["vision"] else "false",
            "web": "true" if cur["web"] else "false",
            **{k: (info.get("sampling") or {}).get(k, "") for k in SAMPLING_KEYS},
        },
        "proposed": proposed,
        "budget": {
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
            "kv_gpu_mb": round(kv_total * share),
            "buffer_mb": round(compute_buffer_mb(ctx)),
            "mmproj_mb": round(mmproj_mb),
            "peak_mb": round(peak),
            "gpu_share": round(share, 3),
            "fits": fits,
            "vram_fits": vram_fits,
        },
        "estimate": {"tps": tps, "tps_src": tps_src,
                     "params_b": round(pb, 1), "quality_tier": tier},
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

    # 额外启动参数优先：与 /api/apply 同一口径，有冲突先让用户确认（确认后带 force 重发）
    sampling_eff = dict(info.get("sampling") or {})
    sampling_eff.update({k: updates[section][k] for k in SAMPLING_KEYS if k in updates[section]})
    effective = {
        "model": str(info.get("path") or ""),
        "ctx": ctx, "ngl": ngl,
        "threads": info.get("threads") or 8,
        "parallel": parallel,
        "threads_batch": str(info.get("threads_batch") or ""),
        "batch_size": str(info.get("batch_size") or ""),
        "ubatch_size": str(info.get("ubatch_size") or ""),
        "cont_batching": bool(info.get("cont_batching", True)),
        "ctk": ctk, "ctv": ctv, "fa": fa == "on",
        "sampling": sampling_eff,
        "mtp": bool(info.get("mtp")),
        "mtp_model": str(info.get("mtp_model") or ""),
        "thinking_budget": as_int(info.get("think_max_tok"), 0),
        "no_kv_offload": bool(info.get("no_kv_offload")),
        "no_op_offload": bool(info.get("no_op_offload")),
        "mlock": bool(info.get("mlock")),
        "no_mmap": bool(info.get("no_mmap")),
        "cpu_moe": eff_cpu_moe,
        "n_cpu_moe": eff_n_cpu_moe,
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
