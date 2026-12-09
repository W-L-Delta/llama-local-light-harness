# -*- coding: utf-8 -*-
"""内存通道探测 + 专家下 CPU 的 roofline 估算。

背景：用户的机器只插了一条内存（实测 Win32_PhysicalMemory 1 条 / 5600 MT/s /
44.8 GB/s），专家走内存时单通道就是瓶颈。双通道同参数应快接近一倍。
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import panelhwinfo  # noqa: E402
from core.panelhwinfo import memory_channels  # noqa: E402
from core.recommend import estimate_tps  # noqa: E402

ACTIVE_MB = 3e9 * 0.58 / (1024 * 1024)      # Qwen4 A3B 在 Q4 下的激活权重


class MemoryChannelTest(unittest.TestCase):
    """用固定夹具代替真实 WMI/dmidecode（审计 P2-15：测试不该 spawn 真实探测）。"""

    def setUp(self):
        self._old = dict(panelhwinfo._CH_CACHE)
        panelhwinfo._CH_CACHE.update({"at": 0, "data": None})
        self.addCleanup(self._restore)

    def _restore(self):
        panelhwinfo._CH_CACHE.clear()
        panelhwinfo._CH_CACHE.update(self._old)

    def test_windows_shape_and_bandwidth(self):
        rows = [{"Capacity": 8589934592, "Speed": 5600},
                {"Capacity": 8589934592, "Speed": 5600}]
        done = mock.Mock(returncode=0, stdout=json.dumps(rows))
        with mock.patch.object(panelhwinfo, "IS_WIN", True), \
             mock.patch.object(panelhwinfo.subprocess, "run", return_value=done) as run:
            ch = memory_channels(force=True)
        run.assert_called_once()
        self.assertEqual(ch["count"], 2)
        self.assertEqual(ch["speed_mts"], 5600)
        self.assertEqual(ch["bandwidth_gbs"], 89.6)
        self.assertEqual(ch["source"], "Win32_PhysicalMemory")

    def test_linux_dmidecode_parsed(self):
        text = "Size: 8 GB\nSpeed: 3200 MT/s\n\nSize: 8 GB\nSpeed: 3200 MT/s\n"
        done = mock.Mock(returncode=0, stdout=text)
        with mock.patch.object(panelhwinfo, "IS_WIN", False), \
             mock.patch.object(panelhwinfo.subprocess, "run", return_value=done):
            ch = memory_channels(force=True)
        self.assertEqual(ch["count"], 2)
        self.assertEqual(ch["source"], "dmidecode")
        self.assertEqual(ch["bandwidth_gbs"], 51.2)

    def test_probe_failure_is_unknown_not_zero_bandwidth(self):
        with mock.patch.object(panelhwinfo, "IS_WIN", True), \
             mock.patch.object(panelhwinfo.subprocess, "run", side_effect=OSError("no powershell")):
            ch = memory_channels(force=True)
        self.assertEqual(ch["count"], 0)
        self.assertEqual(ch["source"], "unknown")
        self.assertEqual(ch["bandwidth_gbs"], 0.0)

    def test_cache_hit_skips_probe(self):
        panelhwinfo._CH_CACHE.update({"at": 9e18, "data": {"count": 1, "speed_mts": 5600,
                                                           "bandwidth_gbs": 44.8,
                                                           "source": "cached"}})
        with mock.patch.object(panelhwinfo.subprocess, "run",
                               side_effect=AssertionError("缓存命中不该再探测")):
            ch = memory_channels(force=False)
        self.assertEqual(ch["source"], "cached")


class RooflineTest(unittest.TestCase):
    def _qwen4(self, bw):
        return estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 38,
                            active_mb=ACTIVE_MB, ram_bw_gbs=bw)[0]

    def test_single_channel_hits_measured_range(self):
        self.assertGreaterEqual(self._qwen4(38.4), 8)
        self.assertLessEqual(self._qwen4(38.4), 20)

    def test_dual_channel_is_much_faster(self):
        single, dual = self._qwen4(38.4), self._qwen4(76.8)
        self.assertGreater(dual, single * 1.7)

    def test_unknown_bandwidth_falls_back(self):
        tps, src = estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 38,
                                active_mb=ACTIVE_MB, ram_bw_gbs=0)
        self.assertIn("激活", src)
        self.assertGreater(tps, 0)


if __name__ == "__main__":
    unittest.main()
