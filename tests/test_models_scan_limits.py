# -*- coding: utf-8 -*-
"""模型扫描的深度/数量上限（审计 P2-6）。

`?dir=C:\\` 这类请求以前会让 handler 线程 rglob 全盘；现在最多下钻 3 层、
最多收集 5000 个 gguf，超了用 truncated 标记告诉前端。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from modelcards import MAX_SCAN_DEPTH, MAX_SCAN_FILES, _walk_gguf, scan_models  # noqa: E402


class WalkGgufTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scan-depth-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_depth_is_bounded(self):
        shallow = self.tmp / "top.gguf"
        shallow.write_text("x", encoding="utf-8")
        deep_dir = self.tmp
        for i in range(MAX_SCAN_DEPTH + 1):
            deep_dir = deep_dir / f"d{i}"
        deep_dir.mkdir(parents=True)
        (deep_dir / "too-deep.gguf").write_text("x", encoding="utf-8")

        names = {p.name for p in _walk_gguf(self.tmp)}
        self.assertIn("top.gguf", names)
        self.assertNotIn("too-deep.gguf", names, f"超过 {MAX_SCAN_DEPTH} 层不该再下钻")

    def test_only_gguf(self):
        (self.tmp / "a.gguf").write_text("x", encoding="utf-8")
        (self.tmp / "b.bin").write_text("x", encoding="utf-8")
        self.assertEqual([p.name for p in _walk_gguf(self.tmp)], ["a.gguf"])


class ScanModelsLimitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scan-limit-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.scan = self.tmp / "scan"
        self.scan.mkdir()

    def _scan(self, extra=None, max_files=None):
        patches = [
            mock.patch("modelcards.ROOT", self.tmp),
            mock.patch("modelcards.build_models", return_value={}),
            mock.patch("modelcards.all_roles", return_value={}),
        ]
        if max_files is not None:
            patches.append(mock.patch("modelcards.MAX_SCAN_FILES", max_files))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return scan_models({}, extra_dirs=extra if extra is not None else [self.scan])

    def test_truncated_flag(self):
        for i in range(3):
            (self.scan / f"m{i}.gguf").write_text("x", encoding="utf-8")
        result = self._scan(max_files=2)
        self.assertEqual(len(result["files"]), 2)
        self.assertTrue(result["truncated"], "超过上限必须显式标记，不能悄悄丢")

    def test_not_truncated_when_under_limit(self):
        (self.scan / "m0.gguf").write_text("x", encoding="utf-8")
        result = self._scan(max_files=MAX_SCAN_FILES)
        self.assertEqual(len(result["files"]), 1)
        self.assertFalse(result["truncated"])


if __name__ == "__main__":
    unittest.main()
