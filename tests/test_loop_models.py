# -*- coding: utf-8 -*-
"""loop 模型的层数：GGUF 的 block_count 是物理块数，推理时按访问次数展开。

一键调参把 `meta["layers"]` 当作满层 ngl / KV 层数，所以这里必须和 llama.cpp
hparams.n_layer() 同口径：
- Nanbeige 4.2：block_count × num_loops（22 × 2 = 44，KV 也是 44 份）；
- Inkling-2 Mini：核心段 [loop.start, loop.end) 重复 loop.count 次，
  24 + (18 - 6) × (3 - 1) = 48（不是 block_count × count）。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.gguf import gguf_meta  # noqa: E402
from core.recommend import kv_cache_mb, layer_count, pick_offload  # noqa: E402
from core.tuning_calc import _rec_offload  # noqa: E402

try:
    from tests._gguf import build, kv_bool_array, kv_str, kv_u32, kv_u32_array
except ImportError:  # discover -s tests / 直接跑文件
    from _gguf import build, kv_bool_array, kv_str, kv_u32, kv_u32_array


class _MetaCase(unittest.TestCase):
    def meta(self, pairs):
        tmp = Path(tempfile.mkdtemp(prefix="loop-gguf-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        path = tmp / "loop.gguf"
        path.write_bytes(build(pairs=pairs))
        self.path = path
        return gguf_meta(str(path))


NANBEIGE_PAIRS = [
    kv_str("general.architecture", "nanbeige"),
    kv_u32("nanbeige.block_count", 22),
    kv_u32("nanbeige.attention.head_count", 48),
    kv_u32("nanbeige.attention.head_count_kv", 8),
    kv_u32("nanbeige.embedding_length", 3072),
    kv_u32("nanbeige.attention.key_length", 128),
    kv_u32("nanbeige.attention.value_length", 128),
]

INKLING_PATTERN = ([True] * 5 + [False]) * 4  # 24 个物理块：20 local + 4 full


def inkling_pairs(*, count=3, start=6, end=18):
    pairs = [
        kv_str("general.architecture", "inkling2_loop"),
        kv_u32("inkling2_loop.block_count", 24),
        kv_u32("inkling2_loop.attention.head_count", 24),
        kv_u32_array("inkling2_loop.attention.head_count_kv", [8] * 24),
        kv_u32("inkling2_loop.embedding_length", 2304),
        kv_u32("inkling2_loop.attention.key_length", 128),
        kv_u32("inkling2_loop.attention.value_length", 128),
        kv_u32("inkling2_loop.attention.key_length_swa", 128),
        kv_u32("inkling2_loop.attention.value_length_swa", 128),
        kv_u32("inkling2_loop.attention.sliding_window", 1024),
        kv_bool_array("inkling2_loop.attention.sliding_window_pattern", INKLING_PATTERN),
        kv_u32("inkling2_loop.loop.start", start),
        kv_u32("inkling2_loop.loop.end", end),
        kv_u32("inkling2_loop.loop.count", count),
    ]
    return pairs


class NanbeigeLoopTest(_MetaCase):
    def test_block_count_times_num_loops_is_the_effective_layer_count(self):
        meta = self.meta(NANBEIGE_PAIRS + [kv_u32("nanbeige.num_loops", 2)])
        self.assertEqual(meta["layers"], 44)
        self.assertEqual(layer_count(meta), 44)
        # llama.cpp b13721 实测: KV cache (512 cells, 44 layers, K f16 44 MiB + V 44 MiB)
        self.assertAlmostEqual(kv_cache_mb(meta, 512, "f16", "f16"), 88.0, places=3)
        self.assertAlmostEqual(kv_cache_mb(meta, 4096, "f16", "f16"), 704.0, places=3)

    def test_single_loop_keeps_the_physical_count(self):
        meta = self.meta(NANBEIGE_PAIRS + [kv_u32("nanbeige.num_loops", 1)])
        self.assertEqual(meta["layers"], 22)
        self.assertAlmostEqual(kv_cache_mb(meta, 512, "f16", "f16"), 44.0, places=3)

    def test_one_click_offload_can_reach_all_44_layers(self):
        meta = self.meta(NANBEIGE_PAIRS + [kv_u32("nanbeige.num_loops", 2)])
        layers = layer_count(meta)
        # 旧口径 22 层会在这里只返回 ngl=22；现在必须能推荐满层 44。
        off = pick_offload(4230.0, kv_cache_mb(meta, 4096, "f16", "f16"), layers, 0,
                           6000.0, 344.0, 0.0, True)
        self.assertEqual(off, {"ngl": 44, "nmoe": 0})
        notes = []
        _ctx, _per, kv_total, ngl, nmoe, _peak = _rec_offload(
            meta, 4230.0, layers, 0, 6000.0, 4096, 4096, 1, True,
            0.0, 0.0, 0.0, notes, "f16", "f16")
        self.assertEqual((ngl, nmoe), (44, 0))
        self.assertAlmostEqual(kv_total, 704.0, places=3)

    def test_absurd_loop_count_is_ignored_instead_of_allocating(self):
        meta = self.meta(NANBEIGE_PAIRS + [kv_u32("nanbeige.num_loops", 100000)])
        self.assertEqual(meta["layers"], 22)
        self.assertAlmostEqual(kv_cache_mb(meta, 512, "f16", "f16"), 44.0, places=3)

    def test_recommend_card_proposes_all_44_layers_when_they_fit(self):
        """一键调参入口（recommend_card）必须按 GGUF 的有效层数给满层 ngl。"""
        from unittest import mock

        from core import tuning

        self.meta(NANBEIGE_PAIRS + [kv_u32("nanbeige.num_loops", 2)])
        info = {"path": str(self.path), "label": "Nanbeige4.2-3B", "file": self.path.name,
                "size": 4_430_817_000, "weights_size": 4_430_817_000,
                "ngl": 22, "ctx": 4096, "ctk": "f16", "ctv": "f16", "quant": "Q8_0",
                "vision_ok": False, "max_tokens": 4096, "sampling": {}, "parallel": 1}
        hw = {"gpu_name": "RTX 5060", "vram_total_mb": 8151, "vram_used_mb": 0,
              "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
              "vram_free_mb": 6000, "ram_total_gb": 32, "ram_used_gb": 8,
              "ram_channels": 2, "ram_bw_gbs": 50.0, "cpu_threads": 16, "disk_free_gb": 100}
        answers = {"purposes": ["chat"], "quality": 60, "ctx_per": 4096, "sessions": 1,
                   "offload": True, "vision": False, "web": False, "kv": "f16"}
        cur = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
               "extra_args": ""}
        with mock.patch.object(tuning, "parse_conf",
                               return_value={"models": {"active": "base"}}), \
             mock.patch.object(tuning, "all_roles", return_value=["base"]), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            r = tuning.recommend_card({"model": "base", "answers": answers})
        self.assertEqual(r["gguf"]["layers"], 44)
        self.assertEqual(r["proposed"]["n_gpu_layers"], "44")


class InklingLoopTest(_MetaCase):
    def test_only_the_core_segment_is_repeated(self):
        meta = self.meta(inkling_pairs())
        # 24 physical blocks + extra visits of core [6,18) × (3-1) = 48
        self.assertEqual(meta["layers"], 48)
        self.assertEqual(layer_count(meta), 48)
        self.assertEqual(len(meta["sliding_window_pattern"]), 48)
        self.assertEqual(len(meta["heads_kv_layers"]), 48)

    def test_per_layer_arrays_follow_the_loop_visit_order(self):
        meta = self.meta(inkling_pairs())
        physical = INKLING_PATTERN
        expected = physical[:6] + physical[6:18] * 3 + physical[18:]
        self.assertEqual(meta["sliding_window_pattern"], expected)
        self.assertEqual(len(expected), 48)
        # 全注意力层在核心内是 11/17（2 个 × 3 遍 = 6），核心外是 5/23（2 个）→ 8。
        self.assertEqual(sum(1 for x in meta["sliding_window_pattern"] if not x), 8)

    def test_kv_cache_counts_every_loop_visit(self):
        meta = self.meta(inkling_pairs())
        # llama.cpp b13721 实测：512 cells f16 总 KV = 96 MiB（40 local 80 MiB + 8 full 16 MiB）
        self.assertAlmostEqual(kv_cache_mb(meta, 512, "f16", "f16"), 96.0, places=3)
        self.assertAlmostEqual(kv_cache_mb(meta, 4096, "f16", "f16"), 368.0, places=3)

    def test_one_click_offload_can_reach_all_48_layers(self):
        meta = self.meta(inkling_pairs())
        layers = layer_count(meta)
        off = pick_offload(10900.0, kv_cache_mb(meta, 4096, "f16", "f16"), layers,
                           128, 20000.0, 344.0, 0.0, True)
        self.assertEqual(off, {"ngl": 48, "nmoe": 0})

    def test_invalid_layout_does_not_expand(self):
        meta = self.meta(inkling_pairs(start=18, end=6))
        self.assertEqual(meta["layers"], 24)
        self.assertEqual(len(meta["sliding_window_pattern"]), 24)
        self.assertEqual(len(meta["heads_kv_layers"]), 24)

    def test_absurd_loop_count_is_ignored_instead_of_allocating(self):
        meta = self.meta(inkling_pairs(count=100000))
        self.assertEqual(meta["layers"], 24)
        self.assertEqual(len(meta["sliding_window_pattern"]), 24)


if __name__ == "__main__":
    unittest.main()
