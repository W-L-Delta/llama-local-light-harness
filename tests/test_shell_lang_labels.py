# -*- coding: utf-8 -*-
"""外壳原生菜单语言回归：英文模式下切/浮出/收回控制台不能把标签改回中文。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = (ROOT / "chat-app" / "src" / "MainForm.cs").read_text(encoding="utf-8-sig")


def _method(src, signature, end_marker):
    start = src.index(signature)
    end = src.index(end_marker, start)
    return src[start:end]


class ShellFloatMenuLanguageTest(unittest.TestCase):
    def test_source_keeps_utf8_bom_for_csc_chinese_literals(self):
        # csc 没有 /codepage:65001，没有 BOM 时中文菜单字符串会按系统 ANSI 读成乱码。
        self.assertTrue((ROOT / "chat-app" / "src" / "MainForm.cs").read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_update_menu_state_follows_current_language_and_float_state(self):
        block = _method(MAIN, "private void UpdateMenuState()", "private static Color ColorFromHex")
        self.assertIn("if (langEn)", block)
        self.assertIn('Program.ConsoleFloated ? "Dock console" : "Float console"', block)
        self.assertIn('Program.ConsoleFloated ? "收回控制台" : "浮出控制台"', block)
        self.assertNotIn('if (floatItem != null) floatItem.Text = Program.ConsoleFloated ? "收回控制台" : "浮出控制台";', block)

    def test_apply_lang_delegates_float_label_to_update_menu_state(self):
        block = _method(MAIN, "internal void ApplyLang(bool en)", "private void UpdateTitle()")
        self.assertIn("UpdateMenuState();", block)
        self.assertNotIn('floatItem.Text = en ? "Float console" : "浮出控制台"', block,
                         "ApplyLang 不能写死 Float console（浮出状态应显示 Dock console）")

    def test_toggle_and_dock_paths_keep_language_state(self):
        # 这些路径都走 UpdateMenuState；确认没有绕过它直接写中文标签。
        for sig in ("internal void FloatConsole()", "internal void DockConsole()",
                    "internal void OnConsoleFloatClosed()"):
            self.assertIn("UpdateMenuState();", _method(MAIN, sig, "\n        }"))


if __name__ == "__main__":
    unittest.main()
