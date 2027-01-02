# -*- coding: utf-8 -*-
"""调参纯计算：显存/内存预算、Engram 表位置、KV/offload、MoE 分摊与卡的四分量（无配置/进程副作用）。"""
from __future__ import annotations

from core.engram import budget as engram_budget
from core.recommend import (compute_buffer_mb, gpu_share, kv_cache_mb,
                            need_mb as gpu_need_mb, pick_offload)


MIB = 1024.0 * 1024.0


def card_parts_mb(info: dict) -> dict:
    """W3-08：卡的四分量（主干 / Engram / 草稿头 / 投影）与合计，单位 MiB。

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


def _rec_engram(info: dict, hw: dict, experts: int, notes: list) -> tuple[dict, str, dict]:
    """自动决定 Engram 表位置（内存 / SSD），并把结论追加到 ``notes``。"""
    # Engram 表位置（2026-12-13 既定规则）：内存能同时装下「专家 + 整张表」就全放内存，
    # 装不下就整张表走 SSD 分页（不把表塞进显存——那是 W3-05 的 vram_warning 场景）。
    engram_mb = float(info.get("engram_size") or 0) / (1024.0 * 1024.0)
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
    if auto_engram == "ram":
        with_whom = "，和专家一起" if experts > 1 else ""
        notes.append(f"Engram 表（{engram_mb / 1024:.1f} GB）内存装得下{with_whom}："
                     "整张表放内存，不走 SSD 分页")
    elif auto_engram == "ssd":
        notes.append(f"Engram 表（{engram_mb / 1024:.1f} GB）放不进内存"
                     f"（专家已占约 {experts_ram_mb / 1024:.1f} GB）→ 整张表走 SSD 分页")
    return info, auto_engram, split


def _rec_offload(meta: dict, weights_mb: float, layers: int, experts: int, avail: int,
                 ctx: int, ctx_per: int, sessions: int, offload_ok: bool,
                 mmproj_mb: float, engram_gpu_mb: float, draft_mb: float, notes: list,
                 ctk: str, ctv: str, moe_cache_mib: float = 0.0,
                 lora_mb: float = 0.0) -> tuple[int, int, float, int, int, float]:
    """挑 ngl/nmoe；放不下就砍每会话 ctx，返回最终 ctx/KV 与峰值显存占用。

    卡上已有的 ``--moe-cache-mib`` 计入同一块显存预算（CEN-01）；推荐不私自关掉
    它，否则峰值会少算、搜索闸门也会放行超显存的候选。
    """
    kv_total = kv_cache_mb(meta, ctx, ctk, ctv)

    def need_mb(ngl: int, nmoe: int) -> float:
        """GPU 侧占用：权重（按上卡比例）+ 对应层 KV + 计算缓冲 + 投影 + 常驻表 + 草稿头 + MoE 缓存。"""
        return gpu_need_mb(weights_mb, kv_total, ngl, layers, nmoe=nmoe,
                           experts=experts, buffer_mb=compute_buffer_mb(ctx, meta),
                           mmproj_mb=mmproj_mb, extra_gpu_mb=engram_gpu_mb,
                           draft_mb=draft_mb, moe_cache_mib=moe_cache_mib,
                           lora_mb=lora_mb)

    config: dict = {}
    while True:
        config = pick_offload(weights_mb, kv_total, layers, experts, avail,
                              compute_buffer_mb(ctx, meta), mmproj_mb, offload_ok,
                              extra_gpu_mb=engram_gpu_mb, draft_mb=draft_mb,
                              moe_cache_mib=moe_cache_mib, lora_mb=lora_mb)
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
    return ctx, ctx_per, kv_total, ngl, nmoe, need_mb(ngl, nmoe)


def _rec_moe(experts: int, experts_used: int, layers: int, nmoe: int, ngl: int,
             offload_ok: bool, notes: list) -> tuple[bool, bool, int, float]:
    """把 nmoe 落成 cpu_moe / n_cpu_moe 字段、算 GPU 份额，口径写进 ``notes``。"""
    # MoE 的卸载口径落到一等字段（cpu_moe / n_cpu_moe，W7-07）：
    # 以前写成 extra_args 里的 `--n-cpu-moe N`，界面「专家放内存」永远是 false/0，
    # 而启动器又按「手写优先」忽略字段——看到的和实际跑的不是一回事。
    is_moe = bool(experts > 1)
    cpu_moe = bool(is_moe and nmoe >= layers)
    n_cpu_moe = int(nmoe) if (is_moe and not cpu_moe and nmoe > 0) else 0
    # GPU 份额：砍 ngl 时按层数比例；MoE 下把专家放 CPU 后只剩注意力/输出层
    share = gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
    if cpu_moe:
        notes.append(f"检测到 MoE（{experts} 专家 / {experts_used} 激活）："
                     f"专家全部放内存，{ngl}/{layers} 层注意力仍在 GPU")
    elif nmoe and experts:
        notes.append(f"检测到 MoE（{experts} 专家 / {experts_used} 激活）：显存优先放专家，"
                     f"剩余 --n-cpu-moe {nmoe}/{layers} 层专家放内存，注意力层仍全在 GPU")
    elif is_moe and ngl < layers:
        notes.append(f"检测到 MoE（{experts} 专家 / {experts_used} 激活）：整模型装不下显存，"
                     f"只有 {ngl}/{layers} 层上 GPU，其余层（含专家）走 CPU")
    if ngl < layers and not nmoe:
        notes.append(f"显存只够 {ngl}/{layers} 层上 GPU，其余走 CPU")
    if not offload_ok and nmoe:
        notes.append("按「必须全上显存」放不下：需要把 %d/%d 层 MoE 专家放到内存，"
                     "这违反了你不允许溢出到内存的选择；请允许溢出或换更小的量化"
                     % (nmoe, layers))
    elif not offload_ok and ngl < layers:
        notes.append("按「必须全上显存」放不下：最多只能 %d/%d 层。建议允许溢出到内存，或换更小的量化"
                     % (ngl, layers))
    return is_moe, cpu_moe, n_cpu_moe, share
