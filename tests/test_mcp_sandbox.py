# -*- coding: utf-8 -*-
"""MCP 专用平台沙箱：策略矩阵、客户端注入、真实 read/write 边界与回收。"""
import dataclasses
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core.mcp_client import StdioMcpClient  # noqa: E402
from core.mcp_errors import McpProcessError, McpProfileError  # noqa: E402
from core.mcp_profile import (McpLaunchPlan, build_launch_plan, profile_support,  # noqa: E402
                              require_profile)
from core.sandbox.contract import SandboxError  # noqa: E402
from core.sandbox.mcp import McpPlatformSandbox  # noqa: E402
from _mcp_helpers import stdio_config, write_fake_server  # noqa: E402

BASE_KEYS = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
             "HOME", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL")


def _wait_until(predicate, timeout=6.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return bool(predicate())


def _is_within(child, root):
    try:
        c = os.path.normcase(os.path.realpath(str(child)))
        r = os.path.normcase(os.path.realpath(str(root)))
        return c == r or c.startswith(r + os.sep)
    except (OSError, ValueError):
        return False


class _StubSandbox:
    name = "stub-sandbox"

    def __init__(self, supported=("read", "write"), *, mode="sandbox",
                 force_profile=None):
        self.supported = set(supported)
        self.mode = mode
        self.force_profile = force_profile

    def supports(self, profile):
        return profile in self.supported

    def reason(self, profile):
        return "" if profile in self.supported else f"缺少 {profile} 能力"

    def prepare(self, plan):
        return dataclasses.replace(
            plan, mode=self.mode, sandbox=self.name if self.mode == "sandbox" else "",
            profile=self.force_profile or plan.profile)


class PolicyMatrixTest(unittest.TestCase):
    def test_platform_matrix_and_shared_policy_agree(self):
        sandbox = McpPlatformSandbox()
        caps = sandbox.capabilities()
        self.assertEqual(caps["name"], sandbox.name)
        self.assertEqual(set(caps["profiles"]), {"read", "write"})
        self.assertTrue(caps["long_lived"])
        for profile in ("read", "write"):
            ok = sandbox.supports(profile)
            self.assertEqual(caps["profiles"][profile]["supported"], ok)
            self.assertEqual(bool(sandbox.reason(profile)), not ok)
            support = profile_support("stdio", profile, sandbox)
            self.assertEqual(support["allowed"], ok)
            if ok:
                self.assertEqual(support["mode"], "sandbox")
                self.assertTrue(support["sandboxed"])
                self.assertEqual(support["sandbox"], sandbox.name)
                self.assertFalse(support["host_side"])
            else:
                self.assertFalse(support["allowed"])
                self.assertEqual(support["mode"], "refused")
                self.assertIn("不会回落到宿主", support["reason"])
                self.assertIn(sandbox.reason(profile), support["reason"])
        self.assertFalse(sandbox.supports("full"))

    def test_unsupported_platform_and_missing_kernel_features_fail_closed(self):
        with mock.patch("core.sandbox.mcp.sys.platform", "darwin"):
            sandbox = McpPlatformSandbox()
            self.assertFalse(sandbox.supports("read"))
            self.assertIn("darwin", sandbox.reason("read"))
            support = profile_support("stdio", "read", sandbox)
            self.assertFalse(support["allowed"])
            self.assertEqual(support["mode"], "refused")
            self.assertIn("不会回落到宿主", support["reason"])
            self.assertIn("darwin", support["reason"])
        with mock.patch("core.sandbox.mcp.sys.platform", "linux"), \
                mock.patch("core.sandbox.linux._landlock_abi", return_value=0):
            sandbox = McpPlatformSandbox()
            self.assertFalse(sandbox.supports("write"))
            self.assertIn("Landlock", sandbox.reason("write"))
            self.assertIn("Landlock", profile_support("stdio", "write", sandbox)["reason"])
        with mock.patch("core.sandbox.mcp.sys.platform", "linux"), \
                mock.patch("core.sandbox.linux._landlock_abi", return_value=4), \
                mock.patch("core.sandbox.linux._seccomp_available", return_value=False):
            sandbox = McpPlatformSandbox()
            self.assertFalse(sandbox.supports("read"))
            self.assertIn("seccomp", sandbox.reason("read"))

    def test_injected_sandbox_only_allows_declared_profiles(self):
        sandbox = _StubSandbox(("read",))
        self.assertTrue(profile_support("stdio", "read", sandbox)["allowed"])
        refused = profile_support("stdio", "write", sandbox)
        self.assertFalse(refused["allowed"])
        self.assertIn("缺少 write 能力", refused["reason"])
        self.assertIn("不会回落到宿主", refused["reason"])
        with self.assertRaises(McpProfileError):
            require_profile("stdio", "write", sandbox)

    def test_sandbox_capability_query_error_fails_closed(self):
        class BrokenSandbox:
            name = "broken-sandbox"

            def supports(self, profile):
                raise RuntimeError("probe exploded")

        support = profile_support("stdio", "read", BrokenSandbox())
        self.assertFalse(support["allowed"])
        self.assertIn("能力查询失败", support["reason"])
        self.assertIn("RuntimeError", support["reason"])
        self.assertIn("不会回落到宿主", support["reason"])

    def test_prepare_cannot_force_host_mode_or_change_profile(self):
        config = {
            "id": "demo", "transport": "stdio", "command": sys.executable,
            "args": ["server.py"], "env": {}, "profile": "write",
            "workspace_roots": [],
        }
        with self.assertRaises(McpProfileError):
            build_launch_plan(config, sandbox=_StubSandbox(mode="host"), environ={})
        with self.assertRaises(McpProfileError):
            build_launch_plan(config, sandbox=_StubSandbox(force_profile="read"),
                              environ={})

    def test_prepare_failure_is_profile_error_and_redacted(self):
        class BoomSandbox:
            name = "boom"

            def supports(self, profile):
                return profile in ("read", "write")

            def prepare(self, plan):
                raise RuntimeError("prepare failed with s3cr3t-value")

        config = {
            "id": "demo", "transport": "stdio", "command": sys.executable,
            "args": ["server.py"], "env": {"FAKE_TOKEN": "env:TLH_TEST_MCP_TOKEN"},
            "profile": "read", "workspace_roots": [],
        }
        with self.assertRaises(McpProfileError) as ctx:
            build_launch_plan(config, sandbox=BoomSandbox(),
                              environ={"TLH_TEST_MCP_TOKEN": "s3cr3t-value"})
        message = str(ctx.exception)
        self.assertNotIn("s3cr3t-value", message)
        self.assertIn("不会回落到宿主", message)

    def test_real_adapter_requires_workspace_roots_and_prepared_plan(self):
        sandbox = McpPlatformSandbox()
        plan = McpLaunchPlan(argv=("x",), cwd=None, env={}, secret_values=(),
                             profile="read", mode="sandbox", sandbox=sandbox.name)
        with self.assertRaises(SandboxError):
            sandbox.prepare(plan)
        with self.assertRaises(SandboxError):
            sandbox.spawn(McpLaunchPlan(argv=("x",), cwd=None, env={}, secret_values=(),
                                        profile="read", mode="host"))

    def test_source_runtime_injects_sandbox_and_falls_back_to_none(self):
        from core import source_runtime as sr

        self.addCleanup(sr.reset)
        captured = {}
        sentinel = object()

        class FakeRuntime:
            def __init__(self, registry, **kwargs):
                captured.update(kwargs)
                self.registry = registry

            def close_all(self):
                pass

        class FakeRegistry:
            def __init__(self, *args, **kwargs):
                pass

        class FakeSecrets:
            def __init__(self, path):
                self.path = path

            def get(self, name):
                return None

        with mock.patch("core.source_runtime.mcp_sandbox", return_value=sentinel), \
                mock.patch("core.mcp_registry.McpRegistry", FakeRegistry), \
                mock.patch("core.mcp_runtime.McpRuntime", FakeRuntime), \
                mock.patch("core.secrets_store.SecretStore", FakeSecrets), \
                mock.patch("core.resource_runtime.governor", return_value=object()):
            sr.reset()
            runtime = sr.mcp_runtime()
        self.assertIsInstance(runtime, FakeRuntime)
        self.assertIs(captured["sandbox"], sentinel)
        self.assertTrue(callable(captured["secret_lookup"]))
        with mock.patch("core.sandbox.mcp.create_mcp_sandbox",
                        side_effect=RuntimeError("broken")):
            self.assertIsNone(sr.mcp_sandbox())
        self.assertFalse(profile_support("stdio", "read", None)["allowed"])
        real = sr.mcp_sandbox()
        self.assertIsInstance(real, McpPlatformSandbox)


class ClientSandboxInjectionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-inject-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.script = write_fake_server(self.tmp)

    def environ(self, **extra):
        env = {key: os.environ[key] for key in BASE_KEYS if key in os.environ}
        env["TLH_TEST_MCP_TOKEN"] = "s3cr3t-value"
        env.update({key: str(value) for key, value in extra.items()})
        return env

    def config(self, refs=None, **overrides):
        env_refs = {"FAKE_TOKEN": "env:TLH_TEST_MCP_TOKEN"}
        if refs:
            env_refs.update(refs)
        return stdio_config("fake", self.script, env=env_refs,
                            workspace_roots=[str(self.tmp)], **overrides)

    def test_client_uses_spawn_path_for_sandbox_plan(self):
        calls = []

        class SpawnSandbox:
            name = "spawn-test"

            def supports(self, profile):
                return profile in ("read", "write")

            def prepare(self, plan):
                return dataclasses.replace(plan, mode="sandbox", sandbox=self.name)

            def spawn(self, plan):
                calls.append(plan)
                return subprocess.Popen(
                    list(plan.argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, cwd=plan.cwd, env=dict(plan.env))

        client = StdioMcpClient(self.config(profile="read"), sandbox=SpawnSandbox(),
                                environ=self.environ())
        self.addCleanup(client.close)
        init = client.initialize()
        self.assertEqual(init["serverInfo"]["version"], "1.0.0")
        names = [tool["name"] for tool in client.list_tools()]
        self.assertIn("echo", names)
        out = client.call_tool("echo", {"text": "通过沙箱注入"})
        self.assertEqual(out["content"][0]["text"], "通过沙箱注入")
        self.assertEqual(client.mode, "sandbox")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].profile, "read")
        self.assertEqual(calls[0].workspace_roots, (str(self.tmp),))
        self.assertIsNotNone(client.pid)

    def test_spawn_failure_is_fail_closed_and_redacted(self):
        pidfile = self.tmp / "never.pid"

        class ExplodingSandbox:
            name = "exploding"

            def supports(self, profile):
                return profile in ("read", "write")

            def prepare(self, plan):
                return dataclasses.replace(plan, mode="sandbox", sandbox=self.name)

            def spawn(self, plan):
                raise RuntimeError("denied for s3cr3t-value")

        client = StdioMcpClient(
            self.config(profile="read", refs={"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"}),
            sandbox=ExplodingSandbox(),
            environ=self.environ(TLH_TEST_PIDFILE=str(pidfile)))
        self.addCleanup(client.close)
        with self.assertRaises(McpProcessError) as ctx:
            client.initialize()
        message = str(ctx.exception)
        self.assertNotIn("s3cr3t-value", message)
        self.assertIn("***", message)
        self.assertIn("不会回落到宿主", message)
        self.assertFalse(pidfile.exists())
        self.assertIsNone(client.pid)

    def test_fake_server_net_probe_reaches_local_listener_without_sandbox(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = int(listener.getsockname()[1])
            client = StdioMcpClient(self.config(), environ=self.environ())
            self.addCleanup(client.close)
            client.initialize()
            out = client.call_tool("net_probe", {"host": "127.0.0.1", "port": port})
            self.assertEqual(out["content"][0]["text"], "connected")
        finally:
            listener.close()


_PLATFORM_SANDBOX = McpPlatformSandbox()
_CAPABLE = all(_PLATFORM_SANDBOX.supports(profile) for profile in ("read", "write"))
_CAPABILITY_REASON = "; ".join(_PLATFORM_SANDBOX.reason(profile)
                               for profile in ("read", "write") if _PLATFORM_SANDBOX.reason(profile))


@unittest.skipUnless(_CAPABLE, "平台沙箱能力不可用：" + (_CAPABILITY_REASON or "unknown"))
class RealPlatformSandboxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root_dir = str(ROOT) if sys.platform == "win32" else None
        cls.root = Path(tempfile.mkdtemp(prefix=".tlh-mcp-sandbox-", dir=root_dir))
        cls.state_path = cls.root / "sandbox-profiles.json"
        cls._old_state = None
        cls._old_powershell = None
        if sys.platform == "win32":
            from core.sandbox import win_profiles
            cls._old_state = win_profiles.STATE_FILE
            cls._old_powershell = win_profiles._powershell_dirs
            win_profiles.STATE_FILE = cls.state_path
            win_profiles._powershell_dirs = lambda: []
        cls.sandbox = _PLATFORM_SANDBOX

    @classmethod
    def tearDownClass(cls):
        if sys.platform == "win32":
            from core.sandbox import win_cleanup, win_profiles
            for _name, rec in win_profiles._read_state_file(cls.state_path).items():
                try:
                    win_cleanup._cleanup_record(rec, prune_state=True, delete_alias=False)
                except Exception:  # noqa: BLE001 - 测试清理尽力而为
                    pass
            if cls._old_state is not None:
                win_profiles.STATE_FILE = cls._old_state
            if cls._old_powershell is not None:
                win_profiles._powershell_dirs = cls._old_powershell
        import shutil
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        self.ws = self.root / self._testMethodName
        self.ws.mkdir()
        (self.ws / "inside.txt").write_text("inside sandbox\n", encoding="utf-8")
        (self.ws / "sub").mkdir()
        (self.ws / "sub" / "nested.txt").write_text("nested read\n", encoding="utf-8")
        self.script = write_fake_server(self.ws)
        self.data = self.root / ("data-" + self._testMethodName)
        self.audit = self.root / ("audit-" + self._testMethodName + ".log")
        self.outside = self.root / ("outside-" + self._testMethodName)
        self.outside.mkdir()

    def environ(self, **extra):
        env = {key: os.environ[key] for key in BASE_KEYS if key in os.environ}
        env["TLH_TEST_MCP_TOKEN"] = "s3cr3t-value"
        env.update({key: str(value) for key, value in extra.items()})
        return env

    def make_runtime(self, profile, *, timeout=15.0, env=None):
        from core.mcp_registry import McpRegistry
        from core.mcp_runtime import McpRuntime
        registry = McpRegistry(self.data)
        runtime = McpRuntime(registry, sandbox=self.sandbox,
                             environ=env or self.environ(), audit_file=self.audit)
        self.addCleanup(runtime.close)
        runtime.add(stdio_config(
            "fake", self.script, profile=profile, workspace_roots=[str(self.ws)],
            timeout=timeout, env={"FAKE_TOKEN": "env:TLH_TEST_MCP_TOKEN"}))
        return runtime

    def _env(self, runtime, permission):
        out = runtime.call_tool("fake", "env_probe", {}, permission=permission)
        self.assertTrue(out["ok"], out)
        return json.loads(out["output"])

    def _network_blocked(self, runtime, permission):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = int(listener.getsockname()[1])
            out = runtime.call_tool("fake", "net_probe",
                                    {"host": "127.0.0.1", "port": port},
                                    permission=permission)
            self.assertFalse(out["ok"], out)
            self.assertIn("ERR:", out["error"])
        finally:
            listener.close()

    def test_real_read_profile_readonly_temp_and_process_tree(self):
        runtime = self.make_runtime("read")
        from core.proc_panel import pid_alive
        status = runtime.profile_status("fake")
        self.assertTrue(status["allowed"], status)
        self.assertEqual(status["mode"], "sandbox")
        found = runtime.discover("fake")
        self.assertEqual(found["profile_mode"], "sandbox")
        names = [tool["name"] for tool in found["tools"]]
        self.assertIn("fs_read", names)

        read = runtime.call_tool("fake", "fs_read", {"path": "inside.txt"},
                                 permission="read")
        self.assertTrue(read["ok"], read)
        self.assertEqual(read["output"], "OK:inside sandbox\n")
        nested_read = runtime.call_tool("fake", "fs_read",
                                        {"path": "sub/nested.txt"}, permission="read")
        self.assertTrue(nested_read["ok"], nested_read)
        self.assertEqual(nested_read["output"], "OK:nested read\n")

        denied = runtime.call_tool("fake", "fs_write",
                                   {"path": "new.txt", "text": "blocked"},
                                   permission="read")
        self.assertFalse(denied["ok"], denied)
        self.assertFalse((self.ws / "new.txt").exists())
        existing = runtime.call_tool("fake", "fs_write",
                                     {"path": "sub/nested.txt", "text": "overwritten"},
                                     permission="read")
        self.assertFalse(existing["ok"], existing)
        self.assertEqual((self.ws / "sub" / "nested.txt").read_text(encoding="utf-8"),
                         "nested read\n")
        for relative in ("sub/new.txt", "newdir/deep/new.txt"):
            blocked = runtime.call_tool("fake", "fs_write",
                                        {"path": relative, "text": "blocked"},
                                        permission="read")
            self.assertFalse(blocked["ok"], blocked)
            self.assertFalse((self.ws / relative).exists())
        self.assertFalse((self.ws / "newdir").exists())

        env = self._env(runtime, "read")
        temp = env.get("TEMP") or env.get("TMPDIR") or env.get("TMP") or env.get("HOME")
        self.assertTrue(temp)
        self.assertTrue(Path(temp).is_dir())
        self.assertFalse(_is_within(temp, self.ws))
        temp_write = runtime.call_tool(
            "fake", "fs_write", {"path": str(Path(temp) / "private.txt"), "text": "ok"},
            permission="read")
        self.assertTrue(temp_write["ok"], temp_write)
        self.assertEqual((Path(temp) / "private.txt").read_text(encoding="utf-8"), "ok")

        self._network_blocked(runtime, "read")
        if sys.platform.startswith("linux"):
            pair = runtime.call_tool("fake", "socketpair_probe", {}, permission="read")
            self.assertTrue(pair["ok"], pair)
        secret = runtime.call_tool("fake", "secret_echo", {}, permission="read")
        self.assertTrue(secret["ok"], secret)
        self.assertNotIn("s3cr3t-value", secret["output"])
        self.assertIn("***", secret["output"])

        pid = int(runtime.call_tool("fake", "pid_probe", {},
                                    permission="read")["output"])
        child_out = runtime.call_tool("fake", "spawn_child", {}, permission="read")
        self.assertTrue(child_out["ok"], child_out)
        child = int(child_out["output"].split(":", 1)[1])
        self.assertTrue(_wait_until(lambda: pid_alive(child)))
        runtime.close()
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))
        self.assertTrue(_wait_until(lambda: not pid_alive(child)))
        self.assertFalse(Path(temp).exists())
        if sys.platform == "win32":
            from core.sandbox import win_profiles
            self.assertEqual(win_profiles._read_state_file(self.state_path), {})

    def test_real_write_profile_rw_outside_network_and_timeout_cleanup(self):
        runtime = self.make_runtime("write")
        from core.proc_panel import pid_alive
        status = runtime.profile_status("fake")
        self.assertTrue(status["allowed"], status)
        self.assertEqual(status["mode"], "sandbox")
        found = runtime.discover("fake")
        self.assertEqual(found["profile_mode"], "sandbox")

        wrote = runtime.call_tool("fake", "fs_write",
                                  {"path": "new.txt", "text": "written"},
                                  permission="write")
        self.assertTrue(wrote["ok"], wrote)
        self.assertEqual((self.ws / "new.txt").read_text(encoding="utf-8"), "written")
        read = runtime.call_tool("fake", "fs_read", {"path": "new.txt"},
                                 permission="write")
        self.assertTrue(read["ok"], read)
        self.assertEqual(read["output"], "OK:written")

        escape = self.outside / "escaped.txt"
        denied = runtime.call_tool("fake", "fs_write",
                                   {"path": str(escape), "text": "escape"},
                                   permission="write")
        self.assertFalse(denied["ok"], denied)
        self.assertFalse(escape.exists())
        self._network_blocked(runtime, "write")

        env = self._env(runtime, "write")
        temp = env.get("TEMP") or env.get("TMPDIR") or env.get("TMP") or env.get("HOME")
        self.assertTrue(temp)
        self.assertFalse(_is_within(temp, self.ws))
        pid = int(runtime.call_tool("fake", "pid_probe", {},
                                    permission="write")["output"])
        timed = runtime.call_tool("fake", "slow", {"seconds": 5},
                                  permission="write", timeout=0.5)
        self.assertFalse(timed["ok"], timed)
        self.assertEqual(timed["meta"]["error_kind"], "mcp_timeout")
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))
        self.assertFalse(Path(temp).exists())
        again = runtime.call_tool("fake", "pid_probe", {}, permission="write")
        self.assertTrue(again["ok"], again)
        again_pid = int(again["output"])
        runtime.close()
        self.assertTrue(_wait_until(lambda: not pid_alive(again_pid)))
        if sys.platform == "win32":
            from core.sandbox import win_profiles
            self.assertEqual(win_profiles._read_state_file(self.state_path), {})


if __name__ == "__main__":
    unittest.main()
