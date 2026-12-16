# -*- coding: utf-8 -*-
"""Linux 的「保活」= systemd 个人单元，不是 Windows 计划任务。

旧文案在 Linux 上照搬了「计划任务 tlh-keepalive 未注册」「下次检查」，
单元没装时还显示「systemd 未启用」，看不出到底缺什么。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import proc_server as ps  # noqa: E402

RENDER = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")


class KeepaliveLinuxStateTest(unittest.TestCase):
    def test_no_scope(self):
        with mock.patch.object(ps, "systemd_scope", return_value="none"):
            st = ps.keepalive_state_linux()
        self.assertFalse(st["exists"])
        self.assertEqual(st["state"], "none")

    def test_unit_not_installed(self):
        with mock.patch.object(ps, "systemd_scope", return_value="user"), \
             mock.patch.object(ps, "unit_state",
                               return_value={"load": "not-found", "file_state": "",
                                             "active": "inactive", "scope": "user"}):
            st = ps.keepalive_state_linux()
        self.assertFalse(st["exists"])
        self.assertEqual(st["state"], "not-installed")
        self.assertIn("setup-linux.sh", st["error"])

    def test_enabled_unit_is_reported(self):
        def fake_run(cmd, **_kw):
            out = b"enabled\n" if "is-enabled" in cmd else b"active\n"
            return type("P", (), {"stdout": out})()

        with mock.patch.object(ps, "systemd_scope", return_value="user"), \
             mock.patch.object(ps, "unit_state",
                               return_value={"load": "loaded", "file_state": "enabled",
                                             "active": "active", "scope": "user"}), \
             mock.patch.object(ps.subprocess, "run", side_effect=fake_run):
            st = ps.keepalive_state_linux()
        self.assertTrue(st["exists"])
        self.assertTrue(st["enabled"])
        self.assertEqual(st["state"], "active")
        self.assertEqual(st["scope"], "user")

    def test_set_keepalive_points_at_user_unit(self):
        with mock.patch.object(ps, "IS_WIN", False), \
             mock.patch.object(ps, "keepalive_state_linux",
                               return_value={"exists": True, "enabled": True, "state": "active"}):
            res = ps.set_keepalive(True)
        self.assertTrue(res["readonly"])
        self.assertIn("systemctl --user enable", res["note"])


class KeepaliveLinuxUiTest(unittest.TestCase):
    def test_linux_branch_exists(self):
        self.assertIn('d.platform === "linux"', RENDER)
        self.assertIn("systemd 用户单元 tlh-server 未安装或不可用", RENDER)
        self.assertIn("未安装", RENDER)

    def test_linux_hides_next_check_row(self):
        # Linux 没有「下次检查」：整行要藏掉，不能显示一个 — 让人猜
        self.assertIn("nextRow.style.display = \"none\"", RENDER)


if __name__ == "__main__":
    unittest.main()
