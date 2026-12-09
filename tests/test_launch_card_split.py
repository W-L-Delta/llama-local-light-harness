# -*- coding: utf-8 -*-
"""启动参数卡与请求参数卡必须分开（W2-11 / 用户反馈）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")


class CardSplitTest(unittest.TestCase):
    def _card(self, start_id, end_id):
        a = UI.index(start_id)
        b = UI.index(end_id, a) if end_id else len(UI)
        return UI[a:b]

    def test_launch_card_exists(self):
        self.assertIn('id="launchCard"', UI)
        self.assertIn("启动参数（需重启）", UI)

    def test_think_max_tok_is_not_in_request_card(self):
        req = self._card('id="requestCard"', 'id="launchCard"')
        self.assertNotIn("sThinkMax", req, "启动参数不能放在「保存即生效」卡里")
        self.assertIn('id="thinking"', req, "思考档位仍是请求级，留在原卡")

    def test_think_max_tok_is_in_launch_card(self):
        launch = self._card('id="launchCard"', None)
        self.assertIn('id="sThinkMax"', launch)
        self.assertIn('id="sThinkMaxSave"', launch)
        self.assertIn("应用并重启", launch)


if __name__ == "__main__":
    unittest.main()
