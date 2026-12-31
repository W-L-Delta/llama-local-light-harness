# -*- coding: utf-8 -*-
"""设置保存竞态回归：轮廓开关等设置不能被整包回载 / 409 吞掉。

行为测试在 tests/js/chat_settings_persist_race.test.cjs（vm 跑真实 state.js）；
这里把 Node 测试接进 unittest，并做两条源码守卫防止修订号逻辑被改掉。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "chat_settings_persist_race.test.cjs"
STATE = ROOT / "web" / "assets" / "chat" / "state.js"
EVENTS = ROOT / "web" / "assets" / "chat" / "events-settings.js"


class SettingsPersistRaceTest(unittest.TestCase):
    def test_node_regression_test_passes(self):
        self.assertTrue(SCRIPT.exists(), "tests/js/chat_settings_persist_race.test.cjs 不见了")
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过设置保存竞态测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        self.assertEqual(proc.returncode, 0,
                         f"设置保存竞态测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("4 passed", proc.stdout)

    def test_state_tracks_settings_until_the_post_is_acknowledged(self):
        src = STATE.read_text(encoding="utf-8")
        self.assertIn("function markSettingsPending()", src)
        self.assertIn("let settingsRev = 0, settingsAckedRev = 0;", src)
        self.assertIn("const sentSettingsRev = settingsRev;", src)
        self.assertIn("settingsAckedRev = Math.max(settingsAckedRev, sentSettingsRev);", src)
        self.assertIn("window.markSettingsPending = markSettingsPending;", src)
        # 整包回载与 409 回载都要把待确认设置合并回来并重投
        self.assertIn("const pendingSettings = (state && state.settings && settingsPending())", src)
        self.assertIn("const pendingSettings = (settingsPending() && localState && localState.settings)", src)
        self.assertIn("if (addedLocal || modelRetry || pendingSettings)", src)

    def test_settings_dialog_marks_pending_on_save_and_reset(self):
        src = EVENTS.read_text(encoding="utf-8")
        self.assertIn(
            "markSettingsPending(); save(); syncSkinCfg(); renderAll({ noScroll: true }); connect(); setClose();", src)
        self.assertIn(
            "markSettingsPending(); save(); syncSkinCfg(); renderAll({ noScroll: true }); fillSettings(); connect();", src)


if __name__ == "__main__":
    unittest.main()
