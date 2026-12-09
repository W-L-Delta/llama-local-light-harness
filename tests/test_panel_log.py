# -*- coding: utf-8 -*-
"""panel.log 轮转（审计 P2-9）：超过 2MB 改名成 panel.log.1，不能直接删。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import panelpaths  # noqa: E402


class LogRotateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-log-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.log_file = self.tmp / "panel.log"
        patches = [
            mock.patch.object(panelpaths, "LOG_FILE", self.log_file),
            mock.patch("builtins.print"),          # log() 会同时 print，测试里别刷屏
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_rotates_instead_of_deleting(self):
        filler = "x" * 1024
        self.log_file.write_text(filler * 2100, encoding="utf-8")   # > 2MB
        panelpaths.log("hello")
        backup = self.tmp / "panel.log.1"
        self.assertTrue(backup.exists(), "超限要改名保留，不能 unlink")
        self.assertEqual(backup.stat().st_size, 2100 * 1024)
        self.assertIn("hello", self.log_file.read_text(encoding="utf-8"))

    def test_small_log_not_rotated(self):
        self.log_file.write_text("old\n", encoding="utf-8")
        panelpaths.log("new line")
        self.assertFalse((self.tmp / "panel.log.1").exists())
        self.assertIn("new line", self.log_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
