# -*- coding: utf-8 -*-
"""代码块空格点（F-04）：只标行首缩进，点由 CSS 背景画。

旧实现把**每个空格**包成 ``<span class="sp">`` 再用绝对定位 ``::after`` 画点：
一段 40 行代码就有上千个定位元素，点和字互相重叠、发虚。这里守住三条：
DOM 数量只跟行数有关、点不参与布局、设置项文案改成「行首缩进」。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKDOWN = (ROOT / "web" / "assets" / "chat" / "markdown.js").read_text(encoding="utf-8")
PURE = (ROOT / "web" / "assets" / "chat" / "pure.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
SETTINGS_MARKUP = (ROOT / "web" / "assets" / "chat" / "settings-markup.js").read_text(encoding="utf-8")
CHAT_I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")


class CodeSpacesTest(unittest.TestCase):
    def test_markdown_uses_code_indent(self):
        self.assertIn("codeIndent(body)", MARKDOWN)
        self.assertNotIn('<span class="sp">', MARKDOWN)
        self.assertNotRegex(MARKDOWN, r"replace\(/ /g,")

    def test_pure_exports_code_indent(self):
        self.assertIn("function codeIndent(", PURE)
        self.assertIn("window.codeIndent = codeIndent;", PURE)

    def test_css_draws_indent_without_layout(self):
        self.assertIn(".bub pre .ind{background-image:", CSS)
        self.assertNotIn(".sp::after", CSS, "点不能再靠绝对定位画（会叠字）")

    def test_setting_wording_matches_behavior(self):
        self.assertIn("显示行首缩进", SETTINGS_MARKUP)
        self.assertIn("Show leading indentation", CHAT_I18N)


if __name__ == "__main__":
    unittest.main()
