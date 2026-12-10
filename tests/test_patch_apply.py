# -*- coding: utf-8 -*-
"""unified diff 应用器（apply_patch 的核心）：正确应用 + 严格拒绝错位。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.patch import PatchError, apply_unified  # noqa: E402

BASE = "alpha\nbeta\ngamma\ndelta\n"


class ApplyUnifiedTest(unittest.TestCase):
    def test_single_replacement(self):
        diff = "@@ -2,1 +2,1 @@\n-beta\n+BETA\n"
        self.assertEqual(apply_unified(BASE, diff), "alpha\nBETA\ngamma\ndelta\n")

    def test_multi_hunk(self):
        diff = ("@@ -1,1 +1,2 @@\n alpha\n+added\n"
                "@@ -4,1 +5,1 @@\n-delta\n+DELTA\n")
        self.assertEqual(apply_unified(BASE, diff), "alpha\nadded\nbeta\ngamma\nDELTA\n")

    def test_context_mismatch_is_rejected(self):
        diff = "@@ -2,1 +2,1 @@\n-zzz\n+BETA\n"
        with self.assertRaises(PatchError) as ctx:
            apply_unified(BASE, diff)
        self.assertIn("第 2 行", str(ctx.exception))

    def test_bad_hunk_header(self):
        with self.assertRaises(PatchError):
            apply_unified(BASE, "not a patch\n")

    def test_empty_patch_is_rejected(self):
        with self.assertRaises(PatchError):
            apply_unified(BASE, "   \n")

    def test_headers_are_ignored(self):
        diff = "--- a/x\n+++ b/x\n@@ -3,1 +3,1 @@\n-gamma\n+Gamma\n"
        self.assertEqual(apply_unified(BASE, diff), "alpha\nbeta\nGamma\ndelta\n")

    def test_trailing_newline_preserved(self):
        diff = "@@ -2,1 +2,1 @@\n-beta\n+BETA\n"
        self.assertTrue(apply_unified(BASE, diff).endswith("\n"))
        self.assertFalse(apply_unified(BASE.rstrip("\n"), diff).endswith("\n"))

    def test_crlf_file_is_matched_and_preserved(self):
        crlf = "alpha\r\nbeta\r\ngamma\r\n"
        out = apply_unified(crlf, "@@ -2,1 +2,1 @@\n-beta\n+BETA\n")
        self.assertEqual(out, "alpha\r\nBETA\r\ngamma\r\n")

    def test_pure_insert_hunks_use_after_line_semantics(self):
        # unified diff 的 -N,0 表示「第 N 行之后插入」，-0,0 是文件开头
        self.assertEqual(apply_unified(BASE, "@@ -0,0 +1,1 @@\n+new\n"),
                         "new\nalpha\nbeta\ngamma\ndelta\n")
        self.assertEqual(apply_unified(BASE, "@@ -2,0 +3,1 @@\n+x\n"),
                         "alpha\nbeta\nx\ngamma\ndelta\n")
        self.assertEqual(apply_unified(BASE, "@@ -4,0 +5,1 @@\n+tail\n"),
                         "alpha\nbeta\ngamma\ndelta\ntail\n")

    def test_mixed_line_endings_are_refused(self):
        mixed = "alpha\r\nbeta\ngamma\r\n"
        with self.assertRaises(PatchError) as ctx:
            apply_unified(mixed, "@@ -1,1 +1,1 @@\n-alpha\n+A\n")
        self.assertIn("混用", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
