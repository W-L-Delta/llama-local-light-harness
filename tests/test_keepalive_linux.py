# -*- coding: utf-8 -*-
"""Linux 的「保活」= 独立的 systemd user timer tlh-keepalive.timer。

timer 每 3 分钟调 start-llama.sh --ensure；服务本身不自动重启。
面板开关现在可操作：只 enable/disable timer，不改服务单元。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import proc_server as ps  # noqa: E402

RENDER = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")


class _Done:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class KeepaliveLinuxStateTest(unittest.TestCase):
    def setUp(self):
        self._old_cache = ps._KA_CACHE
        ps._KA_CACHE = {"data": None, "at": 0.0, "busy": False}
        self.addCleanup(self._restore)

    def _restore(self):
        ps._KA_CACHE = self._old_cache

    def test_no_scope(self):
        with mock.patch.object(ps, "systemd_scope", return_value="none"):
            st = ps.keepalive_state_linux()
        self.assertFalse(st["exists"])
        self.assertEqual(st["state"], "none")

    def test_timer_not_installed(self):
        with mock.patch.object(ps, "systemd_scope", return_value="user"), \
             mock.patch.object(ps, "unit_state",
                               return_value={"load": "not-found", "file_state": "",
                                             "active": "inactive", "scope": "user"}):
            st = ps.keepalive_state_linux()
        self.assertFalse(st["exists"])
        self.assertEqual(st["state"], "not-installed")
        self.assertIn("tlh-keepalive.timer", st["error"])

    def test_timer_enabled_and_active_is_reported(self):
        calls = []

        def fake_run(cmd, **_kw):
            calls.append(cmd)
            return _Done(stdout=(b"enabled\n" if "is-enabled" in cmd else b"active\n"))

        with mock.patch.object(ps, "systemd_scope", return_value="user"), \
             mock.patch.object(ps, "unit_state",
                               return_value={"load": "loaded", "file_state": "enabled",
                                             "active": "active", "scope": "user"}) as us, \
             mock.patch.object(ps.subprocess, "run", side_effect=fake_run):
            st = ps.keepalive_state_linux()
        us.assert_called_once_with(unit="tlh-keepalive.timer")
        self.assertTrue(st["exists"])
        self.assertTrue(st["enabled"])
        self.assertEqual(st["state"], "active")
        self.assertEqual(st["scope"], "user")
        self.assertTrue(all("tlh-keepalive.timer" in c for c in calls))

    def test_timer_disabled_is_reported_as_off(self):
        def fake_run(cmd, **_kw):
            return _Done(stdout=(b"disabled\n" if "is-enabled" in cmd else b"inactive\n"))

        with mock.patch.object(ps, "systemd_scope", return_value="user"), \
             mock.patch.object(ps, "unit_state",
                               return_value={"load": "loaded", "file_state": "disabled",
                                             "active": "inactive", "scope": "user"}), \
             mock.patch.object(ps.subprocess, "run", side_effect=fake_run):
            st = ps.keepalive_state_linux()
        self.assertTrue(st["exists"])
        self.assertFalse(st["enabled"])
        self.assertEqual(st["state"], "inactive")


class KeepaliveLinuxToggleTest(unittest.TestCase):
    def setUp(self):
        self._old_cache = ps._KA_CACHE
        ps._KA_CACHE = {"data": None, "at": 0.0, "busy": False}
        self.addCleanup(self._restore)

    def _restore(self):
        ps._KA_CACHE = self._old_cache

    def _call(self, enabled, rc=0):
        runner = mock.Mock(return_value=_Done(returncode=rc))
        state = {"exists": True, "enabled": enabled, "state": "active" if enabled else "inactive"}
        with mock.patch.object(ps, "IS_WIN", False), \
             mock.patch.object(ps, "systemd_scope", return_value="user"), \
             mock.patch.object(ps, "keepalive_state_linux", return_value=state), \
             mock.patch.object(ps, "_keepalive_refresh_async", lambda: None), \
             mock.patch.object(ps.subprocess, "run", runner):
            result = ps.set_keepalive(enabled)
        return result, runner

    def test_set_keepalive_enables_timer(self):
        result, runner = self._call(True)
        self.assertTrue(result["ok"])
        self.assertNotIn("readonly", result)
        self.assertEqual(runner.call_args[0][0],
                         ["systemctl", "--user", "enable", "--now", "tlh-keepalive.timer"])

    def test_set_keepalive_disables_timer(self):
        result, runner = self._call(False)
        self.assertTrue(result["ok"])
        self.assertEqual(runner.call_args[0][0],
                         ["systemctl", "--user", "disable", "--now", "tlh-keepalive.timer"])

    def test_set_keepalive_reports_systemctl_failure(self):
        result, _runner = self._call(False, rc=1)
        self.assertFalse(result["ok"])
        self.assertIn("state", result)

    def test_missing_timer_installs_units_before_enabling(self):
        states = [
            {"exists": False, "enabled": False, "state": "not-installed", "installable": True},
            {"exists": True, "enabled": True, "state": "active"},
            {"exists": True, "enabled": True, "state": "active"},
        ]
        runner = mock.Mock(return_value=_Done())
        with mock.patch.object(ps, "IS_WIN", False), \
             mock.patch.object(ps, "keepalive_state_linux", side_effect=states), \
             mock.patch.object(ps, "_install_linux_units", return_value=(True, "")) as install, \
             mock.patch.object(ps, "systemd_scope", return_value="user"), \
             mock.patch.object(ps, "_keepalive_refresh_async", lambda: None), \
             mock.patch.object(ps.subprocess, "run", runner):
            result = ps.set_keepalive(True)
        install.assert_called_once()
        self.assertTrue(result["ok"])
        self.assertEqual(runner.call_args[0][0],
                         ["systemctl", "--user", "enable", "--now", "tlh-keepalive.timer"])

    def test_no_scope_cannot_toggle(self):
        with mock.patch.object(ps, "IS_WIN", False), \
             mock.patch.object(ps, "systemd_scope", return_value="none"), \
             mock.patch.object(ps, "keepalive_state_linux",
                               return_value={"exists": False, "enabled": False, "state": "none"}):
            result = ps.set_keepalive(True)
        self.assertFalse(result["ok"])
        self.assertIn("systemd", result["output"])


class KeepaliveLinuxUiTest(unittest.TestCase):
    def test_linux_branch_exists(self):
        self.assertIn('d.platform === "linux"', RENDER)
        self.assertIn("systemd 保活单元 tlh-keepalive.timer 未安装或不可用", RENDER)
        self.assertIn("enable --now tlh-keepalive.timer", RENDER)
        self.assertIn("未安装", RENDER)

    def test_linux_hides_next_check_row(self):
        # Linux 没有计划任务的「下次检查」行，整行要藏掉，不能显示一个 —
        self.assertIn("nextRow.style.display = \"none\"", RENDER)

    def test_linux_uses_generic_enabled_labels(self):
        self.assertIn('ka.enabled ? T("已启用") : T("已关闭")', RENDER)
        self.assertNotIn("systemd --user 单元 tlh-server 未安装", RENDER)

    def test_missing_timer_switch_is_installable(self):
        self.assertIn("ka.installable !== true", RENDER)
        self.assertIn("点击右侧开关会安装并启用 systemd timer", RENDER)


if __name__ == "__main__":
    unittest.main()
