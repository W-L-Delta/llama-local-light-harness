# -*- coding: utf-8 -*-
"""速度估算：MoE 要按「激活权重」算，而且**没上卡的部分要走内存带宽**。

实测：Qwen4 35B A3B（Q4，41 层，256 专家，ngl=40 + --n-cpu-moe 37）在这台
5060 Laptop 上最高 20.9 tok/s、稳态 ~19 tok/s。旧公式给了 170+：
* 只给 active_mb 就按全 GPU 带宽算，ngl=7/41、nmoe=0 也算成满速；
* 激活权重只按 8/256 折（1.0 GB），漏掉共享专家/注意力（A3B ≈ 1.7 GB）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.recommend import active_weights_mb, estimate_tps  # noqa: E402


class EstimateTpsTest(unittest.TestCase):
    def test_moe_uses_active_weights(self):
        # 激活权重 1.7 GB、专家下 CPU → 应落在实测区间附近，而不是 2.7
        tps, src = estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 39, active_mb=1700)
        self.assertGreaterEqual(tps, 8)
        self.assertLessEqual(tps, 25)
        self.assertIn("激活", src)

    def test_moe_active_all_on_gpu(self):
        tps, _ = estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 0, active_mb=1700)
        self.assertGreater(tps, 30)

    def test_partial_offload_is_not_full_gpu_speed(self):
        # ngl=7/41、nmoe=0：大部分层在 CPU，不能按满速算（旧 bug 给 170+）
        tps, src = estimate_tps(33555, "RTX 5060 Laptop", 7, 41, 0,
                                active_mb=1700, ram_bw_gbs=44.8)
        self.assertLess(tps, 40, f"部分上卡仍估成 {tps} tok/s")
        self.assertIn("部分层上卡", src)

    def test_missing_ram_bandwidth_stays_conservative(self):
        # 没有内存通道数据时不能退回「全 GPU 带宽」
        tps, src = estimate_tps(33555, "RTX 5060 Laptop", 40, 41, 37, active_mb=1700)
        self.assertLess(tps, 30, f"未知内存带宽仍估成 {tps} tok/s")
        self.assertIn("默认 40", src)

    def test_dense_falls_back_to_old_formula(self):
        tps, src = estimate_tps(5000, "RTX 5060 Laptop", 32, 32, 0)
        self.assertGreater(tps, 40)
        self.assertIn("带宽", src)

    def test_zero_active_uses_dense_path(self):
        a, _ = estimate_tps(5000, "RTX 5060 Laptop", 32, 32, 0, active_mb=0)
        b, _ = estimate_tps(5000, "RTX 5060 Laptop", 32, 32, 0)
        self.assertEqual(a, b)


    def test_unknown_gpu_marks_default_bandwidth(self):
        _, src = estimate_tps(5000, "Some Mystery GPU", 32, 32, 0)
        self.assertIn("默认值", src)

    def test_known_gpu_uses_bandwidth_table(self):
        """4090（≈1008 GB/s）不能和 5060 一样按 300 算（审计 P1-14）。"""
        tps_4090, src = estimate_tps(5000, "NVIDIA GeForce RTX 4090", 32, 32, 0)
        tps_5060, _ = estimate_tps(5000, "RTX 5060 Laptop", 32, 32, 0)
        self.assertIn("查表", src)
        self.assertGreater(tps_4090, tps_5060 * 2, f"4090={tps_4090} 5060={tps_5060}")
        self.assertGreater(tps_4090, 100)

    def test_laptop_variant_matches_before_desktop(self):
        laptop, _ = estimate_tps(5000, "RTX 4090 Laptop GPU", 32, 32, 0)
        desktop, _ = estimate_tps(5000, "RTX 4090", 32, 32, 0)
        self.assertLess(laptop, desktop, "笔记本型号带宽更低，不能被桌面值覆盖")


class ActiveWeightsTest(unittest.TestCase):
    def test_name_a3b_beats_expert_ratio(self):
        # 32.77 GB × 8/256 ≈ 1.0 GB，但 A3B 实际约 3B 参数（Q4 ≈ 1.7 GB）
        mb = active_weights_mb(32770, 256, 8, "Qwen4-35B-A3B Q4_K", "Q4_K_M")
        self.assertGreater(mb, 1500, f"激活权重偏小：{mb}")
        self.assertLess(mb, 2100)

    def test_dense_has_no_active_weights(self):
        self.assertEqual(active_weights_mb(5000, 0, 0, "Llama-7B", "Q4_K_M"), 0)


class GgufMetaTest(unittest.TestCase):
    def test_reader_accepts_expert_used_count(self):
        src = (ROOT / "panel" / "core" / "gguf.py").read_text(encoding="utf-8")
        self.assertIn(".expert_used_count", src)
        # 不能把两个后缀塞进同一个 endswith 的位置参数里
        self.assertNotIn('endswith(".expert_count", ".expert_used_count")', src)


if __name__ == "__main__":
    unittest.main()
