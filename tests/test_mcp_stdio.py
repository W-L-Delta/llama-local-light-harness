# -*- coding: utf-8 -*-
"""假 stdio MCP server：initialize/list/call、超时、取消、脱敏、截断与进程树清理。"""
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core.mcp_client import StdioMcpClient  # noqa: E402
from core.mcp_errors import (McpCancelled, McpConfigError, McpProtocolError,  # noqa: E402
                             McpTimeoutError, McpVersionError)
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


def _force_kill(pid):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5)
        else:
            os.kill(int(pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001
        pass


class StdioClientTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-stdio-")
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
        return stdio_config("fake", self.script, env=env_refs, **overrides)

    def client(self, config, env):
        client = StdioMcpClient(config, environ=env)
        self.addCleanup(client.close)
        return client

    def test_lazy_start_initialize_list_call_and_request_ids(self):
        pidfile = self.tmp / "parent.pid"
        idsfile = self.tmp / "ids.txt"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile), TLH_TEST_IDS_FILE=str(idsfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE",
                              "FAKE_IDS_FILE": "env:TLH_TEST_IDS_FILE"})
        client = self.client(config, env)
        self.assertIsNone(client.pid)
        self.assertFalse(pidfile.exists())
        init = client.initialize()
        self.assertEqual(init["serverInfo"]["version"], "1.0.0")
        self.assertTrue(client.is_running)
        self.assertEqual(int(pidfile.read_text(encoding="utf-8")), client.pid)
        tools = client.list_tools()
        names = [tool["name"] for tool in tools]
        self.assertIn("echo", names)
        self.assertIn("invalid_annotation", names)
        result = client.call_tool("echo", {"text": "你好"})
        self.assertEqual(result["content"][0]["text"], "你好")
        ids = [line.strip() for line in idsfile.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(ids, ["1", "2", "3"])
        self.assertNotIn("s3cr3t-value", client.stderr_text())
        self.assertTrue(client.stderr_info()["chars"] == 0)
        pid = client.pid
        client.close()
        self.assertFalse(client.is_running)
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))

    def test_missing_env_reference_fails_before_start(self):
        config = self.config()
        with self.assertRaises(McpConfigError) as ctx:
            StdioMcpClient(config, environ={})
        self.assertIn("TLH_TEST_MCP_TOKEN", str(ctx.exception))
        self.assertNotIn("s3cr3t-value", str(ctx.exception))

    def test_timeout_kills_parent_and_next_call_restarts(self):
        pidfile = self.tmp / "timeout.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"}, timeout=0.5)
        client = self.client(config, env)
        client.initialize()
        pid = client.pid
        with self.assertRaises(McpTimeoutError):
            client.call_tool("slow", {"seconds": 5})
        self.assertFalse(client.is_running)
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))
        again = client.call_tool("echo", {"text": "重试由调用方决定"})
        self.assertEqual(again["content"][0]["text"], "重试由调用方决定")
        self.assertNotEqual(client.pid, pid)

    def test_cancel_kills_process(self):
        pidfile = self.tmp / "cancel.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"}, timeout=5.0)
        client = self.client(config, env)
        client.initialize()
        pid = client.pid
        cancel = threading.Event()
        caught = []

        def run():
            try:
                client.call_tool("slow", {"seconds": 5}, cancel=cancel)
            except Exception as exc:  # noqa: BLE001
                caught.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        time.sleep(0.15)
        cancel.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(caught)
        self.assertIsInstance(caught[0], McpCancelled)
        self.assertFalse(client.is_running)
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))

    def test_stderr_redacted_truncated_and_callback(self):
        seen = []
        env = self.environ(TLH_TEST_STDERR_ON_START="1")
        config = self.config({"FAKE_STDERR_ON_START": "env:TLH_TEST_STDERR_ON_START"})
        client = StdioMcpClient(config, environ=env, on_stderr=seen.append,
                                max_stderr_chars=120)
        self.addCleanup(client.close)
        client.initialize()
        self.assertTrue(_wait_until(
            lambda: "start token=" in client.stderr_text()))
        text = client.stderr_text()
        self.assertNotIn("s3cr3t-value", text)
        self.assertIn("***", text)
        self.assertNotIn("s3cr3t-value", "".join(seen))
        client.call_tool("noise", {})
        self.assertTrue(_wait_until(lambda: client.stderr_info()["truncated"]))
        info = client.stderr_info()
        self.assertLessEqual(info["chars"], 120)
        self.assertNotIn("s3cr3t-value", info["text"])

    def test_oversized_stdout_message_is_rejected_and_process_killed(self):
        pidfile = self.tmp / "huge.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"})
        client = StdioMcpClient(config, environ=env, max_message_bytes=4096)
        self.addCleanup(client.close)
        client.initialize()
        pid = client.pid
        with self.assertRaises(McpProtocolError):
            client.call_tool("huge", {})
        self.assertFalse(client.is_running)
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))

    def test_process_tree_cleanup_on_close(self):
        pidfile = self.tmp / "tree.pid"
        childfile = self.tmp / "child.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile),
                           TLH_TEST_CHILD_PIDFILE=str(childfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE",
                              "FAKE_CHILD_PIDFILE": "env:TLH_TEST_CHILD_PIDFILE"})
        client = self.client(config, env)
        client.initialize()
        result = client.call_tool("spawn_child", {})
        text = result["content"][0]["text"]
        child_pid = int(text.split(":", 1)[1])
        parent_pid = client.pid
        self.addCleanup(lambda: _force_kill(child_pid) if pid_alive(child_pid) else None)
        self.assertTrue(_wait_until(lambda: pid_alive(child_pid)))
        self.assertEqual(int(childfile.read_text(encoding="utf-8")), child_pid)
        client.close()
        self.assertTrue(_wait_until(lambda: not pid_alive(parent_pid)))
        self.assertTrue(_wait_until(lambda: not pid_alive(child_pid)))

    def test_pinned_version_mismatch_refuses_and_cleans_up(self):
        pidfile = self.tmp / "pin.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                             pinned_version="2.0.0")
        client = self.client(config, env)
        with self.assertRaises(McpVersionError):
            client.initialize()
        self.assertFalse(client.is_running)
        self.assertTrue(_wait_until(
            lambda: not pid_alive(int(pidfile.read_text(encoding="utf-8")))))

    def test_close_is_idempotent_and_can_restart(self):
        env = self.environ()
        client = self.client(self.config(), env)
        client.close()
        client.close()
        client.initialize()
        self.assertTrue(client.is_running)
        client.close()
        self.assertFalse(client.is_running)

    def test_idle_timeout_exits_and_next_call_restarts(self):
        pidfile = self.tmp / "idle.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                             idle_timeout_s=0.2)
        client = self.client(config, env)
        client.initialize()
        pid = client.pid
        self.assertIsNotNone(pid)
        self.assertTrue(_wait_until(lambda: not client.is_running))
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))
        self.assertEqual(client.idle_exit_count, 1)
        self.assertIsNone(client.pid)
        again = client.call_tool("echo", {"text": "重启"})
        self.assertEqual(again["content"][0]["text"], "重启")
        self.assertIsNotNone(client.pid)
        self.assertNotEqual(client.pid, pid)

    def test_idle_timeout_zero_disables_exit(self):
        pidfile = self.tmp / "idle-zero.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                             idle_timeout_s=0)
        client = self.client(config, env)
        client.initialize()
        pid = client.pid
        time.sleep(0.4)
        self.assertTrue(client.is_running)
        self.assertEqual(client.call_tool("echo", {"text": "still"})["content"][0]["text"],
                         "still")
        self.assertEqual(client.pid, pid)
        self.assertEqual(client.idle_exit_count, 0)

    def test_active_call_longer_than_idle_timeout_is_not_killed(self):
        pidfile = self.tmp / "idle-active.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                             idle_timeout_s=0.2)
        client = self.client(config, env)
        client.initialize()
        pid = client.pid
        result = client.call_tool("slow", {"seconds": 0.45})
        self.assertEqual(result["content"][0]["text"], "slept")
        self.assertTrue(client.is_running)
        self.assertEqual(client.pid, pid)
        self.assertTrue(_wait_until(lambda: not client.is_running))
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))
        self.assertEqual(client.idle_exit_count, 1)

    def test_idle_timeout_cleans_child_process_tree(self):
        pidfile = self.tmp / "idle-tree.pid"
        childfile = self.tmp / "idle-child.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile),
                           TLH_TEST_CHILD_PIDFILE=str(childfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE",
                              "FAKE_CHILD_PIDFILE": "env:TLH_TEST_CHILD_PIDFILE"},
                             idle_timeout_s=0.25)
        client = self.client(config, env)
        client.initialize()
        parent = client.pid
        result = client.call_tool("spawn_child", {})
        child = int(result["content"][0]["text"].split(":", 1)[1])
        self.addCleanup(lambda: _force_kill(child) if pid_alive(child) else None)
        self.assertTrue(_wait_until(lambda: not pid_alive(parent)))
        self.assertTrue(_wait_until(lambda: not pid_alive(child)))
        self.assertEqual(client.idle_exit_count, 1)

    def test_cancel_and_close_cleanup_idle_timer(self):
        pidfile = self.tmp / "idle-cancel.pid"
        env = self.environ(TLH_TEST_PIDFILE=str(pidfile))
        config = self.config({"FAKE_PIDFILE": "env:TLH_TEST_PIDFILE"},
                             idle_timeout_s=0.2)
        client = self.client(config, env)
        client.initialize()
        pid = client.pid
        cancel = threading.Event()
        caught = []

        def run():
            try:
                client.call_tool("slow", {"seconds": 5}, cancel=cancel)
            except Exception as exc:  # noqa: BLE001
                caught.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        time.sleep(0.1)
        cancel.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(caught and isinstance(caught[0], McpCancelled))
        self.assertTrue(_wait_until(lambda: not pid_alive(pid)))
        self.assertEqual(client.idle_exit_count, 0)
        time.sleep(0.25)
        self.assertFalse(client.is_running)
        client.close()
        self.assertIsNone(client._idle_timer)


if __name__ == "__main__":
    unittest.main()
