"""GGUF 头解析（纯函数，便于单元测试）。

只读 KV 段，不读 tensor；词表这类大数组只跳过不解析。
"""
from __future__ import annotations

import struct
from pathlib import Path

GGUF_TYPES = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i",
              6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}

_CACHE: dict = {}
_CACHE_MAX = 64      # 键含 mtime，只增不减会让长跑进程无界增长（审计 P3-7）


def _cache_put(key, value) -> None:
    """写入并维持上限（近似 LRU：命中时会先 pop 再放回队尾）。"""
    _CACHE[key] = value
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)), None)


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

    def read_str(fh) -> str:
        n, = struct.unpack("<Q", fh.read(8))
        if int(n) > 64 * 1024 * 1024:
            raise ValueError("string too large")
        return fh.read(int(n)).decode("utf-8", "replace")

    def skip_val(fh, vtype) -> None:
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
                    skip_val(fh, atype)
            return
        fmt = GGUF_TYPES.get(vtype)
        if not fmt:
            raise ValueError("bad value type")
        fh.seek(struct.calcsize("<" + fmt), 1)

    def read_val(fh, vtype):
        if vtype == 8:
            return read_str(fh)
        if vtype == 9:
            atype, = struct.unpack("<I", fh.read(4))
            n, = struct.unpack("<Q", fh.read(8))
            if int(n) > 2_000_000:
                raise ValueError("array too big")
            first = None
            for i in range(int(n)):
                if i == 0:
                    first = read_val(fh, atype)
                else:
                    skip_val(fh, atype)
            return first
        fmt = GGUF_TYPES.get(vtype)
        if not fmt:
            raise ValueError("bad value type")
        size = struct.calcsize("<" + fmt)
        return struct.unpack("<" + fmt, fh.read(size))[0]

    try:
        with open(path_str, "rb") as fh:
            if fh.read(4) != b"GGUF":
                return empty
            fh.seek(8)                       # 跳过 magic(4) + version(4)
            _n_tensors, n_kv = struct.unpack("<QQ", fh.read(16))
            for _ in range(int(n_kv)):
                name = read_str(fh)
                vtype, = struct.unpack("<I", fh.read(4))
                if not is_wanted(name):
                    skip_val(fh, vtype)
                    continue
                val = read_val(fh, vtype)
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
