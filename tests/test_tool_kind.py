# -*- coding: utf-8 -*-
"""工具分类单一来源（审计 S1/Q3）：后端 catalog 下发 kind，前端不再维护第二份。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
from core import approval  # noqa: E402


class ToolKindTest(unittest.TestCase):
    def test_every_tool_has_a_kind(self):
        names = {t["name"] for t in tools.TOOLS}
        self.assertEqual(names, set(tools.TOOL_KIND))

    def test_catalog_carries_the_same_kind(self):
        for item in tools.catalog("full"):
            self.assertEqual(item["kind"], tools.TOOL_KIND.get(item["name"], "other"))

    def test_approval_uses_the_shared_map(self):
        # 不允许再有一份独立映射：以前 approval 与前端各改一半会漂移
        self.assertIs(approval._TOOL_KIND, tools.TOOL_KIND)
        for name in tools.TOOL_KIND:
            self.assertEqual(approval._kind(name), tools.TOOL_KIND[name])

    def test_frontend_has_no_independent_map(self):
        src = (ROOT / "web" / "assets" / "chat" / "tools-policy.js").read_text(encoding="utf-8")
        self.assertNotIn("const TOOL_KIND", src)
        self.assertNotIn("window.TOOL_KIND", src)
        self.assertIn("meta && meta.kind", src)


if __name__ == "__main__":
    unittest.main()
