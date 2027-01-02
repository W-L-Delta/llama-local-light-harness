# -*- coding: utf-8 -*-
"""结构化 Git 工具：只读检查、提交、分支、克隆参数与工作区边界。"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_git as tg  # noqa: E402


class GitToolsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "repo"
        self.ws.mkdir()
        self._git("init", "-q")
        self._git("config", "user.email", "t@example.invalid")
        self._git("config", "user.name", "TLH Test")
        (self.ws / "a.txt").write_text("one\n", encoding="utf-8")

    def _git(self, *args):
        proc = subprocess.run(["git", *args], cwd=self.ws, capture_output=True,
                              text=True, encoding="utf-8", timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        return proc.stdout

    def test_status_commit_log_and_show(self):
        status = tg._tool_git_inspect({"action": "status"}, str(self.ws), "write")
        self.assertIn("a.txt", status)
        committed = tg._tool_git_commit({"message": "add a", "all": True}, str(self.ws), "write")
        self.assertNotIn("失败", committed)
        log = tg._tool_git_inspect({"action": "log", "limit": 5}, str(self.ws), "write")
        self.assertIn("add a", log)
        show = tg._tool_git_inspect({"action": "show", "rev": "HEAD", "patch": True},
                                    str(self.ws), "write")
        self.assertIn("+one", show)

    def test_commit_requires_staged_changes(self):
        out = tg._tool_git_commit({"message": "nothing"}, str(self.ws), "write")
        self.assertFalse(out["ok"])
        self.assertIn("没有已暂存", out["error"])

    def test_branch_create_switch_and_reject_bad_names(self):
        out = tg._tool_git_branch({"action": "create", "name": "feature/x"},
                                  str(self.ws), "write")
        self.assertNotIn("失败", out)
        self.assertIn("feature/x", tg._tool_git_branch({"action": "list"}, str(self.ws), "write"))
        bad = tg._tool_git_branch({"action": "create", "name": "bad..name"},
                                  str(self.ws), "write")
        self.assertFalse(bad["ok"])
        out = tg._tool_git_inspect({"action": "diff", "rev": "HEAD"}, str(self.ws), "write")
        self.assertNotIn("失败", out)

    def test_rejects_cwd_outside_workspace(self):
        out = tg._tool_git_inspect({"action": "status", "cwd": str(Path(self.tmp.name).parent)},
                                   str(self.ws), "full")
        self.assertFalse(out["ok"])
        self.assertIn("越界", out["error"])

    def test_clone_only_public_http_without_credentials(self):
        for url in ("file:///C:/repo", "https://x:y@example.com/r.git", "ftp://example.com/r"):
            with self.subTest(url=url):
                out = tg._tool_git_clone({"url": url, "dest": "clone"}, str(self.ws), "full")
                self.assertFalse(out["ok"])
        self.assertTrue(tg._valid_branch("feature/a-1"))
        self.assertFalse(tg._valid_branch("-x"))
        self.assertFalse(tg._valid_branch("a..b"))

    def test_clone_success_is_mocked_and_uses_safe_args(self):
        seen = {}

        def fake_run(cwd, args, *, timeout=30, extra_env=None):
            seen["cwd"] = cwd
            seen["args"] = args
            dest = Path(args[-1])
            dest.mkdir()
            return 0, "cloned"

        with mock.patch.object(tg.net, "safe_url", side_effect=lambda x: x), \
                mock.patch.object(tg, "_run", side_effect=fake_run):
            out = tg._tool_git_clone({"url": "https://example.com/a.git", "dest": "clone",
                                      "depth": 2}, str(self.ws), "full")
        self.assertNotIn("失败", out)
        self.assertIn("--depth", seen["args"])
        self.assertIn("2", seen["args"])
        self.assertIn("--no-recurse-submodules", seen["args"])
        self.assertEqual(seen["cwd"], self.ws)


if __name__ == "__main__":
    unittest.main()
