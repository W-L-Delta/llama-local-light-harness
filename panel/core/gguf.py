"""GGUF 头解析（纯函数，便于单元测试）。

只读 KV 段与 tensor 信息段（name/dims/type/offset）；词表这类大数组只跳过不解析，
tensor 数据一个字节都不读。Engram 检测（`per_layer_token_embd`）必须读 tensor 段：
part2 这类文件没有 `general.architecture`，只看 metadata 是发现不了的。
"""
from __future__ import annotations

import struct
from pathlib import Path

from modelnames import split_files, split_of

GGUF_TYPES = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i",
              6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}

# GGML tensor 类型表：id -> (名字, 每个 block 的元素数, 每个 block 的字节数)。
# 只凭 tensor 头里的 dims + type 算字节数，**不靠文件名猜量化**（W3-01）。
# 覆盖 F16/F32/BF16、Q4_0/Q5_0/Q8_0、K-quant、IQ 系列以及交错布局；
# 不认识的 id 返回 None（调用方退回文件大小，不要瞎猜）。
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

# Engram 表的标准 tensor 名（P §9.1：Qwen4 把它放在 split 2/2，类型 IQ4_NL）
ENGRAM_TENSOR = "per_layer_token_embd.weight"

_CACHE: dict = {}
_CACHE_MAX = 64      # 键含 mtime，只增不减会让长跑进程无界增长（审计 P3-7）


def _cache_put(key, value) -> None:
    """写入并维持上限（近似 LRU：命中时会先 pop 再放回队尾）。"""
    _CACHE[key] = value
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)), None)


def _read_str(fh) -> str:
    """读 GGUF string（uint64 长度 + UTF-8 字节）。"""
    n, = struct.unpack("<Q", fh.read(8))
    if int(n) > 64 * 1024 * 1024:
        raise ValueError("string too large")
    return fh.read(int(n)).decode("utf-8", "replace")


def _skip_val(fh, vtype) -> None:
    """跳过一个 GGUF 值（词表数组这类大块只 seek/批量读，不建 list）。"""
    if vtype == 8:
        n, = struct.unpack("<Q", fh.read(8))
        fh.seek(int(n), 1)
        return
    if vtype == 9:
        atype, = struct.unpack("<I", fh.read(4))
        n, = struct.unpack("<Q", fh.read(8))
        count = int(n)
        if count > 2_000_000:
            raise ValueError("array too big")
        fmt = GGUF_TYPES.get(atype)
        if fmt:
            # 定长元素：直接 seek，省掉逐条循环
            fh.seek(struct.calcsize("<" + fmt) * count, 1)
        elif atype == 8:
            # 字符串数组（词表 15 万条）：[len][bytes] 交错，必须顺序解析；
            # 用 64KB 缓冲批量读，避免十几万次 read() 调用拖慢 /api/state
            buf, pos, left = b"", 0, count
            while left:
                if len(buf) - pos < 8:
                    buf = buf[pos:] + fh.read(262144)
                    pos = 0
                    if len(buf) < 8:
                        raise ValueError("truncated array")
                need = 8 + struct.unpack_from("<Q", buf, pos)[0]
                if len(buf) - pos < need:
                    buf = buf[pos:] + fh.read(max(262144, need - (len(buf) - pos)))
                    pos = 0
                    if len(buf) < need:
                        raise ValueError("truncated array")
                    continue
                pos += need
                left -= 1
            # 缓冲区里还没消费的是数组后面的数据，把文件指针退回去对齐
            fh.seek(-(len(buf) - pos), 1)
        else:
            for _ in range(count):
                _skip_val(fh, atype)
        return
    fmt = GGUF_TYPES.get(vtype)
    if not fmt:
        raise ValueError("bad value type")
    fh.seek(struct.calcsize("<" + fmt), 1)


def _read_val(fh, vtype):
    """读一个对标量/字符串的值（数组只取第一个元素，其余跳过）。"""
    if vtype == 8:
        return _read_str(fh)
    if vtype == 9:
        atype, = struct.unpack("<I", fh.read(4))
        n, = struct.unpack("<Q", fh.read(8))
        if int(n) > 2_000_000:
            raise ValueError("array too big")
        first = None
        for i in range(int(n)):
            if i == 0:
                first = _read_val(fh, atype)
            else:
                _skip_val(fh, atype)
        return first
    fmt = GGUF_TYPES.get(vtype)
    if not fmt:
        raise ValueError("bad value type")
    size = struct.calcsize("<" + fmt)
    return struct.unpack("<" + fmt, fh.read(size))[0]


def _file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def thinking_capability(template: str) -> dict:
    """从 chat template 探测思考模式能力（审计 §3.3 / W2-02）。

    不按模型名写死：模板里出现 `reasoning_effort` 就用多档（档位从模板里的元组/列表
    解析，解析不到用 off/low/high/xhigh 保守集合）；只有 `enable_thinking`（或
    `preserve_thinking`）的模型用布尔 off/on；两者都没有视为不支持。
    两个变量同时存在时**只走 reasoning_effort**，避免混发（W2-06）。
    """
    import re
    text = str(template or "")
    low = text.lower()
    if "reasoning_effort" in low:
        levels = []
        m = re.search(r"reasoning_effort[^\n]{0,120}?\(([^)]*)\)", text, re.I)
        if m:
            levels = [x.strip().strip("'\"").strip().lower() for x in m.group(1).split(",")]
            levels = [x for x in levels if x in ("off", "low", "medium", "high", "xhigh")]
        if not levels:
            levels = ["off", "low", "high", "xhigh"]
        # 模板同时出现布尔变量时只解析为 reasoning_effort，并显式标记（W2-06）
        both = ("enable_thinking" in low) or ("preserve_thinking" in low)
        # 实测：reasoning_effort=off 会让 llama-server 500。只有模板同时支持布尔变量时，
        # 「关闭」才能用 enable_thinking=false 表达；纯 effort 模板不能提供关闭档（W2-02 收尾）。
        off_kwarg = ""
        if both:
            off_kwarg = "enable_thinking" if "enable_thinking" in low else "preserve_thinking"
        else:
            levels = [x for x in levels if x != "off"]
        return {"thinking_kwarg": "reasoning_effort", "thinking_levels": levels,
                "thinking_auto": True, "thinking_both": both,
                "thinking_off_kwarg": off_kwarg}
    if "enable_thinking" in low or "preserve_thinking" in low:
        kw = "enable_thinking" if "enable_thinking" in low else "preserve_thinking"
        return {"thinking_kwarg": kw, "thinking_levels": ["off", "on"],
                "thinking_auto": True, "thinking_both": False,
                "thinking_off_kwarg": kw}
    return {"thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False,
             "thinking_both": False, "thinking_off_kwarg": ""}


def gguf_meta(path_str: str) -> dict:
    """只读 GGUF 头部的 KV 段：层数 / Q 头数 / KV 头数 / 隐层 / 训练上下文 / 专家数。

    词表这类字符串数组只跳过不解析（15 万条会把启动拖死），只对需要的键取标量。
    读失败返回空结构，调用方退回经验公式。
    """
    empty = {"ok": False, "arch": "", "layers": 0, "heads": 0, "heads_kv": 0,
             "embd": 0, "ctx_train": 0, "experts": 0, "experts_used": 0, "file_type": 0, "has_tools": False,
             # KV 估算用：每头 K/V 维度（有的模型 ≠ embd/heads）、每隔几层才有一个全注意力层
             "key_len": 0, "value_len": 0, "full_attn_interval": 0,
             # 投影/模型匹配用：名字 + 视觉投影输出维度
             "name": "", "basename": "", "size_label": "", "type": "",
             "proj_dim": 0, "clip_embd": 0,
             # 思考模式能力（W2）：从 chat template 探测，不按模型名写死
             "thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False}
    if not path_str:
        return empty
    try:
        path = Path(path_str)
        st = path.stat()
        cache_key = (str(path), int(st.st_mtime), int(st.st_size))
        cached = _CACHE.pop(cache_key, None)
        if cached is not None:
            _CACHE[cache_key] = cached      # 命中即移到队尾，淘汰的才真是最久没用的
            return cached
    except OSError:
        return empty

    out = dict(empty)
    wanted = ("general.architecture", "general.file_type", "general.name",
              "general.basename", "general.size_label", "general.type",
              "clip.vision.projection_dim", "clip.vision.embedding_length",
              "tokenizer.chat_template")
    wanted_suffix = (".block_count", ".head_count_kv", ".head_count",
                     ".embedding_length", ".context_length", ".expert_count", ".expert_used_count",
                     ".attention.key_length", ".attention.value_length", ".full_attention_interval")

    def is_wanted(name: str) -> bool:
        return name in wanted or name.endswith(wanted_suffix)

    try:
        with open(path_str, "rb") as fh:
            if fh.read(4) != b"GGUF":
                return empty
            fh.seek(8)                       # 跳过 magic(4) + version(4)
            _n_tensors, n_kv = struct.unpack("<QQ", fh.read(16))
            for _ in range(int(n_kv)):
                name = _read_str(fh)
                vtype, = struct.unpack("<I", fh.read(4))
                if not is_wanted(name):
                    _skip_val(fh, vtype)
                    continue
                val = _read_val(fh, vtype)
                if name == "general.architecture" and isinstance(val, str):
                    out["arch"] = val
                elif name == "general.name" and isinstance(val, str):
                    out["name"] = val
                elif name == "general.basename" and isinstance(val, str):
                    out["basename"] = val
                elif name == "general.size_label" and isinstance(val, str):
                    out["size_label"] = val
                elif name == "general.type" and isinstance(val, str):
                    out["type"] = val
                elif name == "clip.vision.projection_dim":
                    out["proj_dim"] = int(val or 0)
                elif name == "clip.vision.embedding_length":
                    out["clip_embd"] = int(val or 0)
                elif name == "general.file_type":
                    out["file_type"] = int(val or 0)
                elif name == "tokenizer.chat_template" and isinstance(val, str):
                    low = val.lower()
                    out["has_tools"] = ("tools" in low) or ("tool_call" in low) or ("tool-call" in low)
                    out.update(thinking_capability(val))
                elif name.endswith(".block_count"):
                    out["layers"] = int(val or 0)
                elif name.endswith(".head_count_kv"):
                    out["heads_kv"] = int(val or 0)
                elif name.endswith(".head_count"):
                    out["heads"] = int(val or 0)
                elif name.endswith(".embedding_length"):
                    out["embd"] = int(val or 0)
                elif name.endswith(".context_length"):
                    out["ctx_train"] = int(val or 0)
                elif name.endswith(".expert_count"):
                    out["experts"] = int(val or 0)
                elif name.endswith(".expert_used_count"):
                    # MoE 每 token 激活几个专家：速度估算要用它算「激活权重」
                    out["experts_used"] = int(val or 0)
                elif name.endswith(".attention.key_length"):
                    out["key_len"] = int(val or 0)
                elif name.endswith(".attention.value_length"):
                    out["value_len"] = int(val or 0)
                elif name.endswith(".full_attention_interval"):
                    # 混合注意力（线性/SSM 层不存 KV）：每隔 N 层才有一个全注意力层
                    out["full_attn_interval"] = int(val or 0)
        out["ok"] = out["layers"] > 0
    except Exception:  # noqa: BLE001
        out = dict(empty)
    _cache_put(cache_key, out)
    return out


def _tensor_bytes(dims, type_id):
    """tensor 数据字节数 = 元素数 / block × 每 block 字节；类型未知返回 None。"""
    info = GGML_TYPE_INFO.get(int(type_id))
    if not info:
        return None
    _name, block, block_bytes = info
    total = 1
    for d in dims:
        total *= int(d)
    if total <= 0 or total % block:
        return None
    return total // block * block_bytes


_EMPTY_TENSORS = {"ok": False, "error": "", "tensors": []}


def _parse_tensors(path_str: str) -> dict:
    """读 tensor 信息段（不读数据），带缓存（键含 mtime/size，与 gguf_meta 共用 LRU）。"""
    if not path_str:
        return dict(_EMPTY_TENSORS)
    try:
        path = Path(path_str)
        st = path.stat()
    except OSError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}", "tensors": []}
    cache_key = (str(path), int(st.st_mtime), int(st.st_size), "tensors")
    cached = _CACHE.pop(cache_key, None)
    if cached is not None:
        _CACHE[cache_key] = cached
        return cached

    out = dict(_EMPTY_TENSORS)
    try:
        with open(path_str, "rb") as fh:
            if fh.read(4) != b"GGUF":
                return dict(_EMPTY_TENSORS)
            fh.seek(8)                       # 跳过 magic(4) + version(4)
            n_tensors, n_kv = struct.unpack("<QQ", fh.read(16))
            n_tensors, n_kv = int(n_tensors), int(n_kv)
            if n_tensors > 2_000_000 or n_kv > 2_000_000:
                raise ValueError("header counts too large")
            for _ in range(n_kv):
                _read_str(fh)                # key
                vtype, = struct.unpack("<I", fh.read(4))
                _skip_val(fh, vtype)
            tensors = []
            for _ in range(n_tensors):
                name = _read_str(fh)
                n_dims, = struct.unpack("<I", fh.read(4))
                if n_dims < 1 or n_dims > 8:
                    raise ValueError("bad tensor dims")
                dims = list(struct.unpack("<" + "Q" * n_dims, fh.read(8 * n_dims)))
                ttype, offset = struct.unpack("<IQ", fh.read(12))
                info = GGML_TYPE_INFO.get(int(ttype))
                tensors.append({
                    "name": name,
                    "dims": [int(d) for d in dims],
                    "type": int(ttype),
                    "type_name": info[0] if info else "",
                    "offset": int(offset),
                    "size": _tensor_bytes(dims, int(ttype)),
                })
        out = {"ok": True, "error": "", "tensors": tensors}
    except Exception as exc:  # noqa: BLE001  坏文件返回空结构，别让调用方崩
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200], "tensors": []}
    _cache_put(cache_key, out)
    return out


def gguf_tensors(path_str: str, names=None) -> dict:
    """只读 tensor 信息段，返回 `{ok, error, tensors:[{name,dims,type,type_name,offset,size}]}`。

    - `dims` 保持 GGUF 原始顺序（Qwen4 的 Engram 表就是 `[128, 160003584]`）；
    - `size` 由 dims × GGML 类型表算出（**不是文件大小**）；类型不认识时是 `None`；
    - `names` 非空时只返回这些名字；解析仍要顺序跳过整个 KV 段，所以结果有缓存。
    """
    parsed = _parse_tensors(path_str)
    if names is None or not parsed["ok"]:
        return parsed
    wanted = {str(n) for n in names}
    return {"ok": True, "error": parsed.get("error", ""),
            "tensors": [t for t in parsed["tensors"] if t["name"] in wanted]}


_EMPTY_ENGRAM = {
    "ok": False, "present": False, "embedded": False, "path": "", "file_size": 0,
    "tensor": ENGRAM_TENSOR, "size": 0, "quant": "", "dims": [],
    "split_no": 0, "split_total": 0, "error": "",
}


def engram_info(path_str: str) -> dict:
    """在主模型的 split 组里找 Engram 表（`per_layer_token_embd.weight`）。

    返回 `{ok,present,embedded,path,file_size,size,quant,dims,split_no,split_total,tensor,error}`：

    - `size` 是 **tensor 数据字节数**（Qwen4 part2 = 11,520,258,048），不是文件大小；
    - `embedded=True` 表示表就在主模型自己的分片里（Qwen4 是 split 2/2），不需要 `--ple`；
      外置 `--ple` 表由 W3-04 按卡里的 `engram_path` 单独判定，这里不算；
    - `ok` 只表示「GGUF 头读成功」，与 `present` 分开（没有表的模型也该是 ok）。
    """
    out = dict(_EMPTY_ENGRAM)
    if not path_str:
        return out
    try:
        files = split_files(Path(path_str))
    except OSError as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out
    error = ""
    for f in files:
        parsed = gguf_tensors(str(f), names=[ENGRAM_TENSOR])
        if not parsed["ok"]:
            error = error or parsed["error"]
            continue
        out["ok"] = True
        for t in parsed["tensors"]:
            if t["name"] != ENGRAM_TENSOR:
                continue
            split = split_of(f.name)
            out.update({
                "present": True,
                "embedded": bool(split),
                "path": str(f),
                "file_size": _file_size(f),
                "size": int(t["size"] or 0),
                "quant": t["type_name"],
                "dims": list(t["dims"]),
                "split_no": int(split[0]) if split else 0,
                "split_total": int(split[1]) if split else 0,
            })
            return out
    out["error"] = error
    return out
