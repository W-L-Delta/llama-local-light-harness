"""GGUF 头解析（纯函数，便于单元测试）。

只读 KV 段与 tensor 信息段（name/dims/type/offset）；词表这类大数组只跳过不解析，
tensor 数据一个字节都不读。Engram 检测（`per_layer_token_embd`）必须读 tensor 段：
part2 这类文件没有 `general.architecture`，只看 metadata 是发现不了的。
"""
from __future__ import annotations

import re
import struct
from pathlib import Path

from core.ggml import tensor_bytes, type_name

GGUF_TYPES = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i",
              6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}

# 单个 GGUF string 的字节上限（审计 2026-12-19：字符串数组的跳过路径也要设限，
# 否则恶意文件可以声明超大元素让面板一次性分配大缓冲）。
_MAX_STRING_BYTES = 64 * 1024 * 1024

# 分片命名：foo-00001-of-00002.gguf；元数据只在第一片，读后几片时回退
_SPLIT_RE = re.compile(r"[-_.](\d{5})-of-(\d{5})$", re.I)


def _metadata_source(path: Path) -> Path:
    """分片模型的 KV 段在 llama.cpp 约定的第一片里；外部/Linux 卡路径给到后几片时回退。

    第一片不存在就保持原样，让调用方按坏文件处理（不要悄悄读错文件）。
    """
    m = _SPLIT_RE.search(path.stem)
    if not m:
        return path
    no, total = int(m.group(1)), int(m.group(2))
    if no <= 1 or total < 2:
        return path
    base = _SPLIT_RE.sub("", path.stem)
    first = path.with_name("%s-00001-of-%05d.gguf" % (base, total))
    return first if first.is_file() else path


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
    if int(n) > _MAX_STRING_BYTES:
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
                slen = int(struct.unpack_from("<Q", buf, pos)[0])
                if slen > _MAX_STRING_BYTES:
                    raise ValueError("string too large")
                need = 8 + slen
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


def _read_array(fh, vtype):
    """读一个小数组（目前只给 sliding_window_pattern；大数组仍走 skip）。"""
    if vtype != 9:
        return [_read_val(fh, vtype)]
    atype, = struct.unpack("<I", fh.read(4))
    n, = struct.unpack("<Q", fh.read(8))
    count = int(n)
    if count > 4096:
        raise ValueError("array too big")
    return [_read_val(fh, atype) for _ in range(count)]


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
    `preserve_thinking`，以及模板语法里的裸 `thinking` 变量）的模型用布尔 off/on；
    都没有视为不支持。两个变量同时存在时**只走 reasoning_effort**，避免混发（W2-06）。
    """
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
    # 少数模板用裸 `thinking` 变量做布尔开关（不是 enable_thinking/preserve_thinking）。
    # 只认模板语法里的变量用法，避免把正文/标签里的 "thinking" 误判成开关。
    if re.search(r"(?:\{%-?\s*(?:if|elif|set)\s+thinking\b)|"
                 r"(?<![\w.])thinking\s*(?:\|\s*default|is\s+(?:not\s+)?(?:none|defined|boolean)\b|==|!=)",
                 text, re.I):
        return {"thinking_kwarg": "thinking", "thinking_levels": ["off", "on"],
                "thinking_auto": True, "thinking_both": False,
                "thinking_off_kwarg": "thinking"}
    return {"thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False,
             "thinking_both": False, "thinking_off_kwarg": ""}


# 有效层数上限：loop 元数据是文件里的 u32，恶意/损坏值不能让我们按它分配超大数组。
_MAX_LOOP_LAYERS = 4096


def _loop_layer_map(physical: int, num_loops: int, loop_start: int,
                    loop_end: int, loop_count: int) -> list[int]:
    """loop 模型的「逻辑层 -> 物理块」映射；没有 loop 或布局不合法时返回 []。

    与 llama.cpp 的 hparams.n_layer() / loop_layer() 同口径（b13721 实测）：
    - Nanbeige 4.2：整个栈重复 `num_loops` 次（22 × 2 = 44 层）；
    - Inkling-2 Mini：只有 [loop.start, loop.end) 核心段重复 `loop.count` 次
      （24 + (18-6) × (3-1) = 48 层），不是 block_count × count。
    两个布局同时出现时以核心段重复为准（llama.cpp 的 looped 布局）。
    """
    if physical <= 0 or physical > _MAX_LOOP_LAYERS:
        return []
    if loop_count > 1 and 0 <= loop_start < loop_end <= physical:
        total = physical + (loop_count - 1) * (loop_end - loop_start)
        if total > _MAX_LOOP_LAYERS:
            return []
        mapping = list(range(loop_start))
        core = list(range(loop_start, loop_end))
        for _ in range(loop_count):
            mapping.extend(core)
        mapping.extend(range(loop_end, physical))
        return mapping
    if num_loops > 1:
        total = physical * num_loops
        if total > _MAX_LOOP_LAYERS:
            return []
        return [i % physical for i in range(total)]
    return []


def _expand_loop_layout(out: dict, num_loops: int, loop_start: int,
                        loop_end: int, loop_count: int) -> None:
    """把 loop 的重复访问展开成 llama.cpp 实际使用的逻辑层数与逐层数组。"""
    physical = int(out.get("layers") or 0)
    mapping = _loop_layer_map(physical, num_loops, loop_start, loop_end, loop_count)
    if not mapping or len(mapping) == physical:
        return
    # KV 估算按真实访问层数算（llama.cpp 每个 loop 访问各有一份 KV 槽位）：
    # heads_kv_layers / sliding_window_pattern 若按物理层给出，也要按同一映射展开。
    for key in ("heads_kv_layers", "sliding_window_pattern"):
        arr = out.get(key)
        if isinstance(arr, list) and len(arr) == physical:
            out[key] = [arr[i] for i in mapping]
    out["layers"] = len(mapping)


def gguf_meta(path_str: str) -> dict:
    """只读 GGUF 头部的 KV 段：层数 / Q 头数 / KV 头数 / 隐层 / 训练上下文 / 专家数。

    词表这类字符串数组只跳过不解析（15 万条会把启动拖死），只对需要的键取标量。
    读失败返回空结构，调用方退回经验公式。loop 模型（Nanbeige / Inkling）的
    `layers` 是展开重复访问后的有效层数，逐层数组同样按访问顺序展开。
    """
    empty = {"ok": False, "arch": "", "layers": 0, "heads": 0, "heads_kv": 0,
             # Gemma4 的 head_count_kv 是逐层数组（全注意力层常只有 1 个 KV 头，SWA 层是 8）
             "heads_kv_layers": [],
             "embd": 0, "ctx_train": 0, "experts": 0, "experts_used": 0, "expert_shared_count": 0,
             "file_type": 0, "has_tools": False,
             # DSpark 草稿头训练 block size（dflash.block_size，兼容 dspark.block_size）；0 = 未提供
             "draft_block_size": 0,
             # KV 估算用：每头 K/V 维度（有的模型 ≠ embd/heads）、每隔几层才有一个全注意力层
             "key_len": 0, "value_len": 0, "full_attn_interval": 0,
             # MLA（DeepSeek2 系，如 GLM-4.7-Flash）：KV 以压缩 latent 缓存，V 不单独占 KV cache
             "kv_lora_rank": 0,
             # Gemma4 等逐层滑动窗口：true = 本地窗口层，false = 全注意力层
             "key_len_swa": 0, "value_len_swa": 0, "sliding_window": 0,
             "sliding_window_pattern": [], "shared_kv_layers": 0,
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
              "tokenizer.chat_template",
              # DSpark 草稿头的 block size（dflash 为规范键，dspark 为兼容旧写法）
              "dflash.block_size", "dspark.block_size")
    wanted_suffix = (".block_count", ".head_count_kv", ".head_count",
                     ".embedding_length", ".context_length", ".expert_count", ".expert_used_count",
                     ".expert_shared_count",
                     ".attention.key_length", ".attention.value_length", ".full_attention_interval",
                     ".attention.kv_lora_rank",
                     ".attention.key_length_swa", ".attention.value_length_swa",
                     ".attention.sliding_window", ".attention.sliding_window_pattern",
                     ".attention.shared_kv_layers",
                     # loop 布局（Nanbeige num_loops；Inkling loop.start/end/count）
                     ".num_loops", ".loop.start", ".loop.end", ".loop.count")

    def is_wanted(name: str) -> bool:
        return name in wanted or name.endswith(wanted_suffix)

    # loop 布局元数据：读完整个 KV 段后才能算展开后的逻辑层数（键顺序不固定）
    loop_num = loop_start = loop_end = loop_count = 0
    src = _metadata_source(path)
    try:
        with open(src, "rb") as fh:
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
                if name.endswith(".attention.sliding_window_pattern") and vtype == 9:
                    out["sliding_window_pattern"] = _read_array(fh, vtype)
                    continue
                if name.endswith(".head_count_kv") and vtype == 9:
                    # 数组要整段读出来（不能像标量那样只取第一个元素）：Gemma4 的
                    # 全局注意力层 KV 头数远少于本地窗口层，KV 预算必须逐层算。
                    arr = _read_array(fh, vtype)
                    out["heads_kv_layers"] = [int(x or 0) for x in arr]
                    out["heads_kv"] = max(out["heads_kv_layers"]) if out["heads_kv_layers"] else 0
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
                elif name == "dflash.block_size":
                    # DSpark 草稿头训练 block size（Qwen3 系为 7，DeepSeek 等可能 5）
                    out["draft_block_size"] = int(val or 0)
                elif name == "dspark.block_size":
                    # 兼容旧写法；两个元数据键同时存在时优先规范的 dflash.block_size
                    if not out["draft_block_size"]:
                        out["draft_block_size"] = int(val or 0)
                elif name.endswith(".num_loops"):
                    loop_num = int(val or 0)
                elif name.endswith(".loop.start"):
                    loop_start = int(val or 0)
                elif name.endswith(".loop.end"):
                    loop_end = int(val or 0)
                elif name.endswith(".loop.count"):
                    loop_count = int(val or 0)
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
                elif name.endswith(".expert_shared_count"):
                    # 每 token 必激活的共享专家（GLM-4.7-Flash 等）：漏掉会低估激活权重
                    out["expert_shared_count"] = int(val or 0)
                elif name.endswith(".attention.key_length"):
                    out["key_len"] = int(val or 0)
                elif name.endswith(".attention.value_length"):
                    out["value_len"] = int(val or 0)
                elif name.endswith(".attention.kv_lora_rank"):
                    out["kv_lora_rank"] = int(val or 0)
                elif name.endswith(".full_attention_interval"):
                    # 混合注意力（线性/SSM 层不存 KV）：每隔 N 层才有一个全注意力层
                    out["full_attn_interval"] = int(val or 0)
                elif name.endswith(".attention.key_length_swa"):
                    out["key_len_swa"] = int(val or 0)
                elif name.endswith(".attention.value_length_swa"):
                    out["value_len_swa"] = int(val or 0)
                elif name.endswith(".attention.sliding_window"):
                    out["sliding_window"] = int(val or 0)
                elif name.endswith(".attention.shared_kv_layers"):
                    out["shared_kv_layers"] = int(val or 0)
        _expand_loop_layout(out, loop_num, loop_start, loop_end, loop_count)
        out["ok"] = out["layers"] > 0
    except Exception:  # noqa: BLE001
        out = dict(empty)
    _cache_put(cache_key, out)
    return out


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
                tensors.append({
                    "name": name,
                    "dims": [int(d) for d in dims],
                    "type": int(ttype),
                    "type_name": type_name(ttype),
                    "offset": int(offset),
                    "size": tensor_bytes(dims, ttype),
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

