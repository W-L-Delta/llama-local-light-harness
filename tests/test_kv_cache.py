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
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.gguf import gguf_meta  # noqa: E402
from core.recommend import kv_cache_mb  # noqa: E402
from _gguf import build, kv_bool_array, kv_str, kv_u32, kv_u32_array  # noqa: E402

QWEN36 = dict(layers=40, heads=16, embd=2048, heads_kv=2,
              key_len=256, value_len=256, full_attn_interval=4)
GEMMA4 = dict(layers=30, heads=16, embd=2816, heads_kv=8,
              key_len=512, value_len=512, key_len_swa=256, value_len_swa=256,
              sliding_window=1024,
              sliding_window_pattern=([True] * 5 + [False]) * 5)
# 真实 qwen4 gemma4 形状：48 层 = 40 SWA + 8 全注意力；head_count_kv 是逐层数组，
# 全注意力层只有 1 个 KV 头（见 llama.cpp 启动日志 n_head_kv = [8,8,8,8,8,1,...]）。
GEMMA4_PATTERN = ([True] * 5 + [False]) * 8
GEMMA4_REAL = dict(layers=48, heads=16, embd=3840, heads_kv=8,
                   heads_kv_layers=[8 if local else 1 for local in GEMMA4_PATTERN],
                   key_len=512, value_len=512, key_len_swa=256, value_len_swa=256,
                   sliding_window=1024, sliding_window_pattern=GEMMA4_PATTERN)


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

    def test_gemma4_swa_uses_window_for_local_layers(self):
        # 5 全注意力层 × 32K × 8 头 × 512 维 + 25 本地层 × (window1024+ubatch512) × 8 头 × 256 维
        # q4_0 k/v：全层 720 MiB + 本地层 84.375 MiB。
        self.assertAlmostEqual(kv_cache_mb(GEMMA4, 32768, "q4_0", "q4_0"),
                               804.375, places=3)
        # ctx 小于窗口时，本地层跟随 ctx，不会大于全长。
        self.assertLessEqual(kv_cache_mb(GEMMA4, 512, "q4_0", "q4_0"),
                             kv_cache_mb(GEMMA4, 1024, "q4_0", "q4_0"))

    def test_gemma4_per_layer_kv_heads_and_swa_ubatch_cells(self):
        # 对真实 gemma4 形状：16K f16 实际 KV = non-SWA 256 + SWA 480 = 736 MiB
        # （llama.cpp verbose: 8 layers K/V 各128 + 40 layers K/V 各240，1536 SWA cells）。
        self.assertAlmostEqual(kv_cache_mb(GEMMA4_REAL, 16384, "f16", "f16"), 736.0, places=3)
        # 8K 时 non-SWA 减半为128，SWA 仍是 480（窗口+ubatch）→ 608 MiB。
        self.assertAlmostEqual(kv_cache_mb(GEMMA4_REAL, 8192, "f16", "f16"), 608.0, places=3)
        # ubatch 也会改变 SWA cells：1024+1024=2048 → SWA 640 + nonSWA 256 = 896 MiB。
        self.assertAlmostEqual(kv_cache_mb(GEMMA4_REAL, 16384, "f16", "f16",
                                           ubatch_size=1024), 896.0, places=3)

    def test_gemma4_gguf_array_heads_and_kv_cache(self):
        pairs = [
            kv_str("general.architecture", "gemma4"),
            kv_u32("gemma4.block_count", 48),
            kv_u32("gemma4.attention.head_count", 16),
            kv_u32("gemma4.embedding_length", 3840),
            kv_u32_array("gemma4.attention.head_count_kv",
                         [8 if local else 1 for local in GEMMA4_PATTERN]),
            kv_u32("gemma4.attention.key_length", 512),
            kv_u32("gemma4.attention.value_length", 512),
            kv_u32("gemma4.attention.key_length_swa", 256),
            kv_u32("gemma4.attention.value_length_swa", 256),
            kv_u32("gemma4.attention.sliding_window", 1024),
            kv_bool_array("gemma4.attention.sliding_window_pattern", GEMMA4_PATTERN),
        ]
        d = Path(tempfile.mkdtemp(prefix="gguf-gemma4-kv-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        p = d / "gemma4.gguf"
        p.write_bytes(build(pairs=pairs))
        m = gguf_meta(str(p))
        self.assertEqual(m["heads_kv"], 8)
        self.assertEqual(m["heads_kv_layers"], [8 if local else 1 for local in GEMMA4_PATTERN])
        self.assertAlmostEqual(kv_cache_mb(m, 16384, "f16", "f16"), 736.0, places=3)

    def test_gemma4_pattern_parsed_from_gguf(self):
        pairs = [
            kv_str("general.architecture", "gemma4"),
            kv_u32("gemma4.block_count", 30),
            kv_u32("gemma4.embedding_length", 2816),
            kv_u32("gemma4.attention.head_count", 16),
            kv_u32("gemma4.attention.head_count_kv", 8),
            kv_u32("gemma4.attention.key_length", 512),
            kv_u32("gemma4.attention.value_length", 512),
            kv_u32("gemma4.attention.key_length_swa", 256),
            kv_u32("gemma4.attention.value_length_swa", 256),
            kv_u32("gemma4.attention.sliding_window", 1024),
            kv_bool_array("gemma4.attention.sliding_window_pattern",
                          [True] * 5 + [False] + [True] * 24),
        ]
        d = Path(tempfile.mkdtemp(prefix="gguf-swa-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        p = d / "g.gguf"
        p.write_bytes(build(pairs=pairs))
        m = gguf_meta(str(p))
        self.assertEqual(m["arch"], "gemma4")
        self.assertEqual(m["key_len_swa"], 256)
        self.assertEqual(m["value_len_swa"], 256)
        self.assertEqual(m["sliding_window"], 1024)
        self.assertEqual(len(m["sliding_window_pattern"]), 30)
        self.assertEqual(m["sliding_window_pattern"][5], False)
        self.assertEqual(sum(1 for x in m["sliding_window_pattern"] if not x), 1)

    def test_key_length_preferred_over_embd_heads(self):
        meta = dict(layers=10, heads=16, embd=2048, heads_kv=2, key_len=256, value_len=128)
        # 10 × 2 × (256×2 + 128×2) × 1024 = 15 MiB
        self.assertAlmostEqual(kv_cache_mb(meta, 1024, "f16", "f16"), 15.0, places=3)

    def test_fallback_when_meta_missing(self):
        # 经验公式：ctx/1024 × 层数 × 0.45 是 f16 基线；量化 KV 必须按 KV 字节数缩放。
        base = kv_cache_mb({}, 4096, "f16", "f16")
        self.assertAlmostEqual(base, (4096 / 1024.0) * 32 * 0.45, places=3)
        q8 = kv_cache_mb({}, 4096, "q8_0", "q8_0")
        q4 = kv_cache_mb({}, 4096, "q4_0", "q4_0")
        self.assertAlmostEqual(q8, base * 1.0625 / 2, places=3)
        self.assertAlmostEqual(q4, base * 0.5625 / 2, places=3)
        self.assertLess(q4, q8)
        self.assertLess(q8, base)
        # 混合 K/V 量化按两种字节数的平均缩放。
        self.assertAlmostEqual(kv_cache_mb({}, 4096, "q8_0", "q4_0"),
                               base * (1.0625 + 0.5625) / 4, places=3)
        # 部分元数据（有层数、无 heads/embd）仍按该层数走回退，不硬编码 32。
        self.assertAlmostEqual(kv_cache_mb(dict(layers=48), 4096, "f16", "f16"),
                               (4096 / 1024.0) * 48 * 0.45, places=3)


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
