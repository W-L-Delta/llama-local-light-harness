# -*- coding: utf-8 -*-
"""工具审批弹窗：参数区必须跟随主题，不能写死深色（实测反馈黑底黑字）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "web" / "assets" / "chat" / "tools-ui.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")


class ApprovalDialogThemeTest(unittest.TestCase):
    def test_args_use_theme_class(self):
        self.assertIn('class="approve-args"', UI)
        self.assertNotIn("background:#0b1018", UI)

    def test_args_css_follows_theme(self):
        self.assertIn(".approve-args{", CSS)
        self.assertIn("background:var(--sunken)", CSS)
        self.assertIn("color:var(--text)", CSS)

    def test_shell_audit_hint_uses_theme_danger_color(self):
        self.assertIn("var(--danger-fg,#ffb4a8)", UI)


if __name__ == "__main__":
    unittest.main()
