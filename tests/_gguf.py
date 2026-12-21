# -*- coding: utf-8 -*-
"""测试用的最小 GGUF 构造器：只有头 + KV + tensor 信息段，不含 tensor 数据。

布局（GGUF v3）：`GGUF` + u32 version + u64 n_tensors + u64 n_kv，随后
KV 若干、tensor 信息若干；解析方（`core.gguf`）只读到这里，所以不需要真的写数据。
被 `test_gguf_tensors` / `test_engram` / `test_engram_fields` 共用。
"""
import struct


def kv(name, vtype, payload):
    return struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", vtype) + payload


def kv_str(name, value):
    raw = value.encode("utf-8")
    return kv(name, 8, struct.pack("<Q", len(raw)) + raw)


def kv_u32(name, value):
    return kv(name, 4, struct.pack("<I", value))


def kv_str_array(name, items):
    out = kv(name, 9, struct.pack("<I", 8) + struct.pack("<Q", len(items)))
    for item in items:
        raw = item.encode("utf-8")
        out += struct.pack("<Q", len(raw)) + raw
    return out


def kv_bool_array(name, items):
    out = kv(name, 9, struct.pack("<I", 7) + struct.pack("<Q", len(items)))
    return out + b"".join(struct.pack("<?", bool(x)) for x in items)


def kv_u32_array(name, items):
    out = kv(name, 9, struct.pack("<I", 4) + struct.pack("<Q", len(items)))
    return out + b"".join(struct.pack("<I", int(x)) for x in items)


def tensor(name, dims, ttype, offset=0):
    out = struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", len(dims))
    for d in dims:
        out += struct.pack("<Q", d)
    return out + struct.pack("<I", ttype) + struct.pack("<Q", offset)


def build(tensor_specs=(), pairs=()):
    """tensor_specs 是 `(name, dims, type[, offset])` 元组列表；pairs 是 KV 字节。"""
    head = (b"GGUF" + struct.pack("<I", 3)
            + struct.pack("<Q", len(tensor_specs)) + struct.pack("<Q", len(pairs)))
    return head + b"".join(pairs) + b"".join(tensor(*t) for t in tensor_specs)
