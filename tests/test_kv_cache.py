# -*- coding: utf-8 -*-
"""KV cache 估算（2026-12-05 用 llama.cpp 实测校准）。

实测：Qwen3.6-35B-A3B（arch=qwen35moe，40 层，full_attention_interval=4，
head_count_kv=2，key/value_length=256）在 ctx=4096、f16/f16 下
    llama_kv_cache: size = 80.00 MiB (4096 cells, 10 layers), K 40 + V 40
旧公式按 40 层、head_dim=embd/heads=128 算，会得 160 MiB（2 倍）；
Linux 现场 Qwen4 在 163840 ctx 下显示 10660 MiB，比实际大好几倍，
就是这两个原因叠加（混合注意力按全层算 + 头维取错）。
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.gguf import gguf_meta  # noqa: E402
from core.recommend import kv_cache_mb  # noqa: E402

QWEN36 = dict(layers=40, heads=16, embd=2048, heads_kv=2,
              key_len=256, value_len=256, full_attn_interval=4)


class KvCacheTest(unittest.TestCase):
    def test_matches_llama_cpp_f16(self):
        # 4096 × 10 层 × 2 头 × 256 维 × (2+2) 字节 = 80 MiB
        self.assertAlmostEqual(kv_cache_mb(QWEN36, 4096, "f16", "f16"), 80.0, places=3)

    def test_quantized_kv(self):
        # 4096 × 10 × 2 × 256 × (1.0625 + 0.5625) = 32.5 MiB
        self.assertAlmostEqual(kv_cache_mb(QWEN36, 4096, "q8_0", "q4_0"), 32.5, places=3)

    def test_interval_floor(self):
        meta = dict(QWEN36, layers=41)
        # 41 // 4 = 10 个全注意力层（llama.cpp 的 n_layer_full 也是整除）
        self.assertAlmostEqual(kv_cache_mb(meta, 4096, "f16", "f16"), 80.0, places=3)

    def test_plain_gqa_without_interval(self):
        meta = dict(layers=32, heads=32, embd=4096, heads_kv=8)
        # 32 层 × 8 头 × 128 维 × 4 字节 × 1024 ctx = 128 MiB
        self.assertAlmostEqual(kv_cache_mb(meta, 1024, "f16", "f16"), 128.0, places=3)

    def test_key_length_preferred_over_embd_heads(self):
        meta = dict(layers=10, heads=16, embd=2048, heads_kv=2, key_len=256, value_len=128)
        # 10 × 2 × (256×2 + 128×2) × 1024 = 15 MiB
        self.assertAlmostEqual(kv_cache_mb(meta, 1024, "f16", "f16"), 15.0, places=3)

    def test_fallback_when_meta_missing(self):
        # 旧经验公式：ctx/1024 × 层数 × 0.45；不该崩
        self.assertGreater(kv_cache_mb({}, 4096, "q8_0", "q4_0"), 0)
        self.assertGreater(kv_cache_mb(dict(layers=0), 4096, "q8_0", "q4_0"), 0)


class RealGgufTest(unittest.TestCase):
    # 别写死本机路径：别人机器上永远 skip（审计 P3-5）。
    # 想跑真文件校验就设 TLH_TEST_GGUF=<某个 qwen3.5/3.6 MoE gguf>。
    QWEN = Path(os.environ.get("TLH_TEST_GGUF")
                or r"D:\llama.cpp\models\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf")

    @unittest.skipUnless(QWEN.exists(), "没有测试用 GGUF（可设 TLH_TEST_GGUF）")
    def test_reads_hybrid_attention_keys(self):
        m = gguf_meta(str(self.QWEN))
        self.assertEqual(m["arch"], "qwen35moe")
        self.assertEqual(m["key_len"], 256)
        self.assertEqual(m["value_len"], 256)
        self.assertEqual(m["full_attn_interval"], 4)
        self.assertEqual(m["heads_kv"], 2)


if __name__ == "__main__":
    unittest.main()
