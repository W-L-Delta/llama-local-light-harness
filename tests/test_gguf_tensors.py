# -*- coding: utf-8 -*-
"""`gguf_tensors` 的单元测试：合成 GGUF（只有头 + KV + tensor 信息段，没有数据）。

「量化 → 字节」的换算在 `test_ggml_types.py` 单独测；这里只验证 tensor 段怎么读：
名字/维度/类型/偏移/过滤/坏文件/缓存，以及跳过词表数组后位置不跑偏。
"""
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core import gguf  # noqa: E402
from core.gguf import gguf_tensors  # noqa: E402

F16 = 1
Q6_K = 14


def _kv(name, vtype, payload):
    return struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", vtype) + payload


def _kv_str(name, value):
    raw = value.encode("utf-8")
    return _kv(name, 8, struct.pack("<Q", len(raw)) + raw)


def _kv_str_array(name, items):
    out = _kv(name, 9, struct.pack("<I", 8) + struct.pack("<Q", len(items)))
    for item in items:
        raw = item.encode("utf-8")
        out += struct.pack("<Q", len(raw)) + raw
    return out


def _tensor(name, dims, ttype, offset=0):
    out = struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", len(dims))
    for d in dims:
        out += struct.pack("<Q", d)
    return out + struct.pack("<I", ttype) + struct.pack("<Q", offset)


def _build(tensors, pairs=()):
    head = (b"GGUF" + struct.pack("<I", 3)
            + struct.pack("<Q", len(tensors)) + struct.pack("<Q", len(pairs)))
    return head + b"".join(pairs) + b"".join(_tensor(*t) for t in tensors)


class GgufTensorsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gguf-tensors-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # 别让别的用例的缓存干扰（也避免我们污染它）
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()

    def tearDown(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _write(self, name, tensors, pairs=(), data=b""):
        path = self.tmp / name
        path.write_bytes(_build(tensors, pairs) + data)
        return path

    def test_reads_names_dims_types_offsets_and_sizes(self):
        path = self._write("m.gguf", [
            ("blk.0.attn_q.weight", [4096, 4096], F16),
            ("output.weight", [32000, 4096], Q6_K, 33_554_432),
        ], [_kv_str("general.architecture", "qwen4exp")])
        got = gguf_tensors(str(path))
        self.assertTrue(got["ok"], got["error"])
        self.assertEqual([t["name"] for t in got["tensors"]],
                         ["blk.0.attn_q.weight", "output.weight"])
        q = got["tensors"][0]
        self.assertEqual(q["dims"], [4096, 4096])
        self.assertEqual(q["type"], F16)
        self.assertEqual(q["type_name"], "F16")
        self.assertEqual(q["offset"], 0)
        self.assertEqual(q["size"], 4096 * 4096 * 2)
        out = got["tensors"][1]
        self.assertEqual(out["offset"], 33_554_432)
        self.assertEqual(out["size"], 32000 * 4096 // 256 * 210)

    def test_skips_tokenizer_array_before_tensor_section(self):
        """词表字符串数组必须真的跳过，否则后面的 tensor 名会读成乱码。"""
        path = self._write(
            "m.gguf",
            [("per_layer_token_embd.weight", [128, 160003584], 20)],
            [_kv_str("general.architecture", "qwen4exp"),
             _kv_str_array("tokenizer.ggml.tokens", ["a", "bc", "def", "四"])],
        )
        got = gguf_tensors(str(path))
        self.assertTrue(got["ok"], got["error"])
        self.assertEqual(len(got["tensors"]), 1)
        self.assertEqual(got["tensors"][0]["dims"], [128, 160003584])
        self.assertEqual(got["tensors"][0]["type_name"], "IQ4_NL")

    def test_names_filter(self):
        path = self._write("m.gguf", [("a.weight", [4], F16), ("b.weight", [4], F16)])
        got = gguf_tensors(str(path), names=["b.weight"])
        self.assertEqual([t["name"] for t in got["tensors"]], ["b.weight"])

    def test_unknown_type_and_bad_dims_are_reported_not_faked(self):
        path = self._write("m.gguf", [
            ("weird.weight", [8], 999),
            ("q4.odd", [3], 2),          # Q4_0 block=32，3 不是整数倍
        ])
        got = gguf_tensors(str(path))
        self.assertTrue(got["ok"], got["error"])
        weird, odd = got["tensors"]
        self.assertEqual(weird["type_name"], "")
        self.assertIsNone(weird["size"])
        self.assertEqual(odd["type_name"], "Q4_0")
        self.assertIsNone(odd["size"])

    def test_zero_tensors_is_ok(self):
        path = self._write("m.gguf", [], [_kv_str("general.architecture", "qwen4exp")])
        got = gguf_tensors(str(path))
        self.assertTrue(got["ok"], got["error"])
        self.assertEqual(got["tensors"], [])

    def test_bad_files_return_empty_not_raise(self):
        bad = self.tmp / "bad.gguf"
        bad.write_bytes(b"NOPE" + b"\0" * 32)
        self.assertFalse(gguf_tensors(str(bad))["ok"])
        self.assertEqual(gguf_tensors(str(bad))["tensors"], [])

        trunc = self.tmp / "trunc.gguf"
        trunc.write_bytes(b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 3, 0) + b"\x01")
        self.assertFalse(gguf_tensors(str(trunc))["ok"])

        self.assertFalse(gguf_tensors("")["ok"])
        self.assertFalse(gguf_tensors(str(self.tmp / "nope.gguf"))["ok"])

    def test_result_is_cached_by_mtime_and_size(self):
        path = self._write("m.gguf", [("a.weight", [4], F16)])
        gguf_tensors(str(path))
        st = path.stat()
        key = (str(path), int(st.st_mtime), int(st.st_size), "tensors")
        self.assertIn(key, gguf._CACHE)
        self.assertEqual(gguf_tensors(str(path)), gguf_tensors(str(path)))


if __name__ == "__main__":
    unittest.main()
