# -*- coding: utf-8 -*-
"""apply_patch 接入工具表：write 级、可批准、真实落盘、失败不改文件。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402


class RegistryTest(unittest.TestCase):
    def test_kind_and_catalog(self):
        self.assertEqual(tools.TOOL_KIND.get("apply_patch"), "write")
        names = [t["name"] for t in tools.catalog("write")]
        self.assertIn("apply_patch", names)
        entry = next(t for t in tools.TOOLS if t["name"] == "apply_patch")
        self.assertTrue(entry["approval"])
        self.assertEqual(sorted(entry["params"]["required"]), ["patch", "path"])

    def test_read_level_does_not_offer_it(self):
        # tools_for(level) 才是「该级别可用」的过滤结果；catalog 是完整目录
        offered = json.dumps(tools.tools_for("read"), ensure_ascii=False)
        self.assertNotIn("apply_patch", offered)


class RunTest(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="apply-patch-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.ws, ignore_errors=True))
        self.f = self.ws / "a.txt"
        self.f.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")

    def test_applies_multi_hunk(self):
        diff = ("@@ -1,1 +1,2 @@\n alpha\n+added\n"
                "@@ -3,1 +4,1 @@\n-gamma\n+GAMMA\n")
        res = tools.run("apply_patch", {"path": "a.txt", "patch": diff}, "write", str(self.ws))
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(self.f.read_text(encoding="utf-8"), "alpha\nadded\nbeta\nGAMMA\n")

    def test_mismatch_leaves_file_untouched(self):
        before = self.f.read_text(encoding="utf-8")
        res = tools.run("apply_patch", {"path": "a.txt",
                                       "patch": "@@ -2,1 +2,1 @@\n-zzz\n+X\n"},
                        "write", str(self.ws))
        self.assertFalse(res.get("ok"))
        self.assertIn("补丁未应用", res.get("error", ""))
        self.assertEqual(self.f.read_text(encoding="utf-8"), before)

    def test_missing_file_is_an_error(self):
        res = tools.run("apply_patch", {"path": "nope.txt", "patch": "@@ -1,1 +1,1 @@\n-a\n+b\n"},
                        "write", str(self.ws))
        self.assertFalse(res.get("ok"))
        self.assertIn("文件不存在", res.get("error", ""))

    def test_bom_is_preserved(self):
        self.f.write_bytes(b"\xef\xbb\xbfalpha\nbeta\n")
        res = tools.run("apply_patch", {"path": "a.txt",
                                       "patch": "@@ -2,1 +2,1 @@\n-beta\n+BETA\n"},
                        "write", str(self.ws))
        self.assertTrue(res.get("ok"), res)
        self.assertTrue(self.f.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"BETA", self.f.read_bytes())

    def test_non_utf8_is_refused_not_transcoded(self):
        raw = b"caf\xe9\n"          # latin-1，不是 UTF-8
        self.f.write_bytes(raw)
        res = tools.run("apply_patch", {"path": "a.txt",
                                       "patch": "@@ -1,1 +1,1 @@\n-cafe\n-bar\n"},
                        "write", str(self.ws))
        self.assertFalse(res.get("ok"))
        self.assertIn("不是 UTF-8", res.get("error", ""))
        self.assertEqual(self.f.read_bytes(), raw)

    def test_creates_file_with_a_pure_add_patch(self):
        new = self.ws / "new.txt"
        diff = "@@ -0,0 +1,2 @@\n+hello\n+world\n"
        res = tools.run("apply_patch", {"path": "new.txt", "patch": diff}, "write", str(self.ws))
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(new.read_text(encoding="utf-8"), "hello\nworld\n")

    def test_non_add_patch_does_not_create(self):
        res = tools.run("apply_patch", {"path": "nope.txt",
                                       "patch": "@@ -1,1 +1,1 @@\n-a\n+b\n"},
                        "write", str(self.ws))
        self.assertFalse(res.get("ok"))
        self.assertFalse((self.ws / "nope.txt").exists())


if __name__ == "__main__":
    unittest.main()
