# -*- coding: utf-8 -*-
"""L-03：systemd 前台启动时，面板也要能拿到 PID / uptime。

进程本身在 systemd 下由 start-llama.sh --foreground 拉起，以前它直接 exec、
不写 PID 文件，于是面板一直显示 PID=0、uptime=0。现在两种来源都认：
PID 文件优先，没有就问单元。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from core import proc_panel  # noqa: E402


class ResolvePidTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.pid_file = self.tmp / "llama-server.pid"

    def test_pid_file_wins(self):
        self.pid_file.write_text("4242\n", encoding="utf-8")
        with mock.patch.object(ctl, "PID_FILE", self.pid_file), \
             mock.patch.object(ctl, "_pid_looks_like_server", return_value=True), \
             mock.patch.object(ctl, "unit_state") as unit:
            pid, uptime = ctl.resolve_pid_uptime()
        self.assertEqual(pid, 4242)
        self.assertLess(abs(uptime), 5)   # 刚写的文件，不能用「>= 0」这种恒真断言
        unit.assert_not_called()

    def test_falls_back_to_systemd_main_pid(self):
        state = {"active": "active", "main_pid": 999, "since_monotonic": 1_000_000}
        with mock.patch.object(ctl, "PID_FILE", self.pid_file), \
             mock.patch.object(ctl, "IS_WIN", False), \
             mock.patch.object(ctl, "unit_state", return_value=state), \
             mock.patch.object(ctl, "monotonic_uptime", return_value=17):
            pid, uptime = ctl.resolve_pid_uptime()
        self.assertEqual((pid, uptime), (999, 17))

    def test_inactive_unit_gives_zero(self):
        with mock.patch.object(ctl, "PID_FILE", self.pid_file), \
             mock.patch.object(ctl, "IS_WIN", False), \
             mock.patch.object(ctl, "unit_state", return_value={"active": "inactive", "main_pid": 0}):
            self.assertEqual(ctl.resolve_pid_uptime(), (0, 0))

    def test_windows_never_calls_systemd(self):
        with mock.patch.object(ctl, "PID_FILE", self.pid_file), \
             mock.patch.object(ctl, "IS_WIN", True), \
             mock.patch.object(ctl, "unit_state") as unit:
            self.assertEqual(ctl.resolve_pid_uptime(), (0, 0))
        unit.assert_not_called()

    def test_stale_or_garbage_file_is_ignored(self):
        self.pid_file.write_text("not-a-pid\n", encoding="utf-8")
        with mock.patch.object(ctl, "PID_FILE", self.pid_file), \
             mock.patch.object(ctl, "IS_WIN", True):
            self.assertEqual(ctl.resolve_pid_uptime(), (0, 0))

    def test_uptime_counts_from_file_mtime(self):
        self.pid_file.write_text("1\n", encoding="utf-8")
        with mock.patch.object(ctl, "PID_FILE", self.pid_file), \
             mock.patch.object(ctl, "_pid_looks_like_server", return_value=True), \
             mock.patch.object(ctl, "IS_WIN", True):
            pid, uptime = ctl.resolve_pid_uptime()
        self.assertEqual(pid, 1)
        self.assertLess(abs(uptime), 5)   # 刚写的文件，uptime 应该接近 0

    def test_dead_pid_file_falls_back_to_unit(self):
        """PID 文件还在、进程已死：不能把死号当服务（现场 PID=10979 的成因）。"""
        self.pid_file.write_text("10979\n", encoding="utf-8")
        state = {"active": "active", "main_pid": 6581, "since_monotonic": 2_000_000}
        with mock.patch.object(ctl, "PID_FILE", self.pid_file), \
             mock.patch.object(ctl, "_pid_looks_like_server", return_value=False), \
             mock.patch.object(ctl, "IS_WIN", False), \
             mock.patch.object(ctl, "unit_state", return_value=state), \
             mock.patch.object(ctl, "monotonic_uptime", return_value=42):
            self.assertEqual(ctl.resolve_pid_uptime(), (6581, 42))

    def test_reused_pid_by_other_process_is_rejected(self):
        # PID 校验的实现只剩 core.proc_panel 一份，patch 必须打在那里（ctl 只是转发）
        with mock.patch.object(proc_panel, "pid_alive", return_value=True), \
             mock.patch.object(proc_panel, "IS_WIN", False), \
             mock.patch.object(proc_panel, "_read_comm", return_value="bash"):
            self.assertFalse(ctl._pid_looks_like_server(10979))

    def test_llama_server_comm_is_accepted(self):
        with mock.patch.object(proc_panel, "pid_alive", return_value=True), \
             mock.patch.object(proc_panel, "IS_WIN", False), \
             mock.patch.object(proc_panel, "_read_comm", return_value="llama-server"):
            self.assertTrue(ctl._pid_looks_like_server(6581))


if __name__ == "__main__":
    unittest.main()
