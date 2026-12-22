# -*- coding: utf-8 -*-
"""越界确认要显示真实目标（resolve 后），而不是提问方/模型写的相对路径。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import approval  # noqa: E402


class OutsidePathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="outside-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()

    def test_relative_escape_is_resolved(self):
        paths = approval._outside_paths("write_file", {"path": "../secret.txt"}, str(self.ws))
        self.assertEqual(len(paths), 1)
        self.assertTrue(paths[0].endswith("secret.txt"))
        self.assertNotIn("..", paths[0])

    def test_inside_path_has_no_outside_paths(self):
        self.assertEqual(approval._outside_paths("write_file", {"path": "a.txt"}, str(self.ws)), [])

    def test_non_write_tools_are_ignored(self):
        self.assertEqual(approval._outside_paths("read_file", {"path": "../x"}, str(self.ws)), [])

    def test_check_reason_contains_real_path(self):
        with mock.patch.object(approval, "_ask_mode", lambda role: "never"):
            info = approval.check("c", "write_file", {"path": "../secret.txt"},
                                  "full", "", str(self.ws))
        self.assertTrue(info.get("outside"))
        self.assertIn("secret.txt", info.get("reason", ""))
        self.assertTrue(info.get("outside_paths"))


if __name__ == "__main__":
    unittest.main()
