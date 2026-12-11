# -*- coding: utf-8 -*-
"""`gguf_tensors` / `engram_info` 的单元测试。

用合成的 GGUF（只有头 + KV + tensor 信息段，没有数据）验证解析，不依赖真实模型；
真实 Qwen4 的两片放在 `RealQwen4EngramTest`，没有文件时自动跳过。
"""
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core import gguf  # noqa: E402
from core.gguf import ENGRAM_TENSOR, engram_info, gguf_meta, gguf_tensors  # noqa: E402

F16 = 1
Q6_K = 14
IQ4_NL = 20
# 128 × 160003584 个 IQ4_NL 元素 = 20,480,458,752 / 32 block × 18 字节
PART2_TENSOR_BYTES = 11_520_258_048


def _kv(name, vtype, payload):
    return struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", vtype) + payload


def _kv_str(name, value):
    raw = value.encode("utf-8")
    return _kv(name, 8, struct.pack("<Q", len(raw)) + raw)


def _kv_u32(name, value):
    return _kv(name, 4, struct.pack("<I", value))


def _tensor(name, dims, ttype, offset=0):
    out = struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", len(dims))
    for d in dims:
        out += struct.pack("<Q", d)
    return out + struct.pack("<I", ttype) + struct.pack("<Q", offset)


def _build(tensors, pairs=()):
    head = (b"GGUF" + struct.pack("<I", 3)
            + struct.pack("<Q", len(tensors)) + struct.pack("<Q", len(pairs)))
    return head + b"".join(pairs) + b"".join(_tensor(*t) for t in tensors)


class _Base(unittest.TestCase):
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


class GgufTensorsTest(_Base):
    def test_reads_names_dims_types_and_sizes(self):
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
        self.assertEqual(q["size"], 4096 * 4096 * 2)
        out = got["tensors"][1]
        self.assertEqual(out["offset"], 33_554_432)
        self.assertEqual(out["size"], 32000 * 4096 // 256 * 210)

    def test_iq4_nl_size_matches_qwen4_part2(self):
        path = self._write("qwen4-00002-of-00002.gguf",
                           [(ENGRAM_TENSOR, [128, 160003584], IQ4_NL)])
        tensor = gguf_tensors(str(path))["tensors"][0]
        self.assertEqual(tensor["name"], ENGRAM_TENSOR)
        self.assertEqual(tensor["type_name"], "IQ4_NL")
        self.assertEqual(tensor["size"], PART2_TENSOR_BYTES)

    def test_unknown_type_has_no_size(self):
        path = self._write("m.gguf", [("weird.weight", [8], 999)])
        tensor = gguf_tensors(str(path))["tensors"][0]
        self.assertEqual(tensor["type_name"], "")
        self.assertIsNone(tensor["size"])

    def test_names_filter(self):
        path = self._write("m.gguf", [("a.weight", [4], F16), ("b.weight", [4], F16)])
        got = gguf_tensors(str(path), names=["b.weight"])
        self.assertEqual([t["name"] for t in got["tensors"]], ["b.weight"])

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


class EngramInfoTest(_Base):
    def _model_pair(self, with_engram=True):
        part1 = self._write("Qwen4-UD-Q4_K_M-00001-of-00002.gguf",
                            [("blk.0.attn_q.weight", [8, 8], F16)],
                            [_kv_str("general.architecture", "qwen4exp")])
        tensors = ([(ENGRAM_TENSOR, [128, 160003584], IQ4_NL)] if with_engram
                   else [("blk.1.attn_q.weight", [8, 8], F16)])
        part2 = self._write("Qwen4-UD-Q4_K_M-00002-of-00002.gguf", tensors,
                            [_kv_u32("split.no", 1), _kv_u32("split.count", 2)])
        return part1, part2

    def test_finds_engram_in_second_split(self):
        part1, part2 = self._model_pair()
        info = engram_info(str(part1))
        self.assertTrue(info["ok"], info["error"])
        self.assertTrue(info["present"])
        self.assertTrue(info["embedded"])
        self.assertEqual(info["split_no"], 2)
        self.assertEqual(info["split_total"], 2)
        self.assertEqual(Path(info["path"]), part2)
        self.assertEqual(info["quant"], "IQ4_NL")
        self.assertEqual(info["dims"], [128, 160003584])
        self.assertEqual(info["size"], PART2_TENSOR_BYTES)
        self.assertEqual(info["file_size"], part2.stat().st_size)

    def test_detected_when_called_on_part2(self):
        _part1, part2 = self._model_pair()
        info = engram_info(str(part2))
        self.assertTrue(info["present"])
        self.assertEqual(Path(info["path"]), part2)

    def test_model_without_engram_is_ok_but_absent(self):
        part1, _part2 = self._model_pair(with_engram=False)
        info = engram_info(str(part1))
        self.assertTrue(info["ok"])
        self.assertFalse(info["present"])
        self.assertEqual(info["size"], 0)
        self.assertEqual(info["quant"], "")

    def test_missing_file_is_empty(self):
        info = engram_info(str(self.tmp / "missing-00001-of-00002.gguf"))
        self.assertFalse(info["ok"])
        self.assertFalse(info["present"])

    def test_gguf_meta_on_engram_part_does_not_crash(self):
        _part1, part2 = self._model_pair()
        # part2 只有 split.* KV、没有 general.architecture：meta 宁可空也不能崩
        meta = gguf_meta(str(part2))
        self.assertFalse(meta["ok"])
        self.assertEqual(meta["arch"], "")
        self.assertEqual(meta["layers"], 0)


REAL_PART1 = Path(os.environ.get(
    "TLH_TEST_ENGRAM",
    r"C:\Temp\Qwen4-35B-A3B\Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"))


@unittest.skipUnless(REAL_PART1.exists(), "没有 Qwen4 part1（可设 TLH_TEST_ENGRAM）")
class RealQwen4EngramTest(unittest.TestCase):
    """真实文件核对：part2 = 单 tensor / IQ4_NL / 11.52GB；part2 无 arch 也能检测。"""

    @property
    def part2(self) -> Path:
        return REAL_PART1.with_name(REAL_PART1.name.replace("-00001-of-", "-00002-of-"))

    def test_part2_has_exactly_the_engram_tensor(self):
        tensors = gguf_tensors(str(self.part2))
        self.assertTrue(tensors["ok"], tensors["error"])
        self.assertEqual(len(tensors["tensors"]), 1)
        t = tensors["tensors"][0]
        self.assertEqual(t["name"], ENGRAM_TENSOR)
        self.assertEqual(t["dims"], [128, 160003584])
        self.assertEqual(t["type_name"], "IQ4_NL")
        self.assertEqual(t["size"], PART2_TENSOR_BYTES)

    def test_split_scan_finds_it_from_part1(self):
        info = engram_info(str(REAL_PART1))
        self.assertTrue(info["ok"], info["error"])
        self.assertTrue(info["present"])
        self.assertEqual(info["split_no"], 2)
        self.assertEqual(info["split_total"], 2)
        self.assertTrue(info["path"].endswith("-00002-of-00002.gguf"), info["path"])
        self.assertEqual(info["quant"], "IQ4_NL")
        self.assertEqual(info["size"], PART2_TENSOR_BYTES)
        self.assertEqual(info["file_size"], 11_520_258_240)
        self.assertTrue(info["embedded"])


if __name__ == "__main__":
    unittest.main()
