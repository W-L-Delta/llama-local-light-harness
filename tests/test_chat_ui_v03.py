# -*- coding: utf-8 -*-
"""v0.3 聊天页 UI 回归守卫（静态断言）。

对应审计里「改了会悄悄回退」的几处：空态残留、英文按钮回中文、叠层 Esc、
拖放导航、tooltip 透明、语义色不跟主题、@property 初始值。
"""
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
CHAT_CSS = (CHAT.parent / "chat.css").read_text(encoding="utf-8")
UI_CSS = console_css()


def _read(name):
    return (CHAT / name).read_text(encoding="utf-8")


class EmptyStateTest(unittest.TestCase):
    def test_add_row_clears_empty_placeholder(self):
        src = _read("render-msg.js")
        block = src[src.index("function addRow("):]
        block = block[:2000]
        self.assertIn('.querySelector(".empty")', block)
        self.assertIn("empty.remove()", block)


class I18nButtonTest(unittest.TestCase):
    def test_summarize_button_is_translated(self):
        src = _read("summarize.js")
        self.assertIn('btn.textContent = I18N.t("摘要中…");', src)
        self.assertIn('btn.textContent = I18N.t("摘要");', src)
        self.assertNotIn('btn.textContent = "摘要";', src)

    def test_save_button_is_translated(self):
        src = _read("events-settings.js")
        self.assertIn('I18N.t("保存中…")', src)
        self.assertNotIn('saveBtn.textContent = "保存";', src)


class DialogStackTest(unittest.TestCase):
    def test_dialogs_module_owns_topmost_check(self):
        src = _read("dialogs.js")
        self.assertIn("function topDialogMask(", src)
        self.assertIn("if (topDialogMask() !== mask) return;", src)

    def test_settings_reuses_topmost_check(self):
        src = _read("events-settings.js")
        self.assertIn("topDialogMask()", src)


class DropNavigationTest(unittest.TestCase):
    def test_drop_always_prevents_default(self):
        src = _read("events-input.js")
        block = src[src.index('document.addEventListener("drop"'):]
        block = block[:block.index("}, true);")]
        tail = block[block.rindex("e.preventDefault();"):]
        self.assertIn("e.stopPropagation();", tail)


class TooltipOpaqueTest(unittest.TestCase):
    def test_chat_tip_has_opaque_backing(self):
        self.assertIn("var(--accent-faint)),var(--bg);", CHAT_CSS)

    def test_console_tip_has_opaque_backing(self):
        self.assertIn("var(--accent-faint)),var(--bg);", UI_CSS)


class SemanticColorTest(unittest.TestCase):
    def test_skins_recompute_red_amber_green(self):
        src = _read("skins.js")
        self.assertIn('"--red", "--amber", "--green"', src)
        self.assertIn("function semanticColors(", src)
        self.assertIn("Object.assign(vars, semanticColors(themeIsLight));", src)

    def test_default_theme_lightness_uses_skin_bg(self):
        # 没设主题色时也要按默认主题（白）算，否则语义色取到暗底版本
        src = _read("skins.js")
        self.assertIn('themeColor || (skin && skin.bg0)', src)


class PropertyInitialValueTest(unittest.TestCase):
    def test_initial_values_match_light_root(self):
        self.assertNotIn("initial-value: #0b0e14;", CHAT_CSS)
        self.assertIn("@property --bg0 { syntax: \"<color>\"; inherits: true; initial-value: #ffffff; }",
                      CHAT_CSS)


if __name__ == "__main__":
    unittest.main()
