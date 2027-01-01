# -*- coding: utf-8 -*-
"""真浏览器验证：控制台信任为 T1–T4 + 自定义，旧询问下拉已移除。

- 夹具为严格 T1（保证写工具审批测试稳定），pills 为 t1..t4/custom，无 trustAsk。
- 真实点击 T2 → POST /api/trust 只带 {model, trust} → refresh 后 trust=t2。
"""
import sys
import unittest
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase
except ImportError:  # discover -s tests 时测试目录在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase


class BrowserConsoleTrustLevelsCase(BrowserSmokeBase):
    def test_t_levels_visible_and_t2_saves_only_trust(self):
        self._reset()
        payload = self._run_smoke("console-redesign", "/")
        self.assertEqual(payload["errors"], [], payload["errors"])
        trust = payload["snapshot"]["trust"]
        self.assertEqual(trust["level"], "t1")
        self.assertEqual(trust["pills"], ["t1", "t2", "t3", "t4", "custom"])
        self.assertEqual(trust["trustAskPresent"], False)
        self.assertEqual(trust["customVisible"], False)
        self.assertGreaterEqual(trust["maxRounds"], 1)

        change = payload["behavior"]["trustChange"]
        self.assertTrue(change["calls"], "切 T 档应真实 POST /api/trust: %r" % (change,))
        body = change["calls"][-1]
        self.assertEqual(set(body.keys()), {"model", "trust"}, body)
        self.assertEqual(body["trust"], "t2", body)
        self.assertEqual(len(change["confirms"]), 1, "T1→T2 放宽应先确认一次")
        self.assertIn("放宽到", change["confirms"][0])
        self.assertEqual(change["after"], {"level": "t2", "customVisible": False})


if __name__ == "__main__":
    unittest.main()
