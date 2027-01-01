# -*- coding: utf-8 -*-
"""GPT-OSS（混合 SWA + 32 专家）KV/计算缓冲/草稿头预算与一键推荐回归。

实测（llama.cpp b13847，RTX 5060 Laptop 8GB，ctx=131072、q8_0/q8_0、ub=512）：
- 24 层里 12 层 SWA + 12 层 full：KV 1632 + 9.56 = 1641.56 MiB，旧算法按 24 层 full
  算成 3264 MiB；
- CUDA0 compute buffer 428.85 MiB（旧通用公式 1088 MiB）；
- Eagle3 草稿头：GPU 权重 525.80 + draft KV 256 + 额外 compute 368.67 ≈ 1150 MiB，
  旧算法按 1.72GB 整文件计 1643 MiB；
- 推荐从 n_cpu_moe=19（实测 19.9 tps）修正到 14（实测 24.3 tps），开草稿时 23→17。
"""
import unittest
from pathlib import Path
import sys
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuning  # noqa: E402
from core.recommend import compute_buffer_mb, kv_cache_mb, mtp_mb  # noqa: E402

MIB = 1024 * 1024
META = {
    "arch": "gpt-oss", "layers": 24, "heads": 64, "heads_kv": 8, "embd": 2880,
    "key_len": 64, "value_len": 64, "experts": 32, "experts_used": 4,
    "sliding_window": 128, "sliding_window_pattern": [], "ctx_train": 131072,
    "expert_shared_count": 0, "draft_block_size": 0,
}
HW = {
    "gpu_name": "NVIDIA GeForce RTX 5060 Laptop GPU", "vram_total_mb": 8151,
    "vram_used_mb": 47, "vram_others_mb": 0, "vram_foreign_mb": 0,
    "vram_foreign_procs": [], "vram_free_mb": 7751, "ram_total_gb": 31.2,
    "ram_used_gb": 8.8, "ram_channels": 2, "ram_bw_gbs": 0.0,
    "cpu_threads": 32, "disk_free_gb": 100,
}
ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 131072, "sessions": 1,
           "offload": True, "vision": False, "web": False}
CUR = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
       "extra_args": "", "cpu_moe": False, "n_cpu_moe": 24}


def _info(mtp=False):
    return {
        "path": "", "label": "gpt-oss-20b", "file": "gpt-oss-20b-MXFP4.gguf",
        "quant": "", "ngl": 24, "ctx": 131072, "ctk": "q8_0", "ctv": "q8_0",
        "vision_ok": False, "max_tokens": 4096, "sampling": {},
        "size": 11549 * MIB, "weights_size": 11549 * MIB,
        "mmproj_size": 0, "mtp_size": (1643 * MIB if mtp else 0),
        "mtp": bool(mtp), "draft_type": "eagle3" if mtp else "mtp",
        "draft_block_size": 0, "engram_present": False, "engram_size": 0,
        "engram_mode": "", "engram_path": "", "moe_cache_mib": 0,
        "moe_cache_cpu_share": "", "n_cpu_moe": 24, "cpu_moe": False,
    }


def _rec(mtp=False, hw=None, **over):
    answers = dict(ANSWERS, **over)
    with mock.patch.object(tuning, "parse_conf", return_value={}), \
         mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
         mock.patch.object(tuning, "build_models", return_value={"base": _info(mtp)}), \
         mock.patch.object(tuning, "gguf_meta", return_value=META), \
         mock.patch.object(tuning, "card_settings", return_value=CUR), \
         mock.patch.object(tuning, "hardware_snapshot", return_value=hw or HW), \
         mock.patch.object(tuning, "load_bench", return_value={}):
        return tuning.recommend_card({"model": "base", "answers": answers})


class GptOssEstimateTest(unittest.TestCase):
    def test_kv_cache_is_half_full_half_swa(self):
        self.assertAlmostEqual(
            kv_cache_mb(META, 131072, "q8_0", "q8_0", 512), 1641.5625, places=2)
        # 同样元数据若不是 gpt-oss 仍按全层 KV 估算，确认特判没有误伤其它架构
        full = dict(META, arch="other", sliding_window=0)
        self.assertAlmostEqual(
            kv_cache_mb(full, 131072, "q8_0", "q8_0", 512), 3264.0, places=1)

    def test_compute_buffer_uses_gptoss_calibration(self):
        self.assertEqual(compute_buffer_mb(131072, META), 512.0)
        self.assertEqual(compute_buffer_mb(131072, {"arch": "other"}), 1088.0)
        self.assertEqual(compute_buffer_mb(131072), 1088.0)

    def test_eagle3_draft_gpu_footprint_not_whole_file(self):
        info = {"mtp": True, "mtp_size": 1643 * MIB, "draft_type": "eagle3"}
        self.assertAlmostEqual(mtp_mb(info, META, 131072), 1150.47, places=1)
        self.assertAlmostEqual(mtp_mb(info), 1643.0, places=1)
        self.assertEqual(mtp_mb({"mtp": True, "mtp_size": 1643 * MIB,
                                 "draft_type": "dspark"}, META, 131072), 1643.0)


class GptOssRecommendTest(unittest.TestCase):
    def test_no_draft_recommends_measured_fastest_n_cpu_moe_14(self):
        res = _rec(False)
        self.assertEqual(res["proposed"]["n_cpu_moe"], "14")
        self.assertEqual(res["budget"]["kv_mb"], 1642)
        self.assertEqual(res["budget"]["buffer_mb"], 512)
        self.assertEqual(res["budget"]["mtp_mb"], 0)
        self.assertTrue(res["budget"]["fits"])

    def test_draft_enabled_counts_measured_footprint_and_picks_17(self):
        res = _rec(True)
        self.assertEqual(res["proposed"]["n_cpu_moe"], "17")
        self.assertEqual(res["budget"]["mtp_mb"], 1150)
        self.assertEqual(res["budget"]["peak_mb"], 7491)
        self.assertLess(res["estimate"]["tps"], 15.0)
        self.assertIn("GPT-OSS + Eagle3", res["estimate"]["tps_src"])
        self.assertTrue(any("Eagle3" in n and "1150" in n for n in res["notes"]),
                        res["notes"])
        self.assertTrue(any("比关闭更慢" in n for n in res["notes"]), res["notes"])
        self.assertTrue(res["budget"]["fits"])

    def test_context_over_native_is_kept_with_warning_note(self):
        hw = dict(HW, vram_total_mb=24576, vram_free_mb=24000)
        res = _rec(False, hw=hw, ctx_per=262144)
        self.assertEqual(res["proposed"]["ctx_size"], "262144")
        self.assertTrue(any("超过模型原生上下文" in n for n in res["notes"]), res["notes"])


if __name__ == "__main__":
    unittest.main()
