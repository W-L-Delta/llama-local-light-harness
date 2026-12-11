# -*- coding: utf-8 -*-
"""GGML 类型表与字节换算（`panel/core/ggml.py`）。

这些数字是预算/推荐的地基：错一位，SSD 模式的 Engram 预算就差几 GB。
锚点用已知的 bits-per-weight（Q4_0=4.5、Q8_0=8.5、IQ4_NL=4.5、Q6_K=6.5625）。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core.ggml import GGML_TYPE_INFO, tensor_bytes, type_name  # noqa: E402


class GgmlTypeTest(unittest.TestCase):
    def test_names_for_common_types(self):
        for type_id, name in ((0, "F32"), (1, "F16"), (2, "Q4_0"), (8, "Q8_0"),
                              (12, "Q4_K"), (14, "Q6_K"), (20, "IQ4_NL"),
                              (23, "IQ4_XS"), (30, "BF16")):
            self.assertEqual(type_name(type_id), name, type_id)

    def test_unknown_type_has_no_name(self):
        self.assertEqual(type_name(999), "")
        self.assertEqual(type_name(-1), "")

    def test_tensor_bytes_math(self):
        self.assertEqual(tensor_bytes([4096, 4096], 1), 4096 * 4096 * 2)
        self.assertEqual(tensor_bytes([32000, 4096], 14), 32000 * 4096 // 256 * 210)
        self.assertEqual(tensor_bytes([4096], 8), 4096 // 32 * 34)
        self.assertEqual(tensor_bytes([4096], 0), 4096 * 4)

    def test_qwen4_engram_table_bytes(self):
        # P §9.1：dims [128, 160003584]、IQ4_NL → 11,520,258,048 B（11.52 GB）
        self.assertEqual(tensor_bytes([128, 160003584], 20), 11_520_258_048)

    def test_unknown_type_or_bad_dims_return_none(self):
        self.assertIsNone(tensor_bytes([8], 999))
        self.assertIsNone(tensor_bytes([3], 2))        # Q4_0 block=32，3 不是整数倍
        self.assertIsNone(tensor_bytes([0], 0))        # 0 元素
        self.assertIsNone(tensor_bytes([], 0))         # 没有维度

    def test_bits_per_weight_anchors(self):
        for type_id, bpw in ((2, 4.5), (8, 8.5), (20, 4.5), (14, 6.5625)):
            name, block, block_bytes = GGML_TYPE_INFO[type_id]
            self.assertAlmostEqual(block_bytes * 8 / block, bpw, places=4, msg=name)

    def test_table_is_sane(self):
        for type_id, (name, block, block_bytes) in GGML_TYPE_INFO.items():
            self.assertIsInstance(type_id, int)
            self.assertTrue(name and name == name.upper(), (type_id, name))
            self.assertGreater(block, 0, name)
            self.assertGreater(block_bytes, 0, name)
            # 每个 block 至少要有 1 字节（防手滑把 34 写成 3.4 之类）
            self.assertGreaterEqual(block_bytes, 1, name)


if __name__ == "__main__":
    unittest.main()
