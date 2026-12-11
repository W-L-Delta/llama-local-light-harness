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
