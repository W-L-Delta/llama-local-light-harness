# -*- coding: utf-8 -*-
"""控制台「保存设置」与切卡未保存提示的接线守卫。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from _console import console_en, console_js  # noqa: E402

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
APPLY = console_js("actions-apply.js")
POOL = (ROOT / "panel" / "assets" / "ui" / "actions-pool.js").read_text(encoding="utf-8")
STATUS = (ROOT / "panel" / "assets" / "ui" / "render-status.js").read_text(encoding="utf-8")
EN = console_en()


class ConsoleSaveOnlyWiringTest(unittest.TestCase):
    def test_save_button_keeps_apply_and_restart_button(self):
        self.assertIn('id="btnSave"', UI)
        self.assertIn('id="btnApply"', UI)
        self.assertIn('data-i18n="保存设置"', UI)
        self.assertIn('data-i18n="应用并重启"', UI)
        self.assertIn("保存设置", EN)
        self.assertIn("设置已保存（未重启）；点「应用并重启」生效", EN)

    def test_save_path_sends_save_only_and_does_not_start_job(self):
        for needle in ("async function doSaveSettings()", "applyIntent = \"save\"",
                       "save_only: true", 'setApplyNote("saved")',
                       "window.doSaveSettings = doSaveSettings"):
            self.assertIn(needle, APPLY)
        self.assertIn('window.doSaveSettings = doSaveSettings', APPLY)
        self.assertIn("save_only", (ROOT / "panel" / "ops.py").read_text(encoding="utf-8"))

    def test_switch_card_prompts_save_or_discard(self):
        self.assertIn("是否先保存这些修改，再切换模型卡？", POOL)
        self.assertIn("不保存这些修改并切换？", POOL)
        self.assertIn("await window.doSaveSettings()", POOL)
        self.assertIn("仍要保存这些设置吗？", EN)
        self.assertIn("当前模型有未保存的修改。是否先保存这些修改，再切换模型卡？", EN)
        self.assertIn("不保存这些修改并切换？", EN)

    def test_saved_note_and_button_disabled_with_busy(self):
        self.assertIn("APPLY_NOTE_SAVED", STATUS)
        self.assertIn('state.applyNote === "saved"', STATUS)
        self.assertIn('"#btnSave"', STATUS)
        self.assertIn("保存设置", UI)


if __name__ == "__main__":
    unittest.main()
