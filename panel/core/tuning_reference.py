# -*- coding: utf-8 -*-
"""调参参考的提示条目构建（纯函数：输入已算好的事实，输出排序截断后的条目）。

从 `core.tuning.tuning_reference` 拆出：不读配置、不探测硬件、不写任何状态；
入口 `core.tuning.tuning_reference` 负责取数（含可被测试打桩的 `parse_conf` /
`hardware_snapshot` / `load_bench` 等），再把结果交给这里组装提示项。
"""
from __future__ import annotations


def build_reference_items(*, info: dict, layers: int, ngl: int, ctx: int, ctx_train: int,
                          used: int, total: int, used_pct: float, kv_mb: float,
                          ctk: str, ctv: str, cur: dict, experts: int,
                          has_cpu_moe: bool, parallel: int, bench: dict,
                          split: dict) -> list[dict]:
    """生成「调参参考」的提示项；只保留最有信息量的前 8 条，warn 优先。"""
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
        if bench.get("tps"):
            depth = bench.get("tested_depth")
            item("bench", "info", {"tps": round(float(bench["tps"]), 1),
                                    "depth": int(depth) if depth else "—"})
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
    return items
