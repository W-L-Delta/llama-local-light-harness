# -*- coding: utf-8 -*-
"""推荐结果表的布尔勾选框（Linux 回归）：复选框不能被 108px 输入框宽度规则撑歪。

旧样式 `.rec-table input { width:108px }` 同时命中了 checkbox，Linux/Firefox 上呈现为
居中的大勾选框；旧文字又固定为「开」，未勾选时看起来像自相矛盾。
"""
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
CSS = console_css()


class RecommendPreviewCheckboxUiTest(unittest.TestCase):
    def test_width_rule_does_not_apply_to_checkboxes(self):
        self.assertIn('.rec-table input:not([type="checkbox"]), .rec-table select { width: 108px; }', CSS)
        self.assertNotIn('.rec-table input, .rec-table select { width: 108px; }', CSS)
        self.assertIn('.rec-table input[type="checkbox"] {', CSS)
        block = CSS.split('.rec-table input[type="checkbox"] {', 1)[1].split('}', 1)[0]
        self.assertIn("width: 16px", block)
        self.assertIn("height: 16px", block)
        self.assertIn("margin: 0", block)
        self.assertIn("accent-color: var(--accent)", block)
        self.assertIn(".rec-table .rec-check", CSS)
        check = CSS.split(".rec-table .rec-check {", 1)[1].split("}", 1)[0]
        self.assertIn("display: inline-flex", check)
        self.assertIn("align-items: center", check)
        self.assertIn("gap: 8px", check)

    def test_bool_rows_use_left_aligned_checkbox_with_dynamic_label(self):
        self.assertIn('<label class="rec-check"><input type="checkbox" data-rec-key=', JS)
        self.assertIn('class="rec-check-label">\' + esc(T(on ? "开" : "关"))', JS)
        self.assertIn("aria-label=\"' + esc(label) + '\"", JS)
        # 旧实现固定显示「开」，而且落在会被撑宽的 .rec-row + input 上。
        self.assertNotIn("'> ' + esc(T(\"开\")) + \"</label>\";", JS)
        # 勾选变化时要同步「开/关」文字，不能只改 checkbox。
        self.assertIn("function bindRecPreview()", JS)
        self.assertIn('T(el.checked ? "开" : "关")', JS)
        self.assertIn("bindRecPreview();", JS)


if __name__ == "__main__":
    unittest.main()
