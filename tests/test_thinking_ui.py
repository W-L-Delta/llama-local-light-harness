# -*- coding: utf-8 -*-
"""控制台思考下拉（W2-07）：选项必须来自模型能力，不能写死档位表。"""
import re
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
FORM = (ROOT / "panel" / "assets" / "ui" / "render-form.js").read_text(encoding="utf-8")
ACTIONS = actions_source()
I18N = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


class ThinkingSelectTest(unittest.TestCase):
    def test_select_exists_in_model_params(self):
        self.assertIn('id="thinking"', UI)
        self.assertIn('id="thinkHint"', UI)

    def test_options_come_from_capability(self):
        self.assertIn("function fillThinkingSelect(m)", FORM)
        self.assertIn("m.thinking_levels", FORM)
        # 不能出现写死的四档数组（否则切布尔模型会发出无效档位）
        self.assertIsNone(re.search(r'\[\s*"off"\s*,\s*"low"', FORM))

    def test_unsupported_model_is_disabled(self):
        self.assertIn("sel.disabled = levels.length === 0", FORM)
        self.assertIn("不支持思考开关", FORM)

    def test_value_falls_back_to_auto(self):
        self.assertIn('all.indexOf(cur) >= 0 ? cur : "auto"', FORM)

    def test_save_goes_through_api(self):
        self.assertIn('"/api/model/thinking"', ACTIONS)
        self.assertIn("thinkSel.addEventListener(\"change\"", ACTIONS)

    def test_labels_are_translated(self):
        for key in ("思考档位", "自动（模型判断）", "该模型模板不支持思考开关"):
            self.assertIn('"' + key + '"', I18N)

    def test_effort_only_model_explains_missing_off(self):
        # 纯 effort 模板没有 off 档：必须告知操作者「关不掉」，而不是留白（审计 W2-10）
        self.assertIn("该模型只能调档位，不能关闭思考", FORM)
        self.assertIn('"该模型只能调档位，不能关闭思考"', I18N)


if __name__ == "__main__":
    unittest.main()
