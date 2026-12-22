# -*- coding: utf-8 -*-
"""工具文档与英文描述：每个工具都要有文档段落和英文短描述。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402

DOC = (ROOT / "docs" / "TOOLS.md").read_text(encoding="utf-8")


class ToolDocsTest(unittest.TestCase):
    def test_every_tool_is_documented(self):
        for t in tools.TOOLS:
            self.assertIn("`%s`" % t["name"], DOC, t["name"])

    def test_every_tool_has_english_description(self):
        for t in tools.TOOLS:
            en = tools.DESC_EN.get(t["name"], "")
            self.assertTrue(en, t["name"])
            self.assertRegex(en, r"^[A-Za-z]")

    def test_catalog_exposes_english_desc(self):
        cat = {t["name"]: t for t in tools.catalog("write")}
        self.assertTrue(cat["apply_patch"]["desc_en"])
        self.assertTrue(cat["todo_write"]["desc_en"])

    def test_apply_patch_limits_are_documented(self):
        for line in ("纯新增补丁", "UTF-8", "混合 CRLF/LF", "整单拒绝"):
            self.assertIn(line, DOC, line)

    def test_todo_semantics_are_documented(self):
        for line in ("每个**会话**一份", "base_version", ".bad-", "90 天"):
            self.assertIn(line, DOC, line)


if __name__ == "__main__":
    unittest.main()
