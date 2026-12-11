# -*- coding: utf-8 -*-
"""Engram 检测（`panel/core/engram.py` / W3-01）。

合成 GGUF 验证分片扫描与字段；真实 Qwen4 两片放在 `RealQwen4EngramTest`，
没有文件时自动跳过（模板同 `test_kv_cache.RealGgufTest`，可用环境变量覆盖）。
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
from core.engram import ENGRAM_TENSOR, engram_info  # noqa: E402
from core.gguf import gguf_meta  # noqa: E402

F16 = 1
IQ4_NL = 20
PART2_TENSOR_BYTES = 11_520_258_048      # [128, 160003584] × IQ4_NL
PART2_FILE_BYTES = 11_520_258_240        # 上面 + 192 字节头（真实文件实测）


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


class EngramInfoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="engram-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()

    def tearDown(self):
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _write(self, name, tensors, pairs=()):
        path = self.tmp / name
        path.write_bytes(_build(tensors, pairs))
        return path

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
        self.assertEqual(info["tensor"], ENGRAM_TENSOR)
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
        self.assertEqual(info["dims"], [])

    def test_missing_and_empty_paths_are_not_fatal(self):
        info = engram_info(str(self.tmp / "missing-00001-of-00002.gguf"))
        self.assertFalse(info["ok"])
        self.assertFalse(info["present"])
        self.assertEqual(engram_info(""), engram_info(""))       # 空输入稳定返回
        self.assertFalse(engram_info("")["ok"])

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

    def test_split_scan_finds_the_table(self):
        info = engram_info(str(REAL_PART1))
        self.assertTrue(info["ok"], info["error"])
        self.assertTrue(info["present"])
        self.assertTrue(info["embedded"])
        self.assertEqual(info["split_no"], 2)
        self.assertEqual(info["split_total"], 2)
        self.assertTrue(info["path"].endswith("-00002-of-00002.gguf"), info["path"])
        self.assertEqual(info["quant"], "IQ4_NL")
        self.assertEqual(info["dims"], [128, 160003584])
        self.assertEqual(info["size"], PART2_TENSOR_BYTES)
        self.assertEqual(info["file_size"], PART2_FILE_BYTES)

    def test_part2_has_exactly_that_one_tensor(self):
        from core.gguf import gguf_tensors
        got = gguf_tensors(str(self.part2))
        self.assertTrue(got["ok"], got["error"])
        self.assertEqual([t["name"] for t in got["tensors"]], [ENGRAM_TENSOR])
        self.assertEqual(got["tensors"][0]["type"], IQ4_NL)
        self.assertEqual(got["tensors"][0]["size"], PART2_TENSOR_BYTES)


if __name__ == "__main__":
    unittest.main()
