# -*- coding: utf-8 -*-
"""search_text：旧 grep 正则与旧 search_codebase 多词检索的统一入口。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from tools_search import _tool_search_text  # noqa: E402


class SearchTextCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        (self.ws / "a.py").write_text("alpha beta\nfoo bar\n", encoding="utf-8")
        (self.ws / "b.txt").write_text("alpha only\n", encoding="utf-8")

    def test_multiword_query_uses_same_line_and_include(self):
        out = _tool_search_text({"query": "alpha beta", "include": "*.py"}, str(self.ws), "read")
        self.assertIn("a.py", out)
        self.assertNotIn("b.txt", out)
        self.assertIn("alpha beta", out)

    def test_regex_and_legacy_pattern_alias(self):
        out = _tool_search_text({"pattern": r"foo\s+bar"}, str(self.ws), "read")
        self.assertIn("foo bar", out)
        out = _tool_search_text({"query": "alpha|foo", "regex": True}, str(self.ws), "read")
        self.assertIn("a.py", out)

    def test_empty_or_bad_regex_is_actionable(self):
        out = _tool_search_text({}, str(self.ws), "read")
        self.assertFalse(out["ok"])
        self.assertEqual(out["tool"], "search_text")
        out = _tool_search_text({"query": "(", "regex": True}, str(self.ws), "read")
        self.assertFalse(out["ok"])
        self.assertEqual(out["tool"], "search_text")
        self.assertIn("正则", out["error"])


if __name__ == "__main__":
    unittest.main()
