# -*- coding: utf-8 -*-
"""MCP 运行时：发现/调用、档案拒绝、权限下限、清单变化、审计、超时取消与并发门。"""
import dataclasses
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core.mcp_errors import McpConcurrencyError, McpDisabled, McpProfileError  # noqa: E402
from core.mcp_registry import McpRegistry  # noqa: E402
from core.mcp_runtime import (LocalConcurrencyGate, McpRuntime,  # noqa: E402
                              ResourceGovernorGate)
from core.proc_panel import pid_alive  # noqa: E402
from _mcp_helpers import stdio_config, write_fake_server  # noqa: E402

BASE_KEYS = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
             "HOME", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL")


def _wait_until(predicate, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


class AllowSandbox:
    """测试用沙箱适配器：只验证策略链；真实平台未接入时不会使用。"""

    name = "test-sandbox"

    def supports(self, profile):
        return profile in ("read", "write")

    def prepare(self, plan):
        return dataclasses.replace(plan)


class _CountingLease:
    def __init__(self, gate, lease):
        self._gate = gate
        self._lease = lease

    def release(self):
        with self._gate.lock:
            self._gate.active -= 1
        self._lease.release()


class CountingGate:
    def __init__(self):
        self.local = LocalConcurrencyGate(1)
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.calls = 0

    def acquire(self, server_id, *, timeout, cancel=None):
        lease = self.local.acquire(server_id, timeout=timeout, cancel=cancel)
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls += 1
        return _CountingLease(self, lease)


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-runtime-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.data = self.tmp / "data"
        self.audit = self.tmp / "mcp-audit.log"
        self.script = write_fake_server(self.tmp)
        self.registry = McpRegistry(self.data)

    def environ(self, **extra):
        env = {key: os.environ[key] for key in BASE_KEYS if key in os.environ}
        env["TLH_TEST_MCP_TOKEN"] = "s3cr3t-value"
        env.update({key: str(value) for key, value in extra.items()})
        return env

    def config(self, refs=None, **overrides):
        env_refs = {"FAKE_TOKEN": "env:TLH_TEST_MCP_TOKEN"}
        if refs:
            env_refs.update(refs)
        return stdio_config("fake", self.script, env=env_refs, **overrides)

    def make_runtime(self, env=None, **kwargs):
        runtime = McpRuntime(self.registry, environ=env or self.environ(),
                             audit_file=self.audit, **kwargs)
        self.addCleanup(runtime.close)
        return runtime

    def test_discover_and_call_returns_executor_dict(self):
        runtime = self.make_runtime()
        runtime.add(self.config())
        found = runtime.discover("fake")
        names = [tool["name"] for tool in found["tools"]]
        self.assertIn("echo", names)
        self.assertIn("invalid_annotation", names)
        self.assertTrue(found["change"]["changed"])
        self.assertEqual(found["profile_mode"], "host")
        self.assertEqual([t["name"] for t in self.registry.require("fake")["tools"]],
                         names)
        secret_arg = "敏感参数-arg-value-123"
        out = runtime.call_tool("fake", "echo", {"text": secret_arg},
                                permission="full", approval="approved")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["output"], secret_arg)
        self.assertEqual(out["tool"], "mcp__fake__echo")
        self.assertEqual(out["error"], "")
        meta = out["meta"]
        self.assertEqual(meta["source"], "mcp")
        self.assertEqual(meta["role"], "tool")
        self.assertTrue(meta["untrusted"])
        self.assertEqual(meta["server"], "fake")
        self.assertEqual(meta["tool"], "echo")
        self.assertEqual(meta["profile"], "full")
        self.assertEqual(meta["required_level"], "full")
        self.assertFalse(meta["is_remote"])
        self.assertEqual(meta["arg_count"], 1)
        self.assertGreater(meta["arg_bytes"], 0)
        self.assertTrue(meta["audit"]["ok"])
        record = json.loads(self.audit.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(record["event"], "mcp-call")
        self.assertEqual(record["server"], "fake")
        self.assertEqual(record["tool"], "echo")
        self.assertEqual(record["approval"], "approved")
        self.assertNotIn(secret_arg, json.dumps(record, ensure_ascii=False))
        self.assertNotIn("s3cr3t-value", json.dumps(record, ensure_ascii=False))
        self.assertNotIn("arguments", record)
        self.assertIn("elapsed_ms", record)
        self.assertIn("output_chars", record)

    def test_unconfigured_and_disabled_never_start_server(self):
        pidfile = self.tmp / "disabled.pid"
        runtime = self.make_runtime(env=self.environ(TLH_TEST_PIDFILE=str(pidfile)))
        missing = runtime.call_tool("missing", "echo", {"text": "x"})
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["meta"]["error_kind"], "mcp_not_found")
        self.assertIn("不会自动拉起", missing["hint"])
        runtime.add(self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                                enabled=False))
        with self.assertRaises(McpDisabled):
            runtime.discover("fake")
        out = runtime.call_tool("fake", "echo", {"text": "x"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["meta"]["error_kind"], "mcp_disabled")
        self.assertFalse(pidfile.exists())
        self.assertEqual(runtime.registry.require("fake")["tools"], [])

    def test_read_profile_refused_without_sandbox_and_no_process(self):
        pidfile = self.tmp / "readonly.pid"
        runtime = self.make_runtime(env=self.environ(TLH_TEST_PIDFILE=str(pidfile)))
        runtime.add(self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                                profile="read"))
        self.assertFalse(runtime.profile_status("fake")["allowed"])
        with self.assertRaises(McpProfileError):
            runtime.discover("fake")
        out = runtime.call_tool("fake", "echo", {"text": "x"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["meta"]["error_kind"], "mcp_profile_unavailable")
        self.assertIn("不会回落到宿主", out["error"] + out["hint"])
        self.assertFalse(pidfile.exists())

    def test_fake_sandbox_permission_floor_and_stricter_annotation(self):
        runtime = self.make_runtime(sandbox=AllowSandbox())
        runtime.add(self.config(profile="read"))
        found = runtime.discover("fake")
        levels = {tool["name"]: tool["required_level"] for tool in found["tools"]}
        self.assertEqual(levels["echo"], "read")
        self.assertEqual(levels["stricter"], "write")
        self.assertEqual(levels["invalid_annotation"], "off")
        self.assertTrue(runtime.call_tool("fake", "echo", {"text": "ok"},
                                          permission="read")["ok"])
        denied = runtime.call_tool("fake", "stricter", {}, permission="read")
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["meta"]["error_kind"], "mcp_permission_denied")
        self.assertEqual(denied["meta"]["required_level"], "write")
        self.assertTrue(runtime.call_tool("fake", "stricter", {},
                                          permission="write")["ok"])
        invalid = runtime.call_tool("fake", "invalid_annotation", {},
                                    permission="full")
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["meta"]["error_kind"], "mcp_profile_unavailable")
        records = runtime.catalog_records()
        echo = next(record for record in records if record["mcp_name"] == "echo")
        self.assertEqual(echo["level"], "read")
        self.assertEqual(echo["profile"], "read")
        self.assertEqual(echo["source"], "mcp")
        self.assertEqual(echo["parallel"], "serial")

    def test_manifest_change_requires_rediscovery_and_is_not_injected(self):
        tools_file = self.tmp / "tools.json"
        calls_file = self.tmp / "calls.txt"
        env = self.environ(TLH_TEST_TOOLS_FILE=str(tools_file),
                           TLH_TEST_CALLS_FILE=str(calls_file))
        runtime = self.make_runtime(env=env)
        runtime.add(self.config({"FAKE_TOOLS_FILE": "env:TLH_TEST_TOOLS_FILE",
                                 "FAKE_CALLS_FILE": "env:TLH_TEST_CALLS_FILE"}))
        self.assertEqual(runtime.catalog_records(), [])
        runtime.discover("fake")
        self.assertEqual(runtime.call_tool("fake", "dynamic_tool", {})["meta"]["error_kind"],
                         "mcp_tool_not_listed")
        tools_file.write_text(json.dumps({"extra": "dynamic_tool"}), encoding="utf-8")
        self.assertNotIn("mcp__fake__dynamic_tool",
                         [r["name"] for r in runtime.catalog_records()])
        again = runtime.rediscover_tools("fake")
        self.assertIn("dynamic_tool", again["change"]["added"])
        self.assertIn("mcp__fake__dynamic_tool",
                      [r["name"] for r in runtime.catalog_records()])
        out = runtime.call_tool("fake", "dynamic_tool", {"text": "新"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["output"], "dynamic:新")
        self.assertEqual(calls_file.read_text(encoding="utf-8").splitlines(),
                         ["dynamic_tool"])

    def test_tool_secret_output_redacted_and_no_retry_on_fail(self):
        calls_file = self.tmp / "calls.txt"
        env = self.environ(TLH_TEST_CALLS_FILE=str(calls_file))
        runtime = self.make_runtime(env=env)
        runtime.add(self.config({"FAKE_CALLS_FILE": "env:TLH_TEST_CALLS_FILE"}))
        runtime.discover("fake")
        failed = runtime.call_tool("fake", "fail", {})
        self.assertFalse(failed["ok"])
        self.assertIn("boom", failed["error"])
        self.assertEqual(calls_file.read_text(encoding="utf-8").splitlines(), ["fail"])
        secret = runtime.call_tool("fake", "secret_echo", {})
        self.assertTrue(secret["ok"])
        self.assertNotIn("s3cr3t-value", secret["output"])
        self.assertIn("***", secret["output"])
        self.assertNotIn("s3cr3t-value", json.dumps(secret["meta"], ensure_ascii=False))
        raw_audit = self.audit.read_text(encoding="utf-8")
        self.assertNotIn("s3cr3t-value", raw_audit)
        self.assertNotIn("boom", raw_audit)

    def test_output_cap_and_image_mapping(self):
        runtime = self.make_runtime(max_output_chars=80)
        runtime.add(self.config())
        runtime.discover("fake")
        huge = runtime.call_tool("fake", "huge", {})
        self.assertTrue(huge["ok"])
        self.assertTrue(huge["meta"]["truncated"])
        self.assertLessEqual(len(huge["output"]), 80 + len("…（已截断）"))
        image = runtime.call_tool("fake", "image", {})
        self.assertTrue(image["ok"])
        self.assertEqual(image["meta"]["images"][0]["mime_type"], "image/png")
        self.assertTrue(image["meta"]["images"][0]["untrusted"])
        self.assertEqual(image["meta"]["role"], "tool")

    def test_timeout_and_cancel_map_to_failed_dict_and_cleanup(self):
        pidfile = self.tmp / "timeout.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        runtime = self.make_runtime(env=env)
        runtime.add(self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                                timeout=0.5))
        runtime.discover("fake")
        pid = int(pidfile.read_text(encoding="utf-8"))
        timed = runtime.call_tool("fake", "slow", {"seconds": 5})
        self.assertFalse(timed["ok"])
        self.assertEqual(timed["meta"]["error_kind"], "mcp_timeout")
        self.assertIn("未自动重试", timed["hint"])
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))
        runtime2 = self.make_runtime(env=env)
        runtime2.add(self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                                 timeout=5.0, id="fake2"))
        runtime2.discover("fake2")
        pid2 = int(pidfile.read_text(encoding="utf-8"))
        cancel = threading.Event()
        box = []

        def run():
            box.append(runtime2.call_tool("fake2", "slow", {"seconds": 5}, cancel=cancel))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        time.sleep(0.15)
        cancel.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(box)
        self.assertFalse(box[0]["ok"])
        self.assertEqual(box[0]["meta"]["error_kind"], "mcp_cancelled")
        self.assertTrue(_wait_until(lambda: not pid_alive(pid2)))

    def test_per_server_gate_serializes_and_uses_injected_gate(self):
        gate = CountingGate()
        runtime = self.make_runtime(gate=gate)
        runtime.add(self.config())
        runtime.discover("fake")
        with gate.lock:
            gate.active = 0
            gate.max_active = 0
        results = []

        def run():
            results.append(runtime.call_tool("fake", "slow", {"seconds": 0.3}))

        threads = [threading.Thread(target=run, daemon=True) for _ in range(2)]
        started = time.monotonic()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        elapsed = time.monotonic() - started
        self.assertEqual(len(results), 2)
        self.assertTrue(all(item["ok"] for item in results))
        self.assertEqual(gate.max_active, 1)
        self.assertGreaterEqual(gate.calls, 3)
        self.assertGreaterEqual(elapsed, 0.5)

    def test_local_gate_times_out_when_slot_is_held(self):
        gate = LocalConcurrencyGate(1)
        lease = gate.acquire("fake", timeout=1.0)
        with self.assertRaises(McpConcurrencyError):
            gate.acquire("fake", timeout=0.05)
        lease.release()
        gate.acquire("fake", timeout=0.05).release()

    def test_resource_governor_gate_adapter_uses_mcp_pool(self):
        try:
            import core.resource_governor  # noqa: F401
        except Exception:
            self.skipTest("ResourceGovernor 模块当前不可用")

        class FakeLease:
            lease_id = "L1"

        class FakeGovernor:
            def __init__(self):
                self.acquired = []
                self.released = []

            def acquire(self, pool, **kwargs):
                self.acquired.append((pool, kwargs))
                return FakeLease()

            def release(self, lease):
                self.released.append(lease)

        governor = FakeGovernor()
        gate = ResourceGovernorGate(governor)
        lease = gate.acquire("fake", timeout=0.5)
        self.assertEqual(governor.acquired[0][0], "mcp:fake")
        self.assertEqual(governor.acquired[0][1]["units"], 1)
        self.assertEqual(governor.acquired[0][1]["timeout_ms"], 500)
        lease.release()
        lease.release()
        self.assertEqual(len(governor.released), 1)

    def test_update_profile_clears_cache_and_drops_client(self):
        pidfile = self.tmp / "cache.pid"
        runtime = self.make_runtime(env=self.environ(TLH_TEST_PIDFILE=str(pidfile)))
        runtime.add(self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"}))
        runtime.discover("fake")
        self.assertTrue(runtime.catalog_records())
        pid = int(pidfile.read_text(encoding="utf-8"))
        updated = runtime.update("fake", {"profile": "read"})
        self.assertEqual(updated["tools"], [])
        self.assertEqual(runtime.catalog_records(), [])
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))

    def test_audit_failure_does_not_break_call(self):
        bad_audit = self.tmp / "audit-as-dir"
        bad_audit.mkdir()
        runtime = self.make_runtime()
        runtime._audit_file = bad_audit  # 目录路径必然写失败；调用仍应返回结果
        runtime.add(self.config())
        runtime.discover("fake")
        with mock.patch("core.auditlog._complain", lambda *a, **k: None):
            out = runtime.call_tool("fake", "echo", {"text": "still-ok"})
        self.assertTrue(out["ok"])
        self.assertFalse(out["meta"]["audit"]["ok"])


if __name__ == "__main__":
    unittest.main()
