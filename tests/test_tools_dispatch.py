# -*- coding: utf-8 -*-
"""tools.run() 分发拆分 + shell 启动参数（2026-12-14 审计收口）。

* run() 不再是长 if/elif：每个工具一个 handler，HANDLERS 与 BY_NAME 一一对应；
* Linux shell 不再用登录 shell（bash -lc）：不加载账户 profile，避免改 PATH/cwd 或
  用同名 shell 函数绕过 allow_commands；Windows 侧保持 -NoProfile。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import todo as todo_mod  # noqa: E402
import tools  # noqa: E402
import tools_catalog  # noqa: E402


class ShellArgvTest(unittest.TestCase):
    def test_linux_is_non_login_non_interactive_shell(self):
        with mock.patch.object(tools, "IS_WIN", False):
            argv = tools._shell_argv("echo hi")
        self.assertEqual(argv, ["bash", "--noprofile", "--norc", "-c", "echo hi"])
        self.assertNotIn("-lc", argv)
        self.assertNotIn("-l", argv)

    def test_windows_falls_back_to_windows_powershell(self):
        with mock.patch.object(tools, "IS_WIN", True), \
             mock.patch.object(tools, "_powershell_exe", return_value="powershell.exe"):
            argv = tools._shell_argv("dir")
        self.assertEqual(argv, ["powershell.exe", "-NoProfile", "-NonInteractive",
                                "-Command", "dir"])

    def test_windows_prefers_pwsh_without_profile(self):
        with mock.patch.object(tools, "IS_WIN", True), \
             mock.patch.object(tools, "_powershell_exe", return_value=r"C:\Apps\pwsh.exe"):
            argv = tools._shell_argv("dir")
        self.assertEqual(argv, [r"C:\Apps\pwsh.exe", "-NoProfile", "-NonInteractive",
                                "-Command", "dir"])

    def test_powershell_exe_prefers_portable_and_which_then_falls_back(self):
        with mock.patch.object(tools, "IS_WIN", True), \
             mock.patch.object(tools, "_powershell_candidates", return_value=[r"C:\Local\pwsh.exe"]), \
             mock.patch.object(tools.os.path, "isfile", return_value=True), \
             mock.patch.object(tools.shutil, "which", return_value=r"C:\Apps\pwsh.exe"):
            self.assertEqual(tools._powershell_exe(), r"C:\Local\pwsh.exe")
        with mock.patch.object(tools, "IS_WIN", True), \
             mock.patch.object(tools, "_powershell_candidates", return_value=[]), \
             mock.patch.object(tools.shutil, "which", return_value=r"C:\Apps\pwsh.exe"):
            self.assertEqual(tools._powershell_exe(), r"C:\Apps\pwsh.exe")
        with mock.patch.object(tools, "IS_WIN", True), \
             mock.patch.object(tools, "_powershell_candidates", return_value=[]), \
             mock.patch.object(tools.shutil, "which", return_value=None):
            self.assertEqual(tools._powershell_exe(), "powershell.exe")

    def test_shell_description_documents_sandbox_environment_and_exit_semantics(self):
        entry = next(t for t in tools_catalog.TOOLS if t["name"] == "run_command")
        zh, en = entry["desc"], tools_catalog.DESC_EN["run_command"]
        for desc in (zh, en):
            self.assertIn("L2/L3", desc)
            self.assertIn("exit", desc)
            self.assertIn("try-catch", desc)
        self.assertIn("请检查命令输出", zh)
        self.assertIn("check the output", en)
        if tools_catalog.IS_WIN:
            for desc in (zh, en):
                self.assertIn("curl", desc)
                self.assertIn("node/git", desc)
                self.assertIn("PowerShell", desc)
                self.assertIn("pwsh", desc)
                self.assertIn("&&", desc)
                self.assertIn("5.1", desc)


class SandboxTempVisibilityTest(unittest.TestCase):
    """沙箱自己的 .tlh-sandbox-* 临时目录不能出现在模型可见的文件工具结果里。"""

    def test_list_glob_grep_hide_sandbox_temp_dirs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "visible.txt").write_text("needle visible", encoding="utf-8")
            tmp = root / ".tlh-sandbox-cawuwlt3"
            tmp.mkdir()
            (tmp / "secret.txt").write_text("needle hidden", encoding="utf-8")
            listed = tools.run("list_dir", {"path": "."}, "read", d)
            self.assertTrue(listed["ok"], listed)
            self.assertIn("visible.txt", listed["output"])
            self.assertNotIn(".tlh-sandbox-", listed["output"])
            globbed = tools.run("glob", {"pattern": "**/*.txt"}, "read", d)
            self.assertTrue(globbed["ok"], globbed)
            self.assertIn("visible.txt", globbed["output"])
            self.assertNotIn(".tlh-sandbox-", globbed["output"])
            grepped = tools.run("grep", {"pattern": "needle"}, "read", d)
            self.assertTrue(grepped["ok"], grepped)
            self.assertIn("visible.txt", grepped["output"])
            self.assertNotIn("secret.txt", grepped["output"])

    def test_prompt_directory_listing_hides_sandbox_temp_dirs(self):
        from agent import runtime
        from agent.prompt import PromptInput
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "visible.txt").write_text("ok", encoding="utf-8")
            (root / ".tlh-sandbox-abc").mkdir()
            text = runtime.listing_text(PromptInput(workspace_folder=d, include_listing=True))
            self.assertIn("visible.txt", text)
            self.assertNotIn(".tlh-sandbox-", text)


class DispatchCoverageTest(unittest.TestCase):
    def test_every_catalog_tool_has_a_handler_and_vice_versa(self):
        self.assertEqual(set(tools.HANDLERS), set(tools.BY_NAME) | {"run_command_bg"})
        self.assertEqual(len(tools.HANDLERS), 36)   # 35 个公开工具（34 能力 + recall_context meta）+ 1 内部 runner
        self.assertNotIn("run_command_bg", tools.BY_NAME, "后台内部 runner 不暴露给模型")

    def test_recall_context_direct_dispatch_is_refused_without_conversation(self):
        r = tools.run("recall_context", {"ref": "ctx_" + "0" * 16}, "read", "")
        self.assertFalse(r["ok"])
        self.assertEqual(r["tool"], "recall_context")
        self.assertIn("需在会话上下文中使用", r["error"])

    def test_unknown_tool_is_an_error(self):
        r = tools.run("nope", {}, "full", "")
        self.assertFalse(r["ok"])
        self.assertEqual(r["tool"], "nope")

    def test_level_gate_still_checked_before_dispatch(self):
        r = tools.run("run_command", {"command": "echo hi"}, "read", "")
        self.assertFalse(r["ok"])
        self.assertIn("权限不足", r["error"])

    def test_handler_errors_are_returned_as_is(self):
        with tempfile.TemporaryDirectory() as d:
            r = tools.run("read_file", {"path": "missing.txt"}, "read", d)
        self.assertFalse(r["ok"])
        self.assertEqual(r["tool"], "read_file")
        self.assertIn("文件不存在", r["error"])

    def test_handler_permission_error_is_wrapped(self):
        bad = mock.Mock(side_effect=PermissionError("outside"))
        with mock.patch.dict(tools.HANDLERS, {"list_dir": bad}):
            r = tools.run("list_dir", {}, "read", "")
        self.assertFalse(r["ok"])
        self.assertIn("outside", r["error"])

    def test_shell_output_is_wrapped_with_exit_code(self):
        with mock.patch.object(tools, "_run_shell", return_value=(0, "hi\n", False)):
            r = tools.run("run_command", {"command": "echo hi"}, "full", "")
        self.assertTrue(r["ok"])
        self.assertEqual(r["output"], "exit=0\nhi")
        self.assertIn("elapsed", r)

    def test_todo_raw_dict_stays_unwrapped(self):
        raw = {"ok": True, "output": "清单：", "items": [], "version": 0}
        with mock.patch.object(todo_mod, "apply_action", return_value=raw):
            r = tools.run("todo_write", {"_conv": "c1", "action": "list"}, "read", "")
        self.assertIs(r, raw, "todo 的 apply_action 结果应原样返回（不补 tool/elapsed）")

    def test_web_tools_ignore_removed_web_switch(self):
        # 联网开关已移除：web_ok 参数只为兼容旧调用，不再拒绝工具。
        with mock.patch.object(tools, "web_search", return_value="ok") as ws:
            r = tools.run("web_search", {"query": "x"}, "read", "", web_ok=False)
        self.assertTrue(r["ok"])
        self.assertEqual(r["output"], "ok")
        ws.assert_called_once()


if __name__ == "__main__":
    unittest.main()
