# -*- coding: utf-8 -*-
"""systemd 探测与「不可用时回退启动脚本」的单元测试（L-01 / L-04）。

不起真 systemd：全部走打桩，所以 Windows / Ubuntu CI 都能跑。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import systemd as sd  # noqa: E402
from core import proc_server  # noqa: E402


class ConfigHomeTest(unittest.TestCase):
    """P2-28：个人级单元目录统一 ``${XDG_CONFIG_HOME:-$HOME/.config}``。

    安装脚本写进 XDG 目录、面板却只认 ~/.config 时，控制台会一直显示「单元未安装」，
    启停全部回退启动脚本（systemd 托管失效）。
    """

    def test_xdg_config_home_wins(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/tlh-xdg-test"}):
            path = sd.user_unit_path()
            home = sd.config_home()
        self.assertEqual(path, Path("/tmp/tlh-xdg-test/systemd/user/tlh-server.service"))
        self.assertEqual(home, Path("/tmp/tlh-xdg-test"))

    def test_falls_back_to_home_config(self):
        env = {k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            path = sd.user_unit_path()
        expected = Path.home() / ".config" / "systemd" / "user" / "tlh-server.service"
        self.assertEqual(path, expected)

    def test_empty_xdg_falls_back(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""}):
            path = sd.user_unit_path()
        expected = Path.home() / ".config" / "systemd" / "user" / "tlh-server.service"
        self.assertEqual(path, expected)


class DecideScopeTest(unittest.TestCase):
    def test_user_unit_file_wins(self):
        self.assertEqual(sd.decide_scope(True, False, False), "user")

    def test_user_enabled_wins(self):
        self.assertEqual(sd.decide_scope(False, True, True), "user")

    def test_fallback_to_system_only_with_sudo(self):
        self.assertEqual(sd.decide_scope(False, False, True), "system")

    def test_nothing_available(self):
        self.assertEqual(sd.decide_scope(False, False, False), "none")


class UnitStateTest(unittest.TestCase):
    def _state(self, shown: dict, scope: str = "user") -> dict:
        with mock.patch.object(sd, "systemd_scope", return_value=scope), \
             mock.patch.object(sd, "show", return_value=shown):
            return sd.unit_state()

    def test_loaded_unit_is_usable(self):
        st = self._state({"LoadState": "loaded", "UnitFileState": "enabled",
                          "ActiveState": "active", "MainPID": "1234"})
        self.assertTrue(st["usable"])
        self.assertEqual(st["main_pid"], 1234)

    def test_masked_unit_is_not_usable(self):
        st = self._state({"LoadState": "loaded", "UnitFileState": "masked",
                          "ActiveState": "inactive"})
        self.assertFalse(st["usable"])
        self.assertIn("mask", st["reason"])

    def test_missing_unit_is_not_usable(self):
        st = self._state({"LoadState": "not-found", "UnitFileState": ""})
        self.assertFalse(st["usable"])

    def test_no_scope_is_not_usable(self):
        with mock.patch.object(sd, "systemd_scope", return_value="none"):
            st = sd.unit_state()
        self.assertFalse(st["usable"])
        self.assertIn("systemd", st["reason"])

    def test_custom_unit_is_passed_to_show(self):
        with mock.patch.object(sd, "systemd_scope", return_value="user"), \
             mock.patch.object(sd, "show",
                               return_value={"LoadState": "loaded", "UnitFileState": "enabled",
                                             "ActiveState": "active"}) as show:
            st = sd.unit_state(unit=sd.KEEPALIVE_TIMER)
        show.assert_called_once_with("user", unit=sd.KEEPALIVE_TIMER)
        self.assertTrue(st["usable"])


class ControlFallbackTest(unittest.TestCase):
    def _cmd(self, action, state, has_launcher=True, scope="user"):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        scripts = Path(tmp)
        if has_launcher:
            (scripts / "start-llama.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        with mock.patch.object(proc_server, "SCRIPTS", scripts), \
             mock.patch.object(proc_server, "IS_WIN", False), \
             mock.patch.object(proc_server, "unit_state", return_value=state):
            return proc_server.control_cmd(action)

    def test_usable_unit_uses_systemctl(self):
        cmd = self._cmd("restart", {"usable": True, "scope": "user", "reason": ""})
        self.assertEqual(cmd, ["systemctl", "--user", "restart", "tlh-server"])

    def test_system_scope_uses_sudo(self):
        cmd = self._cmd("stop", {"usable": True, "scope": "system", "reason": ""})
        self.assertEqual(cmd, ["sudo", "-n", "systemctl", "stop", "tlh-server"])

    def test_masked_unit_falls_back_to_launcher(self):
        cmd = self._cmd("restart", {"usable": False, "scope": "user", "reason": "被 mask"})
        self.assertEqual(cmd[0], "bash")
        self.assertTrue(cmd[1].endswith("start-llama.sh"))
        self.assertIn("--restart", cmd)

    def test_stop_and_start_fallbacks(self):
        state = {"usable": False, "scope": "user", "reason": "not-found"}
        self.assertIn("--stop", self._cmd("stop", state))
        self.assertIn("--ensure", self._cmd("start", state))

    def test_no_launcher_still_returns_systemctl(self):
        cmd = self._cmd("stop", {"usable": False, "scope": "user", "reason": "x"},
                        has_launcher=False)
        self.assertEqual(cmd, ["systemctl", "--user", "stop", "tlh-server"])


class MonotonicTest(unittest.TestCase):
    def test_uptime_seconds(self):
        self.assertEqual(sd.monotonic_uptime(1_000_000, 5_000_000), 4)
        self.assertEqual(sd.monotonic_uptime(0, 5_000_000), 0)
        self.assertEqual(sd.monotonic_uptime(9_000_000, 5_000_000), 0)


@unittest.skipUnless((ROOT / "scripts" / "tlh-server.service").exists(),
                     "main 分支没有 Linux 单元模板")
class UnitTemplateTest(unittest.TestCase):
    """L-09：WorkingDirectory 带引号会被 systemd 判成「路径不是绝对路径」。

    现场 `systemd-analyze verify` 实测：`WorkingDirectory="%h/llama-local-light-harness"`
    → `path is not absolute: "/home/.../llama-local-light-harness"` + `bad unit file setting`，
    单元根本起不来。Environment= / ExecStart= 的引号是 systemd 支持的，别一起删。
    """

    def setUp(self):
        self.text = (ROOT / "scripts" / "tlh-server.service").read_text(encoding="utf-8")

    def test_working_directory_not_quoted(self):
        self.assertNotIn('WorkingDirectory="', self.text)
        self.assertIn("WorkingDirectory=%h/llama-local-light-harness", self.text)

    def test_environment_and_execstart_keep_quotes(self):
        self.assertIn('Environment="LD_LIBRARY_PATH=', self.text)
        self.assertIn('ExecStart=/usr/bin/env bash "%h/llama-local-light-harness', self.text)

    def test_keepalive_is_a_separate_timer(self):
        self.assertNotIn("Restart=on-failure", self.text)
        self.assertNotIn("WantedBy=", self.text)
        timer = (ROOT / "scripts" / "tlh-keepalive.timer").read_text(encoding="utf-8")
        service = (ROOT / "scripts" / "tlh-keepalive.service").read_text(encoding="utf-8")
        self.assertIn("Unit=tlh-keepalive.service", timer)
        self.assertIn("OnUnitInactiveSec=180s", timer)
        self.assertIn("WantedBy=timers.target", timer)
        self.assertIn("start-llama.sh\" --ensure", service)
        self.assertIn("Type=oneshot", service)


if __name__ == "__main__":
    unittest.main()
