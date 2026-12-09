# -*- coding: utf-8 -*-
"""启动参数必须集中在「启动参数」卡（temperature 与 think_max_tok 同类）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")


class LaunchParamsGroupingTest(unittest.TestCase):
    def _between(self, a, b):
        return UI[UI.index(a):UI.index(b, UI.index(a))]

    def test_think_max_tok_lives_with_sampling_params(self):
        params = self._between('id="paramsCard"', 'id="requestCard"')
        self.assertIn("temperature", params)
        self.assertIn('id="sThinkMax"', params)
        self.assertIn('id="sThinkMaxSave"', params)

    def test_think_max_tok_is_not_request_level(self):
        req = self._between('id="requestCard"', 'id="trustCard"')
        self.assertNotIn("sThinkMax", req)
        self.assertIn('id="thinking"', req, "思考档位仍是请求级")

    def test_no_separate_launch_card(self):
        self.assertNotIn('id="launchCard"', UI)

    def test_restart_hint_is_visible(self):
        params = self._between('id="paramsCard"', 'id="requestCard"')
        self.assertIn("应用并重启", params)

    def test_card_is_named_launch_parameters(self):
        head = UI[UI.index('id="paramsCard"'):UI.index('id="requestCard"')]
        self.assertIn('data-i18n="启动参数"', head)
        self.assertNotIn('data-i18n="模型参数"', head)


if __name__ == "__main__":
    unittest.main()
