# -*- coding: utf-8 -*-
"""Engram 表检测（W3-01）：主模型的 split 组里有没有 `per_layer_token_embd.weight`？

Engram 表不是一个独立「模型」：Qwen4 把它放在 split 2/2，而且 part2 只有 `split.*`
三个 KV、没有 `general.architecture`，所以**只能读 tensor 段**（`core.gguf.gguf_tensors`），
看 metadata 永远发现不了（P §9.1）。

本模块只做「检测」：mode/预算/外置校验分别是 W3-05/W3-04，不要提前塞进来。
"""
from __future__ import annotations

from pathlib import Path

from core.gguf import gguf_tensors
from modelnames import split_files, split_of

# Engram 表的标准 tensor 名（llama.cpp 的 `-ot per_layer_token_embd=...` 认的就是它）
ENGRAM_TENSOR = "per_layer_token_embd.weight"

_EMPTY = {
    "ok": False, "present": False, "embedded": False, "path": "", "file_size": 0,
    "tensor": ENGRAM_TENSOR, "size": 0, "quant": "", "dims": [],
    "split_no": 0, "split_total": 0, "error": "",
}


def _file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def engram_info(path_str: str) -> dict:
    """在主模型的 split 组里找 Engram 表。

    返回 `{ok,present,embedded,path,file_size,size,quant,dims,split_no,split_total,tensor,error}`：

    - `size` 是 **tensor 数据字节数**（Qwen4 part2 = 11,520,258,048），不是文件大小；
    - `embedded=True` 表示表就在**模型自己的文件**里（分片的 2/2，或单文件模型本身），
      不需要 `--ple`；外置 `--ple` 表由 W3-04 按卡里的 `engram_path` 单独判定，这里不猜；
    - `ok` 只表示「GGUF 头读成功」，与 `present` 分开：没有表的模型也该是 `ok=True`。
    """
    out = dict(_EMPTY)
    if not path_str:
        return out
    try:
        model = Path(path_str)
        files = split_files(model)
    except OSError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out

    error = ""
    # 从最后一片往前扫：内置表通常就在主模型的末片（Qwen4 是 2/2），
    # 命中即停，省掉对几十 GB 主文件头的解析；找不到才扫前面几片，语义不变。
    for f in reversed(files):
        parsed = gguf_tensors(str(f), names=[ENGRAM_TENSOR])
        if not parsed["ok"]:
            error = error or parsed["error"]
            continue
        out["ok"] = True
        for tensor in parsed["tensors"]:
            if tensor["name"] != ENGRAM_TENSOR:
                continue
            split = split_of(f.name)
            out.update({
                "present": True,
                # 表在分片里，或者就是模型文件本身（单文件模型内嵌）
                "embedded": bool(split) or Path(f) == model,
                "path": str(f),
                "file_size": _file_size(f),
                "size": int(tensor["size"] or 0),
                "quant": tensor["type_name"],
                "dims": list(tensor["dims"]),
                "split_no": int(split[0]) if split else 0,
                "split_total": int(split[1]) if split else 0,
            })
            return out
    out["error"] = error
    return out


# SSD 模式给表留的行缓存（MiB）；OS page cache 不计在内（W3-05）
ENGRAM_ROW_CACHE_MB = 256
_BYTES_PER_MB = 1024 * 1024


def budget(info: dict) -> dict:
    """按 `engram_mode` 把模型大小拆成预算分量（W3-05，单位 MiB）。

    返回 `{weights_mb, engram_mb, gpu_mb, ram_mb, mode, note, vram_warning}`：

    - 没有表 / 没选位置（`mode` 为空）→ `weights_mb` = 整组总大小，旧口径不变；
    - `ssd`：主干权重之外只留 `ENGRAM_ROW_CACHE_MB` 行缓存到内存，显存不加；
    - `ram`：`engram_mb` 全额加到内存；
    - `vram`：`engram_mb` 全额加到显存，并置 `vram_warning`（放不下会启动失败）。

    外置表（`engram_external`）只在 `mode` 非空时按这三条走：此时 `weights_size`
    本来就是主干大小。**外置表 + mode 为空 = 不启用**（B-07）：启动器不发 `--ple`，
    预算也不计外置表（`engram_mb=0`、`weights_mb` = 模型自身大小）；内置表不受影响，
    mode 为空时仍按「表算普通权重」的旧口径（`size` 本来就含表）。
    """
    info = info or {}
    total_mb = float(info.get("size") or 0) / _BYTES_PER_MB
    out = {"weights_mb": total_mb, "engram_mb": 0.0, "gpu_mb": 0.0, "ram_mb": 0.0,
           "mode": "", "note": "", "vram_warning": False}
    if not info.get("engram_present"):
        return out
    engram_mb = float(info.get("engram_size") or 0) / _BYTES_PER_MB
    mode = str(info.get("engram_mode") or "").strip().lower()
    if mode not in ("ssd", "ram", "vram"):
        mode = ""
    if info.get("engram_external") and not mode:
        # 外置表未启用：不加载也不计预算；weights_size 就是模型自身（不含外置表）
        out["weights_mb"] = float(info.get("weights_size") or info.get("size") or 0) / _BYTES_PER_MB
        return out
    out["engram_mb"] = engram_mb
    if not engram_mb or not mode:
        return out
    out["weights_mb"] = float(info.get("weights_size") or 0) / _BYTES_PER_MB
    out["mode"] = mode
    if mode == "ssd":
        out["ram_mb"] = min(float(ENGRAM_ROW_CACHE_MB), engram_mb)
        out["note"] = ("Engram 表走 SSD 分页：显存/内存都不计整张表，"
                       "只留 %.0f MiB 行缓存（OS page cache 另算）" % out["ram_mb"])
    elif mode == "ram":
        out["ram_mb"] = engram_mb
        out["note"] = "Engram 表常驻内存：内存预算加 %.1f GiB" % (engram_mb / 1024.0)
    else:
        out["gpu_mb"] = engram_mb
        out["vram_warning"] = True
        out["note"] = ("Engram 表常驻显存：显存预算加 %.1f GiB，可能放不下"
                       % (engram_mb / 1024.0))
    return out


def external_table_info(path_str: str) -> dict:
    """单个「外置表」文件的检测（`--ple` 用，W3-04）。

    只认这一个文件，不扫 split 组；返回 `{ok,present,size,quant,dims,error}`。
    `ok` = 头读成功；`present` = 找到了 `per_layer_token_embd.weight`。
    """
    out = {"ok": False, "present": False, "size": 0, "quant": "", "dims": [], "error": ""}
    if not path_str:
        return out
    parsed = gguf_tensors(str(path_str), names=[ENGRAM_TENSOR])
    out["ok"] = bool(parsed["ok"])
    out["error"] = parsed.get("error") or ""
    for tensor in parsed.get("tensors") or []:
        if tensor["name"] != ENGRAM_TENSOR:
            continue
        out.update({"present": True, "size": int(tensor["size"] or 0),
                    "quant": tensor["type_name"], "dims": list(tensor["dims"])})
        break
    return out


def validate_external(model_path: str, table_path: str) -> str:
    """校验外置 Engram 表；返回错误文案，空串 = 通过（W3-04）。

    规则（与 `P §9.4` 一致）：
    - 文件必须存在、是 `.gguf`、能解析出 `per_layer_token_embd.weight`；
    - 路径不能含引号/逗号/空格（`--ple` 会被命令行拆开）；
    - 不能是主模型文件本身，也不能是主模型的分片；
    - 主模型分片里已有内置表时，**不允许**再配外置表（A+B 二选一）。
    """
    if not table_path:
        return ""
    raw = str(table_path).strip()
    if not raw:
        return ""
    if '"' in raw or "," in raw:
        return "外置 Engram 表路径不能包含引号或逗号：" + raw
    if " " in raw:
        return "外置 Engram 表路径不能包含空格（--ple 会解析失败）：" + raw
    path = Path(raw)
    try:
        if not path.is_file():
            return "外置 Engram 表不存在：" + raw
    except OSError as exc:
        return f"外置 Engram 表不可访问（{type(exc).__name__}）：{raw}"
    if path.suffix.lower() != ".gguf":
        return "外置 Engram 表必须是 .gguf 文件：" + raw
    if model_path:
        try:
            model = Path(str(model_path))
            if path.resolve() == model.resolve():
                return "外置 Engram 表不能是主模型文件本身：" + raw
            if any(path.resolve() == f.resolve() for f in split_files(model)):
                return "外置 Engram 表不能是主模型的分片：" + raw
        except OSError:
            pass
        if engram_info(str(model_path)).get("present"):
            return "主模型分片里已有内置 Engram 表，外置表与内置表只能二选一：" + raw
    info = external_table_info(raw)
    if not info["ok"]:
        return "外置 Engram 表读不出来（不是有效 GGUF）：" + raw
    if not info["present"]:
        return "文件里没有 Engram 表（per_layer_token_embd.weight）：" + raw
    return ""
