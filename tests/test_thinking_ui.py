# -*- coding: utf-8 -*-
"""思考等级选择（W2-07）：v0.3.1 起从控制台移到聊天输入区的胶囊。

选项仍必须来自当前模型的 thinking_levels（不能写死档位表），保存仍走
/api/model/thinking；控制台不再保留旧的 #thinking 下拉。
"""
import re
import unittest
from pathlib import Path

try:  # 包模式与 tests 目录两种入口都可用
    from tests._console import actions_source
except ImportError:
    from _console import actions_source

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
ACTIONS = actions_source()
CONSOLE_I18N = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")

CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
SIDEBAR = (ROOT / "web" / "assets" / "chat" / "render-sidebar.js").read_text(encoding="utf-8")
INIT = (ROOT / "web" / "assets" / "chat" / "init.js").read_text(encoding="utf-8")
SETTINGS = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
CHAT_I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
REFRESH_CSS = (ROOT / "web" / "assets" / "chat-refresh.css").read_text(encoding="utf-8")


class ThinkingPillTest(unittest.TestCase):
    def test_console_select_is_removed(self):
        self.assertNotIn('id="thinking"', UI)
        self.assertNotIn('id="thinkHint"', UI)
        self.assertNotIn("function fillThinkingSelect(m)", FORM)
        self.assertNotIn("/api/model/thinking", ACTIONS, "控制台旧事件已移除，保存只在聊天气泡/胶囊里")

    def test_chat_pill_and_menu_exist(self):
        self.assertIn('id="thinkBtn"', CHAT_HTML)
        self.assertIn('id="thinkLabel"', CHAT_HTML)
        self.assertIn('id="thinkMenu"', CHAT_HTML)
        self.assertIn('data-i18n="思考：默认"', CHAT_HTML)
        self.assertIn('aria-haspopup="listbox"', CHAT_HTML)

    def test_options_come_from_model_capability(self):
        self.assertIn("thinking_levels: Array.isArray(m.thinking_levels) ? m.thinking_levels.slice() : []", SETTINGS)
        self.assertIn("function thinkLevelsOf(entry)", SIDEBAR)
        self.assertIn('["auto"].concat(levels)', SIDEBAR)
        # 不能出现写死的四档数组（否则切布尔模型会发出无效档位）
        self.assertIsNone(re.search(r'\[\s*"off"\s*,\s*"low"', SIDEBAR))
        self.assertIn("renderThinkingPill", SIDEBAR)

    def test_unsupported_model_is_disabled(self):
        self.assertIn("btn.disabled = !supported", SIDEBAR)
        self.assertIn("I18N.t(\"该模型模板不支持思考开关\")", SIDEBAR)

    def test_value_falls_back_to_auto(self):
        self.assertIn('if (cur !== "auto" && levels.indexOf(cur) < 0) cur = "auto";', SIDEBAR)

    def test_save_goes_through_chat_api(self):
        self.assertIn('"/api/model/thinking"', SIDEBAR)
        self.assertIn("setThinkingLevel", SIDEBAR)
        self.assertIn('await window.setThinkingLevel(opt.dataset.value)', INIT)

    def test_menu_is_keyboard_accessible_and_escape_closes(self):
        self.assertIn('role="listbox"', CHAT_HTML)
        self.assertIn('role", "option"', SIDEBAR)
        self.assertIn('aria-selected', SIDEBAR)
        self.assertIn('e.key === "ArrowDown"', INIT)
        self.assertIn('e.key === "Escape"', INIT)

    def test_labels_are_translated_in_chat_dictionary(self):
        for key in ("思考：默认", "思考：{level}", "思考：不支持", "该模型模板不支持思考开关",
                    "思考强度", "默认", "关闭", "开启", "低", "中", "高", "极高"):
            self.assertIn('"' + key + '"', CHAT_I18N, key)

    def test_pill_and_menu_have_their_own_styles(self):
        self.assertIn(".think-pill {", REFRESH_CSS)
        self.assertIn(".think-menu {", REFRESH_CSS)
        self.assertIn("@media (max-width: 680px)", REFRESH_CSS)

    def test_composer_is_above_chat_scroll_for_menu(self):
        # .chat-scroll has z-index:2; without this the thinking popover paints behind chat text.
        self.assertIn(".composer { position: relative; z-index: 20; }", REFRESH_CSS)

    def test_effort_only_model_explains_missing_off(self):
        # 纯 effort 模板没有 off 档：菜单里仍要解释「关不掉」
        self.assertIn("该模型只能调档位，不能关闭思考", SIDEBAR)
        self.assertIn('"该模型只能调档位，不能关闭思考"', CHAT_I18N)


if __name__ == "__main__":
    unittest.main()
