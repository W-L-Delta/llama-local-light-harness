# -*- coding: utf-8 -*-
"""对话页两处样式回归：
1. 思考框的 div.body 以前误吃 `.row .body` 的 max-width:78% + flex 约束，比正文窄；
2. 流式回答时模型下拉被禁用，`.top select:disabled{opacity:.5}` 比隐藏原生 select 的
   `.tlsel > select{opacity:0}` 更具体，把原生 select 画成左上角带箭头的小框。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")


def rule_body(css, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    return m.group(1) if m else ""


class ChatThinkingLayoutTest(unittest.TestCase):
    def test_message_body_rule_only_matches_direct_child(self):
        self.assertNotRegex(CSS, r"\.row\s+\.body\s*\{", "后代选择器会再次套到 details.think .body")
        self.assertRegex(CSS, r"\.row\s*>\s*\.body\s*\{")

    def test_thinking_body_fills_the_bubble(self):
        body = rule_body(CSS, "details.think .body")
        self.assertIn("max-width:none", body)
        self.assertIn("display:block", body)


class DisabledModelSelectTest(unittest.TestCase):
    def test_disabled_hidden_select_cannot_reappear_as_a_small_box(self):
        self.assertIn(".tlsel > select:disabled{opacity:0}", CSS)
        # 隐藏规则必须赢过 `.top select:disabled` 的 opacity:.5
        base = rule_body(CSS, ".tlsel > select")
        self.assertIn("opacity:0", base)
        self.assertIn("padding:0", base)
        self.assertIn("border:0", base)
        self.assertLess(CSS.index(".top select:disabled"), CSS.index(".tlsel > select:disabled"))


if __name__ == "__main__":
    unittest.main()
