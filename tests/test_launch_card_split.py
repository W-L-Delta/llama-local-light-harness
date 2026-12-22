# -*- coding: utf-8 -*-
"""启动参数分组（2026-12-22 控制台改版）：参数都在一个参数模块里，但按类型分三组；
think_max_tok 在数值组内自动保存；文件/额外启动参数/harness 各有边界。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
RF = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")


def card(card_id: str) -> str:
    start = UI.index(f'<section class="card" id="{card_id}">')
    end = UI.index("</section>", start) + len("</section>")
    return UI[start:end]


class LaunchParamsGroupingTest(unittest.TestCase):
    def test_think_max_tok_lives_with_numeric_startup_params(self):
        params = card("paramsCard")
        self.assertIn("temperature", params)
        self.assertIn('id="sThinkMax"', params)
        numerics = params[params.index('id="paramNumerics"'):params.index('id="advancedStartup"')]
        self.assertIn('id="sThinkMax"', numerics)

    def test_think_max_tok_has_no_separate_save_button_and_autosaves(self):
        self.assertNotIn('id="sThinkMaxSave"', UI)
        self.assertIn("async function saveThinkMax", RF)
        self.assertIn("/api/model/request-params", RF)
        self.assertIn("think_max_tok: t", RF)
        self.assertIn("已自动保存 · {time}；应用并重启模型后生效", RF)
        self.assertIn("未保存…（停手一会儿会自动保存）", RF)

    def test_think_max_tok_is_not_request_level(self):
        req = card("requestCard")
        self.assertNotIn("sThinkMax", req)
        self.assertNotIn("sModelPrompt", req)
        self.assertIn('id="sModelPrompt"', card("lookCard"))
        self.assertNotIn('id="thinking"', req)
        chat_html = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
        self.assertIn('id="thinkBtn"', chat_html)

    def test_no_separate_launch_card(self):
        self.assertNotIn('id="launchCard"', UI)

    def test_restart_hint_is_visible_in_top_action_bar(self):
        bar = UI[UI.index('id="applyBar"'):UI.index('id="paramsCard"')]
        self.assertIn("应用并重启", bar)
        self.assertIn('id="btnApply"', bar)
        self.assertIn('id="btnRecommend"', bar)
        self.assertIn('id="applyNote"', bar)
        self.assertIn('id="editModelName"', bar)

    def test_params_card_is_named_parameters(self):
        head = card("paramsCard")
        self.assertIn('data-i18n="参数"', head)
        self.assertNotIn('data-i18n="启动参数"', head)
        self.assertNotIn("模型文件", head)

    def test_extra_launch_args_after_sampling_divider(self):
        g = card("paramsCard")
        self.assertIn('id="paramExtra"', g)
        self.assertLess(g.index('id="paramSampling"'), g.index('id="paramExtra"'))
        self.assertLess(g.index('class="param-divider"', g.index('id="paramSampling"')), g.index('id="paramExtra"'))
        self.assertIn('id="extraArgs"', g[g.index('id="paramExtra"'):])


if __name__ == "__main__":
    unittest.main()
