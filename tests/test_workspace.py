# -*- coding: utf-8 -*-
"""工作区路径规范化的单元测试。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core.workspace import normalize_workspace  # noqa: E402


class NormalizeWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="panel-root-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))

    def test_empty_uses_root_workspace(self):
        path, note = normalize_workspace("", self.root, is_win=False)
        self.assertEqual(path, str(self.root / "workspace"))
        self.assertEqual(note, "")

    def test_relative_resolves_against_root(self):
        target = self.root / "sub"
        target.mkdir()
        path, note = normalize_workspace("sub", self.root, is_win=False)
        self.assertEqual(path, str(target.resolve()))
        self.assertEqual(note, "")

    def test_missing_dir_note(self):
        path, note = normalize_workspace("missing", self.root, is_win=False)
        self.assertTrue(path.endswith("missing"))
        self.assertIn("不存在", note)

    def test_windows_path_on_linux_note(self):
        path, note = normalize_workspace(r"D:\llama工作区", self.root, is_win=False)
        self.assertIn("Windows 路径", note)
        self.assertIn("Linux", note)
        self.assertTrue(path)

    def test_windows_path_on_windows_has_no_linux_note(self):
        _, note = normalize_workspace(r"D:\llama工作区", self.root, is_win=True)
        self.assertNotIn("Linux", note)

    def test_unknown_user_home_falls_back(self):
        # POSIX 下 `~不存在的账户` 会让 Path.expanduser() 抛 RuntimeError；
        # 这里用 mock 稳定复现（Windows 上也能跑），要求回退默认工作区并提示。
        with mock.patch.object(Path, "expanduser", side_effect=RuntimeError("no such user")):
            path, note = normalize_workspace("~no_such_user/ws", self.root, is_win=False)
        # 临时目录在 Windows CI 上可能是 8.3 短名（RUNNER~1），resolve() 会展开成长名；
        # 两边都规范化后再比较，避免「同一个目录、两种写法」的假失败。
        self.assertEqual(Path(path).resolve(), (self.root / "workspace").resolve())
        self.assertIn("回退", note)
        self.assertIn("~no_such_user/ws", note)


if __name__ == "__main__":
    unittest.main()
