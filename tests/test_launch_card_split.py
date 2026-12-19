# -*- coding: utf-8 -*-
"""启动参数必须集中在「启动参数」卡（temperature 与 think_max_tok 同类）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")


def card(card_id: str) -> str:
    """按 <section> 边界取一张卡（不依赖卡片在整页里的先后顺序）。"""
    start = UI.index(f'<section class="card" id="{card_id}">')
    end = UI.index("\n  </section>", start) + len("\n  </section>")
    return UI[start:end]


class LaunchParamsGroupingTest(unittest.TestCase):
    def test_think_max_tok_lives_with_sampling_params(self):
        params = card("paramsCard")
        self.assertIn("temperature", params)
        self.assertIn('id="sThinkMax"', params)
        self.assertIn('id="sThinkMaxSave"', params)

    def test_think_max_tok_is_not_request_level(self):
        req = card("requestCard")
        self.assertNotIn("sThinkMax", req)
        # v0.3.1：思考档位从控制台移到了聊天输入区胶囊，控制台不再有 #thinking。
        self.assertNotIn('id="thinking"', req)
        chat_html = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
        self.assertIn('id="thinkBtn"', chat_html)

    def test_no_separate_launch_card(self):
        self.assertNotIn('id="launchCard"', UI)

    def test_restart_hint_is_visible(self):
        self.assertIn("应用并重启", card("paramsCard"))

    def test_card_is_named_launch_parameters(self):
        head = card("paramsCard")
        self.assertIn('data-i18n="启动参数"', head)
        self.assertNotIn('data-i18n="模型参数"', head)


if __name__ == "__main__":
    unittest.main()
