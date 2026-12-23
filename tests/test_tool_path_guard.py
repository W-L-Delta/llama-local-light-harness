# -*- coding: utf-8 -*-
"""路径边界：符号链接逃逸必须被识破，且错误要变成工具错误而不是 500。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from core.paths import resolve_path  # noqa: E402


class ResolvePathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="paths-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.out = self.tmp / "outside"
        (self.ws / "sub").mkdir(parents=True)
        self.out.mkdir()
        (self.out / "secret.txt").write_text("secret", encoding="utf-8")

    def test_relative_escape_is_rejected(self):
        with self.assertRaises(PermissionError):
            resolve_path(str(self.ws), "../outside/secret.txt")

    def test_full_level_may_escape(self):
        p = resolve_path(str(self.ws), "../outside/secret.txt", allow_outside=True)
        self.assertTrue(str(p).endswith("secret.txt"))

    def test_symlink_escape_is_rejected(self):
        link = self.ws / "link"
        try:
            os.symlink(self.out, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不允许创建符号链接")
        with self.assertRaises(PermissionError):
            resolve_path(str(self.ws), "link/secret.txt")

    def test_inside_path_still_works(self):
        p = resolve_path(str(self.ws), "sub/file.txt")
        self.assertTrue(str(p).endswith("file.txt"))


class ExecToolGuardTest(unittest.TestCase):
    def test_path_error_becomes_tool_error(self):
        ws = Path(tempfile.mkdtemp(prefix="guard-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(ws, ignore_errors=True))
        payload = {"name": "read", "args": {"path": "x"}, "level": "read",
                   "workspace": str(ws), "role": "", "conv": "c"}
        # 默认 [tools] workspace 指向这个临时目录，让白名单放行后走到路径拦截那一步。
        state = {"level": "read", "workspace": str(ws)}
        with mock.patch.object(ctl, "tools_state", return_value=state), \
                mock.patch.object(ctl.local_tools, "run",
                                  side_effect=PermissionError("路径越界：../x")), \
                mock.patch.object(ctl, "log", lambda *a, **k: None):
            out = ctl.exec_tool(payload)
        self.assertFalse(out.get("ok"))
        self.assertIn("路径越界", out.get("error", ""))
        self.assertIn("工作区", out.get("hint", ""))


if __name__ == "__main__":
    unittest.main()
