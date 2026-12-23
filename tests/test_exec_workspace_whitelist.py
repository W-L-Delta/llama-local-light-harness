# -*- coding: utf-8 -*-
"""ctl.exec_tool 的 workspace 白名单：只接受已配置工作区根之内的目录。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402


class ExecWorkspaceWhitelistTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="exec-ws-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.default_ws = self.tmp / "default"
        self.session_ws = self.tmp / "session"
        self.root_ws = self.tmp / "root"
        self.other = self.tmp / "other"
        for d in (self.default_ws, self.session_ws, self.root_ws, self.other):
            d.mkdir()
        self.index = {
            "settings": {"rootWorkspace": str(self.root_ws)},
            "workspaces": [
                {"id": "w1", "folder": str(self.session_ws)},
                {"id": "w2", "folder": ""},
                "bad-entry",
            ],
        }
        self.local_calls = []
        self.sandbox_calls = []
        patches = [
            mock.patch.object(ctl, "tools_state",
                              return_value={"level": "full", "workspace": str(self.default_ws)}),
            mock.patch.object(ctl, "parse_conf", return_value={}),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "run", side_effect=self._local_run),
            mock.patch.object(ctl.sandbox, "run_tool", side_effect=self._sandbox_run),
            mock.patch.object(ctl.panelsess, "load_index", side_effect=lambda: self.index),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _local_run(self, name, args, level, ws, web_ok=None):
        self.local_calls.append(ws)
        return {"ok": True, "tool": name, "output": "local"}

    def _sandbox_run(self, name, args, workspace, permission, **kwargs):
        self.sandbox_calls.append(workspace)
        return {"ok": True, "tool": name, "output": "sandbox"}

    def _payload(self, workspace):
        return {"name": "read_file", "args": {"path": "x.txt"}, "level": "read",
                "workspace": str(workspace), "role": "", "conv": "c1"}

    def _run(self, workspace):
        self.local_calls.clear()
        self.sandbox_calls.clear()
        return ctl.exec_tool(self._payload(workspace))

    def _assert_ran(self, result):
        self.assertTrue(result.get("ok"), result)
        self.assertTrue(self.sandbox_calls or self.local_calls, "合法工作区应真正进入执行面")

    def _assert_rejected(self, result, workspace):
        self.assertFalse(result.get("ok"), result)
        self.assertEqual(result.get("tool"), "read_file")
        error = result.get("error", "")
        self.assertIn("工作区不在已配置的工作区根列表中", error)
        self.assertIn(str(Path(workspace).resolve()), error)
        self.assertEqual(result.get("hint"),
                         "在聊天页重新选择工作区，或到控制台把 [tools] workspace 指向该目录")
        self.assertEqual(self.sandbox_calls, [], "白名单拒绝必须发生在调用沙箱之前")
        self.assertEqual(self.local_calls, [], "白名单拒绝不能回落到本地执行")

    def test_default_root_and_subdirectory_allowed(self):
        sub = self.default_ws / "sub"
        sub.mkdir()
        r = self._run(self.default_ws)
        self._assert_ran(r)
        self.assertEqual(self.sandbox_calls + self.local_calls, [str(self.default_ws.resolve())])
        r = self._run(sub)
        self._assert_ran(r)
        self.assertEqual(self.sandbox_calls + self.local_calls, [str(sub.resolve())])

    def test_session_index_workspace_and_subdirectory_allowed(self):
        sub = self.session_ws / "sub"
        sub.mkdir()
        for ws in (self.session_ws, sub):
            r = self._run(ws)
            self._assert_ran(r)

    def test_root_workspace_and_subdirectory_allowed(self):
        sub = self.root_ws / "sub"
        sub.mkdir()
        for ws in (self.root_ws, sub):
            r = self._run(ws)
            self._assert_ran(r)

    def test_root_workspace_alone_authorizes(self):
        self.index["workspaces"] = []
        r = self._run(self.root_ws)
        self._assert_ran(r)

    def test_session_workspace_alone_authorizes(self):
        self.index["settings"]["rootWorkspace"] = ""
        r = self._run(self.session_ws)
        self._assert_ran(r)

    def test_unconfigured_directory_is_rejected_before_sandbox(self):
        r = self._run(self.other)
        self._assert_rejected(r, self.other)

    def test_sibling_with_same_prefix_is_rejected(self):
        sibling = self.tmp / "session-evil"
        sibling.mkdir()
        r = self._run(sibling)
        self._assert_rejected(r, sibling)

    def test_dotdot_escape_is_resolved_then_rejected(self):
        sneaky = self.session_ws / ".." / "other"
        r = self._run(sneaky)
        self._assert_rejected(r, sneaky)
        self.assertEqual(self.sandbox_calls, [])
        # 根内绕一圈回到已配置目录仍然合法（两边都 resolve 后再比较）。
        inside = self.session_ws / "sub" / ".."
        (self.session_ws / "sub").mkdir()
        r = self._run(inside)
        self._assert_ran(r)
        self.assertEqual(self.sandbox_calls + self.local_calls, [str(self.session_ws.resolve())])

    def test_symlink_escaping_configured_root_is_rejected(self):
        link = self.session_ws / "link"
        try:
            os.symlink(self.other, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不允许创建符号链接")
        r = self._run(link)
        self._assert_rejected(r, link)

    @unittest.skipUnless(os.name == "nt", "Windows 路径大小写不敏感")
    def test_windows_case_difference_is_accepted(self):
        r = self._run(str(self.session_ws).upper())
        self._assert_ran(r)

    def test_missing_relative_and_file_paths_keep_old_errors(self):
        cases = [
            ("relative-dir", "工作区必须是绝对路径"),
            (self.default_ws / "nope", "工作区目录不存在"),
        ]
        for ws, expected in cases:
            self.local_calls.clear()
            self.sandbox_calls.clear()
            r = ctl.exec_tool(self._payload(ws))
            self.assertFalse(r.get("ok"), r)
            self.assertIn(expected, r.get("error", ""))
            self.assertEqual(self.sandbox_calls, [])
            self.assertEqual(self.local_calls, [])
        blocker = self.default_ws / "not-a-dir.txt"
        blocker.write_text("x", encoding="utf-8")
        r = self._run(blocker)
        self.assertFalse(r.get("ok"), r)
        self.assertIn("工作区目录不存在", r.get("error", ""))
        self.assertEqual(self.sandbox_calls, [])
        self.assertEqual(self.local_calls, [])

    def test_missing_or_corrupt_index_falls_back_to_default_root_only(self):
        bad_indexes = [
            None,
            {},
            {"settings": "oops", "workspaces": [None, 5, {"folder": None}, {"folder": "relative/dir"}]},
        ]
        for bad in bad_indexes:
            with mock.patch.object(ctl.panelsess, "load_index", return_value=bad):
                r = self._run(self.default_ws)
                self._assert_ran(r)
                r = self._run(self.other)
                self._assert_rejected(r, self.other)
        with mock.patch.object(ctl.panelsess, "load_index", side_effect=OSError("索引损坏")):
            r = self._run(self.default_ws)
            self._assert_ran(r)
            r = self._run(self.other)
            self._assert_rejected(r, self.other)

    def test_omitted_workspace_uses_configured_default(self):
        payload = self._payload(self.default_ws)
        payload.pop("workspace")
        r = ctl.exec_tool(payload)
        self._assert_ran(r)


if __name__ == "__main__":
    unittest.main()
