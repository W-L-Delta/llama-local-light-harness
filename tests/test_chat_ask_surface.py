# -*- coding: utf-8 -*-
"""ask_user 询问卡片表面/配色守卫：普通回答气泡同款背景 + 实色控件恢复主题原字色。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS_UI = (ROOT / "web" / "assets" / "chat" / "tools-ui.js").read_text(encoding="utf-8")
REFRESH = (ROOT / "web" / "assets" / "chat-refresh.css").read_text(encoding="utf-8")
LAYOUT = (ROOT / "web" / "assets" / "chat-layout.css").read_text(encoding="utf-8")


class AskCardSurfaceTest(unittest.TestCase):
    def test_ask_card_no_longer_injects_legacy_white_panel_or_border(self):
        self.assertNotIn("background:var(--panel2,transparent)", TOOLS_UI)
        self.assertNotIn("border:1px solid var(--border,#444)", TOOLS_UI)
        self.assertNotIn("card.style.cssText", TOOLS_UI)
        # 仍在创建同款 DOM，不靠改协议/改文案来绕过样式问题。
        self.assertIn('card.className = "ask-card"', TOOLS_UI)
        self.assertIn('wrap.className = "trace-row ask-row"', TOOLS_UI)

    def test_history_card_has_the_same_surface_as_normal_assistant_bubble(self):
        bubble_rule = ".row.assistant .bub { border-color: var(--line); border-radius: 6px 17px 17px 17px; background: linear-gradient(135deg, var(--accent-soft), var(--accent-faint)); }"
        self.assertIn(bubble_rule, REFRESH)
        self.assertIn(".thread > .ask-row .ask-card {", LAYOUT)
        block = LAYOUT.split(".thread > .ask-row .ask-card {", 1)[1].split("}", 1)[0]
        self.assertIn("padding: 11px 15px", block)
        self.assertIn("border: 1px solid var(--line)", block)
        self.assertIn("border-radius: 6px 17px 17px 17px", block)
        self.assertIn("background: linear-gradient(135deg, var(--accent-soft), var(--accent-faint))", block)
        # 历史重载的 ask-card 是 #thread 顶层，不在 .bub 里；必须自己带同款磨砂，
        # 否则背景图直接透过来、和普通回答气泡质感不一致（2027-01-01 截图反馈）。
        self.assertIn("-webkit-backdrop-filter: blur(18px) saturate(1.35)", block)
        self.assertIn("backdrop-filter: blur(18px) saturate(1.35)", block)
        self.assertIn("padding-left: 43px", LAYOUT)
        self.assertIn("margin-top: 0", LAYOUT)

    def test_live_ask_card_is_transparent_inside_the_real_bubble(self):
        block = LAYOUT.split(".bub .ask-row .ask-card {", 1)[1].split("}", 1)[0]
        self.assertIn("background: transparent", block)
        self.assertIn("border: 0", block)
        self.assertIn("border-radius: 0", block)
        self.assertIn("padding: 0", block)
        self.assertIn("box-shadow: none", block)

    def test_ask_controls_are_opaque_islands_with_theme_text_not_adaptive_white(self):
        block = LAYOUT.split(".ask-card .btn,\n.ask-card textarea {", 1)[1].split("}", 1)[0]
        self.assertIn("color: var(--theme-text)", block)
        self.assertIn("background: var(--field)", block)
        self.assertIn("text-shadow: none", block)
        self.assertIn(".ask-card textarea::placeholder { color: var(--theme-dim2); }", LAYOUT)
        self.assertIn(".ask-card .btn:disabled", LAYOUT)
        # 同一套主题原色在自适应背景的“不透明岛”清单里有明确先例，这里不能退回 var(--text)。
        self.assertIn(".chat .bub details.think", REFRESH)
        self.assertIn("--text: var(--theme-text)", REFRESH)


if __name__ == "__main__":
    unittest.main()
