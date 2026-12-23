# -*- coding: utf-8 -*-
"""真浏览器验证：控制台「询问」下拉在自定义档外面，标准档也能改，且只改 ask。

用户反馈：截图里的「询问 [只问高危]」应该放到外面来（之前只有自定义档能调）。
- 初始：临时面板默认为 standard 档；#trustAskRow 可见、值 kind；#trustCustom 隐藏。
- 真实 select change → POST /api/trust 只带 {model, ask:"risk"} → refresh 后
  trust_ask=risk、trust 仍 standard、下拉停在 risk、自定义限额区仍隐藏。
（后端单测见 test_trust_ask_override_2026_12_23.py；JS 行为见
 audit_console_2026_12_23.test.cjs / trust_ask_outside.test.cjs。）
"""
import sys
import unittest
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase
except ImportError:  # discover -s tests 时测试目录在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase


class BrowserConsoleTrustAskCase(BrowserSmokeBase):
    def test_ask_dropdown_visible_for_preset_and_saves_ask_only(self):
        self._reset()
        payload = self._run_smoke("console-redesign", "/")
        self.assertEqual(payload["errors"], [], payload["errors"])
        trust = payload["snapshot"]["trust"]
        self.assertEqual(trust, {
            "level": "standard", "ask": "kind",
            "askRowVisible": True, "customVisible": False,
        }, "标准档应看到询问下拉，但不显示自定义限额区")

        change = payload["behavior"]["trustChange"]
        self.assertTrue(change["calls"], "预设档改 ask 应真实 POST /api/trust: %r" % (change,))
        body = change["calls"][-1]
        self.assertEqual(set(body.keys()), {"model", "ask"}, body)
        self.assertEqual(body["ask"], "risk", body)
        self.assertEqual(change["after"], {
            "level": "standard", "ask": "risk", "select": "risk", "customVisible": False,
        }, "改 ask 后等级仍 standard、下拉停在 risk、自定义限额区仍隐藏")


if __name__ == "__main__":
    unittest.main()
