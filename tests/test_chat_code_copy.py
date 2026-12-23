# -*- coding: utf-8 -*-
"""代码块「复制」按钮与横向滚动条（2026-12-13 实测反馈）。

以前按钮绝对定位在代码块右上角，会压住第一行文字；长行只靠 overlay 滚动条，
Windows 上平时看不见。现在按钮独占代码块上方一行，横向滚动条显式化。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
RENDER = (ROOT / "web" / "assets" / "chat" / "render-meta.js").read_text(encoding="utf-8")


def _enhance_block():
    start = RENDER.index("function enhanceCode(")
    return RENDER[start:start + 1600]


class CodeCopyLayoutTest(unittest.TestCase):
    def test_copy_button_is_not_absolutely_positioned(self):
        self.assertNotIn(".code-copy{position:absolute", CSS)
        self.assertNotIn(".code-copy{position:absolute;top:6px;right:6px", CSS)

    def test_button_has_its_own_row_above_the_block(self):
        block = _enhance_block()
        self.assertIn('head.className = "code-head"', block)
        self.assertIn("pre.replaceWith(wrap)", block)
        self.assertIn("wrap.appendChild(pre)", block)
        # 按钮挂在 head 里，不是塞进 pre（塞进 pre 就会压住第一行）
        self.assertIn("head.appendChild(btn)", block)
        self.assertIn(".code-head{display:flex;justify-content:flex-end", CSS)

    def test_enhance_is_idempotent(self):
        self.assertIn('classList.contains("code-wrap")', _enhance_block())

    def test_empty_code_blocks_also_get_the_header(self):
        """空围栏也套标题行/复制按钮，不能只剩 27px 空白条（只按 code 是否存在跳过）。"""
        block = _enhance_block()
        self.assertIn("if (!code) return;", block)
        self.assertNotIn("!code.textContent.trim()", block)

    def test_pre_has_a_visible_horizontal_scrollbar(self):
        self.assertIn("overflow-x:auto", CSS)
        self.assertIn(".bub pre{scrollbar-width:thin}", CSS)
        self.assertIn(".bub pre::-webkit-scrollbar{height:10px}", CSS)

    def test_wrap_does_not_double_the_spacing(self):
        self.assertIn(".code-wrap{margin:8px 0}", CSS)
        self.assertIn(".code-wrap pre{margin:0}", CSS)

    def test_button_follows_the_theme_colors(self):
        """按钮在代码块外面，必须跟主题色走（深灰实心胶囊在浅色主题下很突兀）。"""
        self.assertIn("color:var(--dim);background:var(--field)", CSS)
        self.assertIn(".code-copy:hover{color:var(--accent);border-color:var(--accent)}", CSS)
        self.assertNotIn("rgba(30,30,30,.92)", CSS)
        self.assertNotIn("color:#ccc;background:", CSS)


if __name__ == "__main__":
    unittest.main()
