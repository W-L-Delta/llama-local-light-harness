# -*- coding: utf-8 -*-
"""工具路径解析/越界校验的单元测试。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core.paths import inside, normalize_raw, resolve_path  # noqa: E402


class ResolvePathTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix="panel-paths-"))
        self.root = base / "workspace"
        self.root.mkdir()
        self.outside = base / "outside"
        self.outside.mkdir()
        (self.root / "a.txt").write_text("a", encoding="utf-8")
        (self.outside / "b.txt").write_text("b", encoding="utf-8")
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))

    def test_relative_inside(self):
        self.assertEqual(resolve_path(str(self.root), "a.txt"), self.root / "a.txt")

    def test_absolute_inside(self):
        self.assertEqual(resolve_path(str(self.root), str(self.root / "a.txt")), self.root / "a.txt")

    def test_parent_escape_denied(self):
        with self.assertRaises(PermissionError):
            resolve_path(str(self.root), "../outside/b.txt")

    def test_absolute_outside_denied(self):
        with self.assertRaises(PermissionError):
            resolve_path(str(self.root), str(self.outside / "b.txt"))

    def test_full_permission_allows_outside(self):
        got = resolve_path(str(self.root), str(self.outside / "b.txt"), allow_outside=True)
        self.assertEqual(got, self.outside / "b.txt")

    def test_quoted_path(self):
        self.assertEqual(resolve_path(str(self.root), '"a.txt"'), self.root / "a.txt")

    def test_normalize_raw_is_shared_spelling(self):
        self.assertEqual(normalize_raw('  "a.txt"  '), "a.txt")
        self.assertEqual(normalize_raw(None), "")
        # 审批层必须和 resolve_path 用同一种引号归一化：带引号的绝对越界路径仍须拒绝。
        with self.assertRaises(PermissionError):
            resolve_path(str(self.root), f'"{self.outside / "b.txt"}"')

    def test_inside(self):
        self.assertTrue(inside(self.root, self.root / "a.txt"))
        self.assertFalse(inside(self.root, self.outside / "b.txt"))

    def test_inside_lexical_rejects_sibling(self):
        self.assertFalse(inside(self.root, self.outside / "b.txt", resolve=False))

    def test_inside_lexical_vs_resolved_on_symlink(self):
        """纯词法模式与解析模式的差别必须明确：受保护目录检查依赖前者。"""
        link_dir = self.root / "linkdir"
        try:
            os.symlink(self.outside, link_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        child = link_dir / "b.txt"
        self.assertFalse(inside(self.root, child), "解析模式应看穿符号链接")
        self.assertTrue(inside(self.root, child, resolve=False), "词法模式只看字面路径")

    def test_inside_lexical_vs_resolved_on_dotdot(self):
        """不依赖符号链接也能证明两种模式不同：词法不会折叠 `..`。"""
        sneaky = self.root / ".." / "outside" / "b.txt"
        self.assertFalse(inside(self.root, sneaky), "解析模式会折叠 .. 看穿越界")
        self.assertTrue(inside(self.root, sneaky, resolve=False), "词法模式只看字面前缀")

    def test_inside_nonexistent_path(self):
        self.assertTrue(inside(self.root, self.root / "not-created-yet.txt"))
        self.assertTrue(inside(self.root, self.root / "not-created-yet.txt", resolve=False))

    def test_symlink_escape_denied(self):
        link = self.root / "link-out"
        try:
            os.symlink(self.outside / "b.txt", link)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        with self.assertRaises(PermissionError):
            resolve_path(str(self.root), "link-out")


if __name__ == "__main__":
    unittest.main()
