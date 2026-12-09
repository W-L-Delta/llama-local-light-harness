# -*- coding: utf-8 -*-
"""常驻池的 PID 校验（审计 P1-1）：残留 PID 不能冒充实例。

旧实现只对 PID 文件做 int()，不校验存活/进程名，然后拿这个 PID 去查显存——
PID 被复用后会把浏览器/游戏的占用报成某个实例的，用户据此再塞模型就 OOM。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import proc_pool  # noqa: E402


class PoolPidTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pool-pid-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.panel_dir = self.tmp / "panel"
        self.panel_dir.mkdir()
        (self.tmp / "logs").mkdir()
        self.pid_file = self.tmp / "logs" / "llama-server-8081.pid"
        self.pid_file.write_text("999\n", encoding="utf-8")
        self.patches = [
            mock.patch.object(proc_pool, "PANEL_DIR", self.panel_dir),
            mock.patch.object(proc_pool, "pool_cfg", return_value={"enabled": True}),
            mock.patch.object(proc_pool, "pool_port_map", return_value={"base": 8081}),
            mock.patch.object(proc_pool, "build_models",
                              return_value={"base": {"path": "", "size": 0, "ctx": 4096,
                                                     "ngl": 0}}),
            mock.patch.object(proc_pool, "gpu_process_mem", return_value={999: 5123, 777: 900}),
            mock.patch.object(proc_pool, "estimate_vram_mb", return_value=100),
            mock.patch.object(proc_pool, "estimate_ram_mb", return_value=50),
            mock.patch.object(proc_pool, "vram_cache_measured", return_value={"vram": 0, "ram": 0}),
            mock.patch.object(proc_pool, "port_in_use", return_value=False),
            mock.patch.object(proc_pool, "port_owner_hint", return_value=""),
            mock.patch.object(proc_pool, "health", return_value=True),
            mock.patch.object(proc_pool, "pid_is_llama_server", return_value=True),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _info(self):
        return proc_pool.pool_instance_info({})["base"]

    def test_pid_accepted_when_running_and_real(self):
        info = self._info()
        self.assertTrue(info["running"])
        self.assertEqual(info["pid"], 999)
        self.assertEqual(info["vram_mb"], 5123)

    def test_stale_pid_is_zeroed(self):
        """PID 存活但不是 llama-server（如浏览器）→ 不能认。"""
        with mock.patch.object(proc_pool, "pid_is_llama_server", return_value=False):
            info = self._info()
        self.assertEqual(info["pid"], 0)
        self.assertEqual(info["vram_mb"], 0, "不能把别的进程显存算成实例占用")

    def test_not_running_has_no_pid_or_vram(self):
        with mock.patch.object(proc_pool, "health", return_value=False):
            info = self._info()
        self.assertFalse(info["running"])
        self.assertEqual(info["pid"], 0)
        self.assertEqual(info["vram_mb"], 0)

    def test_port_probe_runs_once_per_instance(self):
        """审计 P2-1：port_busy 与 port_owner 各探一次端口，白多一次 bind + netstat。"""
        with mock.patch.object(proc_pool, "health", return_value=False), \
             mock.patch.object(proc_pool, "port_in_use", return_value=True) as probe, \
             mock.patch.object(proc_pool, "port_owner_hint", return_value="chrome"):
            info = self._info()
        self.assertEqual(probe.call_count, 1)
        self.assertTrue(info["port_busy"])
        self.assertEqual(info["port_owner"], "chrome")


if __name__ == "__main__":
    unittest.main()
