# -*- coding: utf-8 -*-
"""对话页下拉框主题化守卫（2026-12-14 实测：Linux 原生弹出层是黑色）。

对话页复用控制台的自绘下拉 `/ui-assets/ui/dropdown.js`（TLSelect），样式在
`web/assets/chat.css` 用主题变量重写一份；原生 select 只留作值/change 的载体。
任何一步退回去（HTML 没加载脚本 / CSS 没 .tlsel 类 / 按键与滚动抢事件 / Esc
连带关对话框）都会让 Linux 深色系统主题下重新出现黑下拉框或交互故障。
"""
import re
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css

ROOT = Path(__file__).resolve().parents[1]
try:
    from _chat_assets import loaded_urls
except ImportError:  # pragma: no cover - 从 repo 根直跑 tests.<module> 时走这里
    from tests._chat_assets import loaded_urls
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
CHAT_CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
CONSOLE_CSS = console_css()
DROPDOWN = (ROOT / "panel" / "assets" / "ui" / "dropdown.js").read_text(encoding="utf-8")
INIT = (ROOT / "web" / "assets" / "chat" / "init.js").read_text(encoding="utf-8")


def _css_block(css: str, marker: str) -> str:
    start = css.index(marker)
    return css[start:]


class ChatDropdownThemeTest(unittest.TestCase):
    def test_chat_loads_shared_dropdown(self):
        self.assertIn('/ui-assets/ui/dropdown.js', loaded_urls())
        self.assertIn("window.TLSelect", DROPDOWN)

    def test_chat_css_defines_themed_dropdown(self):
        block = _css_block(CHAT_CSS, "/* 自绘下拉")
        for sel in (".tlsel{", ".tlsel > select", ".tlsel-btn", ".tlsel-label",
                    ".tlsel-caret", ".tlsel-menu", ".tlsel-menu.show",
                    ".tlsel-item", ".tlsel-item.sel", ".tlsel-item.active"):
            self.assertIn(sel, block, f"chat.css 缺少下拉样式：{sel}")
        for var in ("var(--field)", "var(--line2)", "var(--hover)",
                    "var(--accent)", "var(--accent-soft)"):
            self.assertIn(var, block, f"下拉样式没有走主题变量：{var}")

    def test_chat_css_and_console_css_share_class_names(self):
        """同一套 TLSelect 生成的类名，两页都要有对应样式，避免一边有样式一边裸奔。"""
        for cls in (".tlsel", ".tlsel-menu", ".tlsel-item", ".tlsel-item.sel"):
            pattern = re.escape(cls) + r"\s*(?:,|\{)"
            self.assertRegex(CHAT_CSS, pattern, f"chat.css 缺少 {cls}")
            self.assertRegex(CONSOLE_CSS, pattern, f"ui.css 缺少 {cls}")

    def test_dropdown_refreshes_on_language_change(self):
        # 按钮文案是 <option> textContent 的快照；不刷新会保留旧语言
        self.assertIn('addEventListener("llama-langchange", refreshAll)', DROPDOWN)

    def test_escape_is_captured_so_it_does_not_close_dialog(self):
        self.assertIn('document.addEventListener("keydown", onDocKeydown, true)', DROPDOWN)
        self.assertIn("ev.stopPropagation()", DROPDOWN)

    def test_chat_scroll_handler_yields_to_dropdown(self):
        self.assertIn("e.defaultPrevented", INIT)
        self.assertIn('t.closest(".tlsel")', INIT)
        self.assertIn('t.closest(".tlsel-menu")', INIT)

    def test_selects_are_enhanced_automatically(self):
        # 设置弹窗里的 sLang / sScrollReply / sToolLevel 与动态 #cvWs 都靠 enhanceAll 接管
        self.assertIn('root.querySelectorAll("select").forEach(enhance)', DROPDOWN)
        self.assertIn('document.addEventListener("DOMContentLoaded", start)', DROPDOWN)

    def test_hidden_native_select_is_display_none(self):
        # 自绘菜单打开时点击别处关闭菜单，原生 <select> 不能被焦点或 <label> 激活后
        # 再弹出一层系统灰色下拉（2027-01-01 截图回归）。隐藏的原生控件彻底 display:none。
        for name, css in (("chat.css", CHAT_CSS), ("ui.css", CONSOLE_CSS)):
            m = re.search(r"\.tlsel\s*>\s*select\s*\{([^}]*)\}", css)
            self.assertTrue(m, name)
            body = m.group(1).replace(" ", "")
            self.assertIn("display:none", body, name)
            self.assertIn("pointer-events:none", body, name)


if __name__ == "__main__":
    unittest.main()
