# -*- coding: utf-8 -*-
"""自定义工具执行面单测：mock 沙箱入口，在本地子进程里复用同一运行器源码。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import custom_tools_exec as ex  # noqa: E402
from core import sandbox  # noqa: E402
from core.custom_tools import CustomToolStore  # noqa: E402

ECHO = (
    "import json, sys\n"
    "args = json.load(sys.stdin)\n"
    "sys.stdout.write('hello ' + str(args.get('name', '')) + '\\n')\n"
)
CAT = (
    "import json, sys\n"
    "args = json.load(sys.stdin)\n"
    "sys.stdout.write(json.dumps(args, ensure_ascii=False))\n"
)
FAIL = (
    "import sys\n"
    "sys.stderr.write('boom\\n')\n"
    "sys.exit(3)\n"
)
SLOW = (
    "import time\n"
    "time.sleep(5)\n"
)
BIG = "import sys\nsys.stdout.write('x' * 1000)\n"
NOISY = "import sys\nsys.stderr.write('e' * 500)\n"
MARKER_TOOL = (
    "from pathlib import Path\n"
    "Path('ran.txt').write_text('executed', encoding='utf-8')\n"
    "print('done')\n"
)


class LocalWorker:
    """替代 sandbox.run_tool("run_python")：把同一份运行器源码放进本机子进程执行。"""

    def __init__(self):
        self.calls = []

    def __call__(self, name, args, workspace, permission, **kwargs):
        self.calls.append({"name": name, "args": dict(args), "workspace": workspace,
                           "permission": permission, "kwargs": dict(kwargs)})
        if name != "run_python":
            raise AssertionError(f"unexpected host tool: {name}")
        if permission != "full":
            raise AssertionError(f"unexpected permission: {permission}")
        fd, path = tempfile.mkstemp(suffix=".py", prefix="ct-worker-")
        os.close(fd)
        try:
            Path(path).write_bytes(args["code"].encode("utf-8"))
            proc = subprocess.run(
                [sys.executable, "-I", path], cwd=workspace, capture_output=True, timeout=60)
            text = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
            return {"ok": True, "tool": "run_python",
                    "output": f"exit={proc.returncode}\n" + text, "elapsed": 0.01}
        finally:
            os.unlink(path)


class ExecTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ct-exec-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "custom-tools"
        self.workspace = self.base / "ws"
        self.workspace.mkdir()
        self.store = CustomToolStore(root=self.root)
        self.worker = LocalWorker()
        patcher = mock.patch.object(ex.sandbox, "run_tool", side_effect=self.worker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def create(self, name, code, **extra):
        payload = {"name": name, "description": f"{name} 测试工具"}
        payload.update(extra)
        return self.store.create(payload, code)

    def run_tool(self, name, args=None, **kwargs):
        return ex.run_custom_tool(name, args or {}, str(self.workspace), store=self.store, **kwargs)

    def run_trial(self, name, args=None, **kwargs):
        return ex.trial_run(name, args or {}, str(self.workspace), store=self.store, **kwargs)


class SuccessfulRunTests(ExecTestBase):
    def test_structured_success_result(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        result = self.run_tool("echo", {"name": "操作者"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["tool"], "custom_echo")
        self.assertEqual(result["slug"], "echo")
        self.assertEqual(result["origin"], "user")
        self.assertEqual(result["level"], "full")
        self.assertEqual(result["permission"], "full")
        self.assertFalse(result["trial"])
        self.assertIn("hello 操作者", result["stdout"])
        self.assertEqual(result["stderr"], "")
        self.assertEqual(result["exit_code"], 0)
        self.assertFalse(result["timed_out"])
        self.assertFalse(result["truncated"])
        self.assertFalse(result["cancelled"])
        self.assertEqual(result["error_code"], "")
        self.assertEqual(result["error"], "")
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        self.assertIsInstance(result["runner_elapsed_ms"], int)
        json.dumps(result, ensure_ascii=False)
        self.assertEqual(len(self.worker.calls), 1)
        call = self.worker.calls[0]
        self.assertEqual(call["name"], "run_python")
        self.assertEqual(call["permission"], "full")
        self.assertIn("TOOL_SOURCE", call["args"]["code"])
        self.assertEqual(Path(call["workspace"]).resolve(), self.workspace.resolve())
        self.assertGreaterEqual(call["kwargs"]["timeout"], 40)

    def test_args_travel_through_stdin(self):
        self.create("cat", CAT)
        args = {"text": "中文", "count": 3, "flags": [True, None, {"x": 1.5}]}
        result = self.run_tool("cat", args)
        self.assertTrue(result["ok"], result)
        self.assertEqual(json.loads(result["stdout"]), args)

    def test_audit_summary_contains_no_values_or_output(self):
        self.create("cat", CAT)
        secret = "s3cr3t-TOKEN-123"
        result = self.run_tool("cat", {"password": secret})
        self.assertTrue(result["ok"])
        self.assertIn(secret, result["stdout"])
        audit_text = json.dumps(result["audit"], ensure_ascii=False)
        self.assertNotIn(secret, audit_text)
        self.assertNotIn("s3cr3t", audit_text)
        self.assertEqual(result["audit"]["args_count"], 1)
        self.assertEqual(result["audit"]["tool"], "custom_cat")
        self.assertEqual(result["audit"]["origin"], "user")
        self.assertEqual(result["audit"]["level"], "full")
        self.assertRegex(result["audit"]["args_digest"], r"^[0-9a-f]{16}$")
        direct = ex.audit_summary("custom_x", {"password": secret}, result)
        self.assertNotIn(secret, json.dumps(direct, ensure_ascii=False))

    def test_trial_and_real_share_execute_record(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        with mock.patch.object(ex, "execute_record", wraps=ex.execute_record) as spy:
            real = self.run_tool("echo", {"name": "a"})
            trial = self.run_trial("echo", {"name": "a"})
        self.assertEqual(spy.call_count, 2)
        self.assertEqual(len(self.worker.calls), 2)
        self.assertFalse(real["trial"])
        self.assertTrue(trial["trial"])
        self.assertTrue(real["ok"])
        self.assertTrue(trial["ok"])
        self.assertEqual(real["stdout"], trial["stdout"])
        self.assertEqual(real["exit_code"], trial["exit_code"])
        self.assertTrue(trial["audit"]["trial"])
        self.assertFalse(real["audit"]["trial"])

    def test_timeout_setting_is_clamped_by_inner_sandbox_limit(self):
        self.create("echo", ECHO, timeout_ms=60000,
                    form=[{"name": "name", "type": "text", "required": True}])
        result = self.run_tool("echo", {"name": "a"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["configured_timeout_ms"], 60000)
        self.assertEqual(result["timeout_ms"], ex.SAFE_INNER_TIMEOUT_MS)

    def test_runner_code_and_envelope_parser(self):
        code = ex.build_runner_code("print('hi')\n", '{"a":1}', 1000, 500)
        self.assertIn("__TLH_CUSTOM_TOOL_RESULT__", code)
        self.assertIn("TIMEOUT_MS = 1000", code)
        self.assertIn("OUTPUT_CHARS = 500", code)
        self.assertNotIn("__TLH_", code.replace("__TLH_CUSTOM_TOOL_RESULT__", ""))
        envelope = {"runner_ok": True, "stdout": "x", "stderr": "", "exit_code": 0}
        text = "exit=0\n" + ex.MARKER + json.dumps(envelope, ensure_ascii=True) + "\n"
        self.assertEqual(ex.parse_runner_envelope(text), envelope)
        self.assertIsNone(ex.parse_runner_envelope("no marker here"))
        self.assertIsNone(ex.parse_runner_envelope(ex.MARKER + "not-json"))
        self.assertIsNone(ex.parse_runner_envelope(None))


class FailureResultTests(ExecTestBase):
    def test_nonzero_exit_keeps_stderr_and_code(self):
        self.create("fail", FAIL)
        result = self.run_tool("fail", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["exit_code"], 3)
        self.assertEqual(result["error_code"], "nonzero_exit")
        self.assertIn("退出码 3", result["error"])
        self.assertIn("boom", result["stderr"])
        self.assertEqual(result["stdout"], "")
        self.assertFalse(result["timed_out"])
        self.assertEqual(result["audit"]["error_code"], "nonzero_exit")

    def test_timeout_returns_quickly_and_marks_result(self):
        self.create("slow", SLOW, timeout_ms=300)
        result = self.run_tool("slow", {})
        self.assertFalse(result["ok"])
        self.assertTrue(result["timed_out"])
        self.assertEqual(result["error_code"], "timeout")
        self.assertIn("超时", result["error"])
        self.assertLess(result["elapsed_ms"], 6000)
        self.assertIsInstance(result["exit_code"], int)

    def test_stdout_truncation(self):
        self.create("big", BIG, output_chars=200)
        result = self.run_tool("big", {})
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["stdout"]), 200)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncated_streams"], {"stdout": True, "stderr": False})
        self.assertTrue(result["audit"]["truncated"])

    def test_stderr_truncation(self):
        self.create("noisy", NOISY, output_chars=200)
        result = self.run_tool("noisy", {})
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["stderr"]), 200)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["truncated_streams"], {"stderr": True, "stdout": False})

    def test_invalid_args_never_reach_sandbox(self):
        self.create("echo", ECHO, params={
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False,
        })
        cases = [
            ({}, "缺少必填参数"),
            ({"name": 3}, "类型应为 string"),
            ({"name": "a", "extra": 1}, "不接受这个参数"),
            ({"name": "x" * (300 * 1024)}, "参数过大"),
        ]
        for args, needle in cases:
            with self.subTest(needle=needle):
                result = self.run_tool("echo", args)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_code"], "invalid_args")
                self.assertIn(needle, result["error"])
        non_object = ex.run_custom_tool("echo", ["x"], str(self.workspace), store=self.store)
        self.assertEqual(non_object["error_code"], "invalid_args")
        unserializable = self.run_tool("echo", {"name": object()})
        self.assertEqual(unserializable["error_code"], "invalid_args")
        self.assertEqual(self.worker.calls, [])

    def test_missing_workspace_never_reaches_sandbox(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        result = ex.run_custom_tool("echo", {"name": "a"}, str(self.base / "missing"),
                                    store=self.store)
        self.assertEqual(result["error_code"], "invalid_workspace")
        self.assertEqual(self.worker.calls, [])

    def test_unknown_invalid_and_disabled_tool(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        missing = self.run_tool("nope", {})
        self.assertEqual(missing["error_code"], "not_found")
        invalid = self.run_tool("../escape", {})
        self.assertEqual(invalid["error_code"], "invalid_name")
        bad_dir = self.root / "broken"
        bad_dir.mkdir()
        (bad_dir / "tool.json").write_bytes(b'{"schema": 1}')
        (bad_dir / "tool.py").write_bytes(b"print('x')\n")
        broken = self.run_tool("broken", {})
        self.assertEqual(broken["error_code"], "invalid_tool")
        self.assertIn("校验失败", broken["error"])
        self.store.disable("echo")
        disabled = self.run_tool("echo", {"name": "a"})
        self.assertFalse(disabled["ok"])
        self.assertEqual(disabled["error_code"], "disabled")
        self.assertEqual(self.worker.calls, [])

    def test_disabled_tool_can_be_trialed_but_not_called(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        self.store.disable("echo")
        real = self.run_tool("echo", {"name": "a"})
        self.assertEqual(real["error_code"], "disabled")
        trial = self.run_trial("echo", {"name": "a"})
        self.assertTrue(trial["ok"])
        self.assertTrue(trial["trial"])
        self.assertEqual(len(self.worker.calls), 1)

    def test_cancelled_before_execution(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        result = self.run_tool("echo", {"name": "a"}, should_stop=lambda: True)
        self.assertFalse(result["ok"])
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["error_code"], "cancelled")
        self.assertEqual(self.worker.calls, [])
        trial = self.run_trial("echo", {"name": "a"}, should_stop=lambda: True)
        self.assertEqual(trial["error_code"], "cancelled")
        self.assertEqual(self.worker.calls, [])

    def test_cancel_callback_errors_are_ignored(self):
        def broken_stop():
            raise RuntimeError("callback failed")

        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        result = self.run_tool("echo", {"name": "a"}, should_stop=broken_stop)
        self.assertTrue(result["ok"])


class SandboxFailureTests(ExecTestBase):
    def assert_not_executed(self):
        self.assertFalse((self.workspace / "ran.txt").exists())

    def test_sandbox_unavailable_is_fail_closed(self):
        self.create("marker", MARKER_TOOL)
        with mock.patch.object(ex.sandbox, "run_tool",
                               side_effect=sandbox.SandboxUnavailable("未启用沙箱")):
            result = self.run_tool("marker", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "sandbox_unavailable")
        self.assertIn("不会在面板进程执行", result["error"])
        self.assertEqual(result["stdout"], "")
        self.assert_not_executed()

    def test_sandbox_consent_required_is_structured(self):
        self.create("marker", MARKER_TOOL)
        error = sandbox.SandboxConsentRequired("需要确认降级", {})
        with mock.patch.object(ex.sandbox, "run_tool", side_effect=error):
            result = self.run_tool("marker", {})
        self.assertEqual(result["error_code"], "sandbox_consent_required")
        self.assertIn("确认", result["error"])
        self.assert_not_executed()

    def test_generic_sandbox_exception_is_structured(self):
        self.create("marker", MARKER_TOOL)
        with mock.patch.object(ex.sandbox, "run_tool", side_effect=RuntimeError("boom")):
            result = self.run_tool("marker", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "sandbox_error")
        self.assertIn("不回落到面板进程", result["error"])
        self.assert_not_executed()

    def test_sandbox_errors_are_mapped(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        cases = [
            (sandbox.SandboxUnavailable("off"), "sandbox_unavailable"),
            (sandbox.SandboxConsentRequired("wait", {}), "sandbox_consent_required"),
            (sandbox.SandboxError("failed"), "sandbox_error"),
        ]
        for error, code in cases:
            with self.subTest(code=code):
                with mock.patch.object(ex.sandbox, "run_tool", side_effect=error):
                    result = self.run_tool("echo", {"name": "a"})
                self.assertEqual(result["error_code"], code)

    def test_outer_timeout_and_protocol_failures(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        outer_cases = [
            ({"ok": False, "tool": "run_python", "error": "代码超时（60 秒）"},
             "timeout", True),
            ({"ok": True, "tool": "run_python", "output": "exit=0\nno marker here"},
             "sandbox_protocol_error", False),
            ({"ok": True, "tool": "run_python", "output": ex.MARKER + "not-json"},
             "sandbox_protocol_error", False),
            ("not-a-mapping", "sandbox_protocol_error", False),
            ({"ok": False, "tool": "run_python", "error": "worker crashed"},
             "sandbox_tool_error", False),
        ]
        for outer, code, timed_out in outer_cases:
            with self.subTest(code=code, outer=outer):
                with mock.patch.object(ex.sandbox, "run_tool", return_value=outer):
                    result = self.run_tool("echo", {"name": "a"})
                self.assertFalse(result["ok"])
                self.assertEqual(result["error_code"], code)
                self.assertEqual(result["timed_out"], timed_out)

    def test_runner_error_envelope(self):
        self.create("echo", ECHO, form=[{"name": "name", "type": "text", "required": True}])
        envelope = ex.MARKER + json.dumps(
            {"runner_ok": False, "error": "RuntimeError: cannot start"}, ensure_ascii=True)
        outer = {"ok": True, "tool": "run_python", "output": "exit=0\n" + envelope}
        with mock.patch.object(ex.sandbox, "run_tool", return_value=outer):
            result = self.run_tool("echo", {"name": "a"})
        self.assertEqual(result["error_code"], "runner_error")
        self.assertIn("RuntimeError", result["error"])


class SnapshotInterfaceTests(ExecTestBase):
    def test_declared_write_targets_stay_inside_workspace(self):
        self.create("writer", "print('ok')\n", params={
            "type": "object",
            "properties": {"path": {"type": "string"}, "paths": {"type": "array"}},
        }, writes={"params": ["path", "paths"], "snapshot": True})
        record = self.store.load("writer")
        self.assertTrue(ex.snapshot_requested(record))
        args = {"path": "out.txt", "paths": ["sub/a.txt", "../escape.txt"]}
        self.assertEqual(ex.declared_write_targets(record, args, self.workspace),
                         ["out.txt", "sub/a.txt"])
        absolute = self.workspace / "abs.txt"
        self.assertEqual(ex.declared_write_targets(record, {"path": str(absolute)}, self.workspace),
                         ["abs.txt"])
        self.assertEqual(ex.declared_write_targets(record, {"path": "../escape.txt"}, self.workspace),
                         [])
        self.assertEqual(ex.declared_write_targets(record, {}, self.workspace), [])
        self.assertEqual(ex.declared_write_targets(record, args, ""), [])
        self.assertEqual(ex.declared_write_targets({}, args, self.workspace), [])
        self.assertFalse(ex.snapshot_requested({}))
        result = self.run_tool("writer", args)
        self.assertTrue(result["ok"])
        self.assertNotIn("checkpoint", result)
        self.assertFalse((self.workspace / "out.txt").exists())

    def test_snapshot_flag_false_by_default(self):
        self.create("plain", "print('ok')\n")
        record = self.store.load("plain")
        self.assertFalse(ex.snapshot_requested(record))
        self.assertEqual(ex.declared_write_targets(record, {"path": "x"}, self.workspace), [])


if __name__ == "__main__":
    unittest.main()
