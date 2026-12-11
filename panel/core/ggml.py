# -*- coding: utf-8 -*-
"""GGML tensor 类型表与字节换算（纯数据，不读文件、不依赖 pathlib）。

量化格式只能由 tensor 头里的 `type` id 决定 —— 文件名、`general.file_type`、
目录名都可以撒谎（W3-01）。表里每个条目是 `(名字, 每 block 元素数, 每 block 字节数)`，
数值来自 ggml 的 block 布局（`block_q*` / `block_iq*` 的大小）。

不认识新类型时返回 `None`，调用方应退回文件大小并标注「未知」，
**不要按名字猜**（例如把 IQ4_NL 当成 Q4_0 会差 4 倍）。
"""
from __future__ import annotations

# id -> (名字, block 元素数, block 字节数)
GGML_TYPE_INFO = {
    0: ("F32", 1, 4),
    1: ("F16", 1, 2),
    2: ("Q4_0", 32, 18),
    3: ("Q4_1", 32, 20),
    6: ("Q5_0", 32, 22),
    7: ("Q5_1", 32, 24),
    8: ("Q8_0", 32, 34),
    9: ("Q8_1", 32, 36),
    10: ("Q2_K", 256, 84),
    11: ("Q3_K", 256, 110),
    12: ("Q4_K", 256, 144),
    13: ("Q5_K", 256, 176),
    14: ("Q6_K", 256, 210),
    15: ("Q8_K", 256, 292),
    16: ("IQ2_XXS", 256, 66),
    17: ("IQ2_XS", 256, 74),
    18: ("IQ3_XXS", 256, 98),
    19: ("IQ1_S", 256, 50),
    20: ("IQ4_NL", 32, 18),
    21: ("IQ3_S", 256, 110),
    22: ("IQ2_S", 256, 82),
    23: ("IQ4_XS", 256, 136),
    24: ("I8", 1, 1),
    25: ("I16", 1, 2),
    26: ("I32", 1, 4),
    27: ("I64", 1, 8),
    28: ("F64", 1, 8),
    29: ("IQ1_M", 256, 56),
    30: ("BF16", 1, 2),
    31: ("Q4_0_4_4", 32, 18),
    32: ("Q4_0_4_8", 32, 18),
    33: ("Q4_0_8_8", 32, 18),
    34: ("TQ1_0", 256, 54),
    35: ("TQ2_0", 256, 66),
    36: ("IQ4_NL_4_4", 32, 18),
    37: ("IQ4_NL_4_8", 32, 18),
    38: ("IQ4_NL_8_8", 32, 18),
}


def type_name(type_id) -> str:
    """类型 id → 名字；不认识返回空串（不要伪造一个像 Q4_0 的名字）。"""
    info = GGML_TYPE_INFO.get(int(type_id))
    return info[0] if info else ""


def tensor_bytes(dims, type_id):
    """tensor 数据字节数 = 元素数 / block × 每 block 字节。

    返回 `None` 表示「算不出来」：类型不认识，或 dims 不是 block 的整数倍（坏文件）。
    调用方拿到 `None` 时不要用 0 冒充，应退回文件大小（W3-02/W3-05 的预算逻辑）。
    """
    info = GGML_TYPE_INFO.get(int(type_id))
    if not info or not dims:
        return None
    _name, block, block_bytes = info
    total = 1
    for d in dims:
        total *= int(d)
    if total <= 0 or total % block:
        return None
    return total // block * block_bytes
