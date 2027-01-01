# -*- coding: utf-8 -*-
"""一键推荐纯计算的单元测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core.recommend import (  # noqa: E402
    compute_buffer_mb, estimate_tps, gpu_bandwidth, gpu_share, kv_cache_mb,
    moe_ram_budget, mtp_mb, need_mb, params_b, pick_offload, quality_tier,
)

META = {"layers": 32, "heads": 32, "heads_kv": 8, "embd": 4096}
# GLM-4.7-Flash（deepseek2 / MLA）：47 层、1 个 KV 头、K 为 576 维压缩 latent+rope
META_MLA = {"layers": 47, "heads": 20, "heads_kv": 1, "embd": 2048,
            "key_len": 576, "value_len": 512, "kv_lora_rank": 512}


class KvCacheTest(unittest.TestCase):
    def test_q8_q8(self):
        # 8 KV 头 × (4096/32) 头维 × (1.0625 + 1.0625) = 2176 B/token
        # 8192 ctx × 32 层 × 2176 / 1 MiB = 544 MiB
        self.assertAlmostEqual(kv_cache_mb(META, 8192, "q8_0", "q8_0"), 544.0, places=1)

    def test_fallback_without_meta(self):
        # 0.45 是 f16 K+V 基线；量化 KV 必须按 KV_BYTES[ctk]/2 缩放（2026-12-19 审计）。
        base = 0.45 * 2 * 32
        self.assertAlmostEqual(kv_cache_mb({}, 2048, "f16", "f16"), base, places=1)
        self.assertAlmostEqual(kv_cache_mb({}, 2048, "q8_0", "q8_0"),
                               base * 1.0625 / 2, places=1)
        self.assertAlmostEqual(kv_cache_mb({}, 2048, "q4_0", "q4_0"),
                               base * 0.5625 / 2, places=1)

    def test_buffer_scales_with_ctx(self):
        self.assertAlmostEqual(compute_buffer_mb(32768), 320.0 + 32 * 6.0, places=1)

    def test_mla_cache_has_no_separate_v_cache(self):
        """llama.cpp b13847 实测：512 cells f16 26.44 MiB，q8_0@32768 898.88 MiB。

        旧公式把 value_length(512) 也算进去、KV 高估近 2 倍，把 GLM-4.7-Flash
        的推荐从全层+专家卸载误算成只能 ngl=13。
        """
        self.assertAlmostEqual(kv_cache_mb(META_MLA, 512, "f16", "f16"), 26.4375, places=2)
        self.assertAlmostEqual(kv_cache_mb(META_MLA, 32768, "q8_0", "q8_0"), 898.875, places=2)
        # 同一模型若没有 MLA 标记（普通注意力），V 要另算一份，KV 明显更大
        plain = dict(META_MLA, kv_lora_rank=0)
        self.assertGreater(kv_cache_mb(plain, 32768, "q8_0", "q8_0"), 1600.0)
        self.assertEqual(kv_cache_mb(META_MLA, 32768, "q8_0", "q8_0"),
                         kv_cache_mb(META_MLA, 32768, "q8_0", "q4_0"),
                         "MLA 的 V cache 为 0，ctv 不应影响结果")


class RecBudgetKvShareTest(unittest.TestCase):
    def test_kv_gpu_share_is_separate_from_weight_share(self):
        """--n-cpu-moe 时权重 GPU 份额变小，但注意力层 KV 仍全在显存。"""
        from core.tuning_recommend import _rec_budget
        hw = {"vram_total_mb": 8192, "vram_others_mb": 500}
        split = {"engram_mb": 0, "mode": "none", "gpu_mb": 0.0, "ram_mb": 0.0,
                 "note": "", "vram_warning": False}
        b = _rec_budget(hw, 7000, 17293, split, 0.18, 3596, 131072, 0, 0,
                        7737, True, True, buffer_mb=600, kv_share=1.0)
        self.assertEqual(b["weights_gpu_mb"], round(17293 * 0.18))
        self.assertEqual(b["kv_gpu_mb"], 3596)
        self.assertEqual(b["kv_gpu_mb"], b["kv_mb"])
        # 不传 kv_share 时保持旧的权重份额口径（兼容调用与旧测试）
        old = _rec_budget(hw, 7000, 17293, split, 0.18, 3596, 131072, 0, 0,
                          7737, True, True, buffer_mb=600)
        self.assertEqual(old["kv_gpu_mb"], round(3596 * 0.18))


class OffloadTest(unittest.TestCase):
    def test_gpu_share(self):
        self.assertEqual(gpu_share(32, 32), 1.0)
        self.assertEqual(gpu_share(16, 32), 0.5)
        self.assertAlmostEqual(gpu_share(32, 32, nmoe=16, experts=32), 0.55, places=3)
        self.assertAlmostEqual(gpu_share(1, 32), 0.03125, places=5)

    def test_need_is_monotonic(self):
        base = need_mb(5000, 500, 0, 32, buffer_mb=400)
        full = need_mb(5000, 500, 32, 32, buffer_mb=400)
        self.assertLess(base, full)

    def test_pick_full_fit(self):
        cfg = pick_offload(5000, 500, 32, 0, 99999, 400, 0, True)
        self.assertEqual(cfg, {"ngl": 32, "nmoe": 0})

    def test_pick_partial(self):
        # 只够一半左右：权重 5000 + KV 500，预算 3200 → 约 16 层
        avail = 5000 * 0.5 + 500 * 0.5 + 400
        cfg = pick_offload(5000, 500, 32, 0, avail, 400, 0, True)
        self.assertEqual(cfg["nmoe"], 0)
        self.assertEqual(cfg["ngl"], 16)

    def test_pick_none(self):
        self.assertIsNone(pick_offload(5000, 500, 32, 0, 100, 400, 0, True))

    def test_moe_kv_is_not_discounted(self):
        """KV 不跟权重 share 一起折（审计 P1-2）：专家下 CPU 时注意力层仍在 GPU。"""
        full = need_mb(1000, 500, 32, 32, nmoe=16, experts=32)
        no_kv = need_mb(1000, 0, 32, 32, nmoe=16, experts=32)
        self.assertAlmostEqual(full - no_kv, 500.0, places=6)

    def test_partial_offload_kv_scales_with_layers(self):
        """普通模型部分上卡：只有上卡的层把 KV 放显存。"""
        half = need_mb(1000, 500, 16, 32)
        no_kv = need_mb(1000, 0, 16, 32)
        self.assertAlmostEqual(half - no_kv, 250.0, places=6)

    def test_moe_prefers_nmoe(self):
        # 预算够「权重 55% + 全额 KV + buffer」：KV 不再被打折，nmoe 要靠显存优先
        # 选最小可行值（旧实现会直接选 32 = 专家全放内存，留下显存空着）。
        avail = 5000 * 0.55 + 500 + 400 + 1
        cfg = pick_offload(5000, 500, 32, 32, avail, 400, 0, True)
        self.assertEqual(cfg["ngl"], 32)
        self.assertEqual(cfg["nmoe"], 16, "Strata 式：显存先放尽可能多的专家层")

    def test_moe_partial_ram_budget_subtracts_used_and_default_reserve(self):
        # share .55 → CPU 专家 45%；32GB 内存已用 8GB、默认预留 3GB → 21GB
        b = moe_ram_budget(30000, 0.55, 32, ram_used_gb=8)
        self.assertEqual(b["experts_ram_mb"], 13500.0)
        self.assertEqual(b["ram_total_mb"], 32 * 1024)
        self.assertEqual(b["ram_used_mb"], 8 * 1024)
        self.assertEqual(b["ram_reserve_mb"], 3 * 1024)
        self.assertEqual(b["ram_room_mb"], 21 * 1024)
        self.assertTrue(b["ram_fits"])
        self.assertEqual(b["ram_spill_mb"], 0.0)

    def test_moe_ram_budget_accepts_user_reserve(self):
        b = moe_ram_budget(30000, 0.55, 32, ram_used_gb=8, system_room_gb=10)
        self.assertEqual(b["ram_used_mb"], 8 * 1024)
        self.assertEqual(b["ram_reserve_mb"], 10 * 1024)
        self.assertEqual(b["ram_room_mb"], 14 * 1024)

    def test_moe_ram_budget_reports_spill(self):
        b = moe_ram_budget(30000, 0.1, 16)
        self.assertEqual(b["ram_room_mb"], 13 * 1024)
        self.assertFalse(b["ram_fits"])
        self.assertAlmostEqual(b["ram_spill_mb"], 27000 - 13 * 1024, places=1)

    def test_moe_must_fit_does_not_put_experts_in_ram(self):
        """allow_offload=False（必须全上显存）时不能返回 ngl=layers + nmoe=layers 的假 fits。"""
        avail = 5000 * 0.1 + 500 + 400 + 1
        cfg = pick_offload(5000, 500, 32, 32, avail, 400, 0, False)
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg["nmoe"], 0, "不允许溢出时专家也不能放内存")
        self.assertLess(cfg["ngl"], 32, "整模型装不下时不能显示全部层在 GPU 的 fits")

    def test_moe_full_fit_keeps_experts_on_gpu(self):
        """装得下就全上卡：不要无谓地把专家挪到内存（大显存机器更快）。"""
        cfg = pick_offload(5000, 500, 32, 32, 99999, 400, 0, False)
        self.assertEqual(cfg, {"ngl": 32, "nmoe": 0})

    def test_gemma4_like_moe_fills_vram_with_swa_cache(self):
        """用真实 Gemma4 形态的 SWA KV 后，30 层注意力全上 GPU，只下放部分专家。"""
        meta = dict(layers=30, heads=16, embd=2816, heads_kv=8, key_len=512,
                    value_len=512, key_len_swa=256, value_len_swa=256,
                    sliding_window=1024,
                    sliding_window_pattern=([True] * 5 + [False]) * 5)
        kv = kv_cache_mb(meta, 32768, "q4_0", "q4_0")
        cfg = pick_offload(16018, kv, 30, 128, 7000, 512, 0, True, draft_mb=855)
        self.assertEqual(cfg["ngl"], 30)
        self.assertGreater(cfg["nmoe"], 0)
        self.assertLess(cfg["nmoe"], 30)

    def test_draft_mb_is_reserved_on_top(self):
        base = need_mb(5000, 500, 32, 32, buffer_mb=400)
        with_draft = need_mb(5000, 500, 32, 32, buffer_mb=400, draft_mb=1500)
        self.assertAlmostEqual(with_draft - base, 1500.0, places=6)

    def test_pick_offload_reserves_the_draft_model(self):
        avail = 5000 * 0.5 + 500 * 0.5 + 400
        base = pick_offload(5000, 500, 32, 0, avail, 400, 0, True)
        with_draft = pick_offload(5000, 500, 32, 0, avail, 400, 0, True, draft_mb=1500)
        self.assertEqual(base["ngl"], 16)
        self.assertIsNotNone(with_draft)
        self.assertLess(with_draft["ngl"], base["ngl"])

    def test_mtp_mb_reads_toggle_and_size_only(self):
        mib = 1024 * 1024
        self.assertEqual(mtp_mb({"mtp": True, "mtp_size": 1024 * mib}), 1024.0)
        self.assertEqual(mtp_mb({"mtp": False, "mtp_size": 1024 * mib}), 0.0)
        self.assertEqual(mtp_mb({"mtp": True, "mtp_size": 0}), 0.0)
        self.assertEqual(mtp_mb({}), 0.0)


class EstimateTest(unittest.TestCase):
    def test_tps_full_offload(self):
        bw, bw_src = gpu_bandwidth("RTX 4090")
        self.assertEqual(bw, 1008, "4090 不能再按默认 300 估（审计 P1-14）")
        tps, src = estimate_tps(5120, "RTX 4090", 32, 32, 0)
        self.assertEqual(tps, round(bw / 5 * 0.85, 1))
        self.assertTrue(src.startswith("按带宽粗估"))
        self.assertIn(bw_src, src)

    def test_tps_moe_penalty(self):
        bw, _ = gpu_bandwidth("RTX 4090")
        tps, src = estimate_tps(5120, "RTX 4090", 32, 32, 8)
        # 全上卡 eff=0.85（先四舍五入到 0.1），专家下 CPU 再乘 0.55
        expected = round(round(bw / 5 * 0.85, 1) * 0.55, 1)
        self.assertAlmostEqual(tps, expected, places=1)
        self.assertIn("专家下 CPU", src)

    def test_params_and_tier(self):
        pb = params_b(5000, "Q4_K_M")
        self.assertAlmostEqual(pb, 5000 * 1024 * 1024 / (0.58 * 1e9), places=2)
        self.assertEqual(quality_tier(pb), "中")
        self.assertEqual(quality_tier(35), "高")
        self.assertEqual(quality_tier(12), "中高")
        self.assertEqual(quality_tier(5), "中")
        self.assertEqual(quality_tier(1), "低")
        self.assertEqual(quality_tier(0), "未知")


if __name__ == "__main__":
    unittest.main()
