# -*- coding: utf-8 -*-
"""L1 自动口令 + 自动登录：接口、工具守卫与 --open 自动登录地址。

- post_sys：/api/sandbox 切 L1 先生成口令并 Set-Cookie，失败 400 不改级别；
  /api/sandbox/accept 确认降级后生成口令并 Set-Cookie。
- ctl.exec_tool：requested/effective L1 且无 token 时在审批/审计前拒绝触宿主机工具；
  off/L2 不受影响，非宿主机工具不受影响。
- app.main：--open 与单实例用 authguard.login_url 打开根页面。
"""
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app as panel_app  # noqa: E402
import ctl  # noqa: E402
from api import post_sys  # noqa: E402
from core import authguard  # noqa: E402


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# post_sys 两个沙箱接口：生成口令 / 失败 400 / Set-Cookie
# ---------------------------------------------------------------------------

class _FakeHandler:
    def __init__(self):
        self.error = None
        self.json = None

    def _error(self, message, status=400):
        self.error = (message, status)

    def _json(self, payload, status=200, extra=None):
        self.json = (payload, status, extra)


class _FakeSandbox:
    def __init__(self, events=None):
        self.events = events if events is not None else []
        self.result = {"requested": "L1", "effective": "L1"}

    def set_requested_level(self, level):
        self.events.append(("set", level))
        return self.result

    def accept_downgrade(self):
        self.events.append(("accept",))
        return self.result


class SandboxEndpointTokenTest(unittest.TestCase):
    def _call_config(self, payload):
        h = _FakeHandler()
        events = []
        A = mock.Mock()
        A.sandbox = _FakeSandbox(events)
        post_sys.post_14b_sandbox_config(h, "/api/sandbox", payload, A)
        return h, A, events

    def test_switch_to_l1_generates_and_sets_cookie(self):
        calls = []
        with mock.patch.object(post_sys.l1auth, "ensure_for_level",
                               side_effect=lambda level: calls.append(level) or "NEW") as ens, \
                mock.patch.object(post_sys.authguard, "panel_token", return_value="NEW"):
            h, A, events = self._call_config({"level": "L1"})
        ens.assert_called_once_with("L1")
        self.assertIsNone(h.error)
        payload, status, extra = h.json
        self.assertEqual(status, 200)
        self.assertEqual(payload["requested"], "L1")
        self.assertEqual(extra, [("Set-Cookie", authguard.cookie_header("NEW"))])
        self.assertEqual(events, [("set", "L1")])

    def test_switch_to_l1_ensure_failure_is_400_and_keeps_level(self):
        def boom(_level):
            raise authguard.TokenError("无法自动生成访问口令（[panel] token）：denied")
        with mock.patch.object(post_sys.l1auth, "ensure_for_level", side_effect=boom):
            h, A, events = self._call_config({"level": "L1"})
        self.assertIsNone(h.json)
        msg, status = h.error
        self.assertEqual(status, 400)
        self.assertIn("无法为 L1 自动生成访问口令", msg)
        self.assertIn("请检查配置写入权限，或改用 L2/L3", msg)
        self.assertEqual(events, [], "口令准备失败时不能改变沙箱级别")

    def test_switch_to_l2_keeps_token_and_sets_cookie_when_present(self):
        with mock.patch.object(post_sys.l1auth, "ensure_for_level", return_value="") as ens, \
                mock.patch.object(post_sys.authguard, "panel_token", return_value="EXIST"):
            h, A, events = self._call_config({"level": "L2"})
        ens.assert_called_once_with("L2")
        self.assertIsNone(h.error)
        _payload, status, extra = h.json
        self.assertEqual(status, 200)
        self.assertEqual(extra, [("Set-Cookie", authguard.cookie_header("EXIST"))])
        self.assertEqual(events, [("set", "L2")])

    def test_switch_without_any_token_has_no_cookie(self):
        with mock.patch.object(post_sys.l1auth, "ensure_for_level", return_value="") as ens, \
                mock.patch.object(post_sys.authguard, "panel_token", return_value=""):
            h, A, events = self._call_config({"level": "off"})
        ens.assert_called_once_with("off")
        self.assertIsNone(h.error)
        self.assertIsNone(h.json[2])
        self.assertEqual(events, [("set", "off")])

    def test_missing_level_is_400_without_generation(self):
        with mock.patch.object(post_sys.l1auth, "ensure_for_level") as ens:
            h, A, events = self._call_config({})
        ens.assert_not_called()
        self.assertEqual(h.error[1], 400)
        self.assertEqual(events, [])

    def _call_accept(self, events=None):
        h = _FakeHandler()
        events = events if events is not None else []
        A = mock.Mock()
        A.sandbox = _FakeSandbox(events)
        post_sys.post_14c_sandbox_accept(h, "/api/sandbox/accept", {}, A)
        return h, events

    def test_accept_generates_token_after_accept_and_sets_cookie(self):
        events = []
        def ensure(values=None):
            events.append(("ensure",))
            return "NEW"
        with mock.patch.object(post_sys.l1auth, "ensure_for_current", side_effect=ensure):
            h, events = self._call_accept(events)
        self.assertIsNone(h.error)
        payload, status, extra = h.json
        self.assertEqual(status, 200)
        self.assertEqual(payload["requested"], "L1")
        self.assertEqual(extra, [("Set-Cookie", authguard.cookie_header("NEW"))])
        self.assertEqual([e[0] for e in events], ["accept", "ensure"])

    def test_accept_ensure_failure_is_400(self):
        with mock.patch.object(post_sys.l1auth, "ensure_for_current",
                               side_effect=authguard.TokenError("nope")):
            h, events = self._call_accept()
        self.assertIsNone(h.json)
        msg, status = h.error
        self.assertEqual(status, 400)
        self.assertIn("无法为 L1 自动生成访问口令", msg)
        self.assertIn("请检查配置写入权限，或改用 L2/L3", msg)
        self.assertEqual([e[0] for e in events], ["accept"])

    def test_accept_without_token_has_no_cookie(self):
        with mock.patch.object(post_sys.l1auth, "ensure_for_current", return_value=""):
            h, events = self._call_accept()
        self.assertIsNone(h.error)
        self.assertIsNone(h.json[2])


# ---------------------------------------------------------------------------
# ctl.exec_tool 守卫
# ---------------------------------------------------------------------------

class CtlExecGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="l1-guard-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.conf = {"sandbox": {"level": "L1"}}
        self.sandbox_calls = []
        self.local_calls = []
        self.approval_calls = []
        self.audit_calls = []
        patches = [
            mock.patch.object(ctl, "tools_state",
                              return_value={"level": "full", "workspace": str(self.tmp)}),
            mock.patch.object(ctl, "parse_conf", side_effect=lambda: self.conf),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "run", side_effect=self._local_run),
            mock.patch.object(ctl.sandbox, "run_tool", side_effect=self._sandbox_run),
            mock.patch.object(ctl.approval, "check", side_effect=self._approval_check),
            mock.patch.object(ctl.shellguard, "audit", side_effect=self._audit),
            mock.patch.object(ctl.authguard, "panel_token", return_value=""),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _local_run(self, name, args, level, ws, web_ok=None):
        self.local_calls.append((name, ws))
        return {"ok": True, "tool": name, "output": "local"}

    def _sandbox_run(self, name, args, workspace, permission, **kwargs):
        self.sandbox_calls.append((name, workspace, kwargs.get("values")))
        return {"ok": True, "tool": name, "output": "sandbox"}

    def _approval_check(self, *a, **k):
        self.approval_calls.append(a)
        return {"needs_confirm": False}

    def _audit(self, event):
        self.audit_calls.append(event)
        return {"ok": True}

    def _payload(self, **kw):
        payload = {"name": "read_file", "args": {"path": "x.txt"}, "level": "read",
                   "workspace": str(self.tmp), "conv": "c1"}
        payload.update(kw)
        return payload

    def test_l1_without_token_blocks_before_approval_and_audit(self):
        r = ctl.exec_tool(self._payload(name="run_command",
                                        args={"command": "echo hi"}))
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(r.get("tool"), "run_command")
        self.assertIn("访问口令", r.get("error", ""))
        self.assertIn("L2/L3", r.get("error", ""))
        self.assertIn("重启面板", r.get("hint", ""))
        self.assertEqual(self.sandbox_calls, [])
        self.assertEqual(self.local_calls, [])
        self.assertEqual(self.approval_calls, [], "守卫必须在审批/签票之前")
        self.assertEqual(self.audit_calls, [], "守卫必须在任何审计写入之前")

    def test_l1_with_token_reaches_sandbox(self):
        with mock.patch.object(ctl.authguard, "panel_token", return_value="tok"):
            r = ctl.exec_tool(self._payload())
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(len(self.sandbox_calls), 1)
        self.assertEqual(self.local_calls, [])
        self.assertEqual(len(self.approval_calls), 1)

    def test_off_without_token_not_blocked(self):
        self.conf = {"sandbox": {"level": "off"}}
        r = ctl.exec_tool(self._payload())
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(len(self.sandbox_calls), 1)

    def test_l2_effective_l2_without_token_not_blocked(self):
        self.conf = {"sandbox": {"level": "L2"}}
        with mock.patch.object(ctl.l1auth.sandbox.engine, "status",
                               return_value={"effective": "L2"}):
            r = ctl.exec_tool(self._payload())
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(len(self.sandbox_calls), 1)

    def test_l2_degraded_to_l1_without_token_blocked(self):
        self.conf = {"sandbox": {"level": "L2"}}
        with mock.patch.object(ctl.l1auth.sandbox.engine, "status",
                               return_value={"effective": "L1"}):
            r = ctl.exec_tool(self._payload())
        self.assertFalse(r.get("ok"), r)
        self.assertIn("访问口令", r.get("error", ""))
        self.assertEqual(self.sandbox_calls, [])
        self.assertEqual(self.approval_calls, [])

    def test_l3_degraded_to_l1_without_token_blocked(self):
        self.conf = {"sandbox": {"level": "L3"}}
        with mock.patch.object(ctl.l1auth.sandbox.engine, "status",
                               return_value={"effective": "L1"}):
            r = ctl.exec_tool(self._payload())
        self.assertFalse(r.get("ok"), r)
        self.assertIn("访问口令", r.get("error", ""))
        self.assertEqual(self.sandbox_calls, [])

    def test_non_host_tool_not_blocked_at_l1(self):
        r = ctl.exec_tool(self._payload(name="web_search", args={"query": "x"}))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(len(self.local_calls), 1)
        self.assertEqual(self.sandbox_calls, [])


# ---------------------------------------------------------------------------
# app.main：--open / 单实例用自动登录地址打开根页面
# ---------------------------------------------------------------------------

class AppOpenLoginUrlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="l1-app-open-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text("[panel]\ntoken = explicit\n", encoding="utf-8")
        self.launcher = self.tmp / "launcher.ps1"
        self.launcher.write_text("", encoding="utf-8")
        self.port = _free_port()
        saved = (panel_app.PANEL_PORT, panel_app.SERVER,
                 panel_app.Handler.panel_port, panel_app.Handler.bind_host)
        def restore():
            (panel_app.PANEL_PORT, panel_app.SERVER,
             panel_app.Handler.panel_port, panel_app.Handler.bind_host) = saved
        self.addCleanup(restore)

    def _common_patches(self):
        return [
            mock.patch.object(panel_app, "CONF", self.conf),
            mock.patch.object(panel_app, "LAUNCHER", self.launcher),
            mock.patch.object(panel_app, "log", lambda *a, **k: None),
            mock.patch.object(panel_app, "IS_WIN", True),
            mock.patch.object(panel_app.l1auth, "ensure_for_current", return_value="explicit"),
            mock.patch.object(panel_app.authguard, "panel_token", return_value="explicit"),
            mock.patch.object(panel_app.authguard, "warning", return_value=""),
        ]

    def test_single_instance_open_uses_auto_login_url(self):
        opened = []
        patches = self._common_patches() + [
            mock.patch.object(panel_app, "panel_running", return_value=True),
            mock.patch.object(panel_app, "open_browser", side_effect=opened.append),
            mock.patch.object(sys, "argv", ["app.py", "--port", str(self.port), "--open"]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(panel_app.main(), 0)
        self.assertEqual(opened, [
            f"http://127.0.0.1:{self.port}/?token=explicit&next=%2F"])

    def test_single_instance_without_open_does_not_open_browser(self):
        opened = []
        patches = self._common_patches() + [
            mock.patch.object(panel_app, "panel_running", return_value=True),
            mock.patch.object(panel_app, "open_browser", side_effect=opened.append),
            mock.patch.object(sys, "argv", ["app.py", "--port", str(self.port)]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(panel_app.main(), 0)
        self.assertEqual(opened, [])

    def test_new_start_timer_opens_auto_login_url_after_bind(self):
        opened = []
        timers = []

        class DummyTimer:
            def __init__(self, delay, fn):
                timers.append((delay, fn))
            def start(self):
                pass

        class DummyServer:
            daemon_threads = False
            def __init__(self, addr, handler):
                self.addr = addr
            def serve_forever(self):
                raise KeyboardInterrupt
            def server_close(self):
                pass

        patches = self._common_patches() + [
            mock.patch.object(panel_app, "panel_running", return_value=False),
            mock.patch.object(panel_app, "open_browser", side_effect=opened.append),
            mock.patch.object(panel_app, "ThreadingHTTPServer", DummyServer),
            mock.patch.object(panel_app.threading, "Timer", DummyTimer),
            mock.patch.object(panel_app.sandbox, "cleanup_on_startup",
                              return_value={"supported": False}),
            mock.patch.object(panel_app.sandbox, "cleanup_on_exit",
                              return_value={"supported": False}),
            mock.patch.object(panel_app, "_keepalive_refresh_async", lambda: None),
            mock.patch.object(panel_app, "restore_keepalive_async", lambda: None),
            mock.patch.object(sys, "argv", ["app.py", "--port", str(self.port), "--open"]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.assertEqual(panel_app.main(), 0)
        self.assertEqual(opened, [], "定时器回调在浏览器打开前不应被同步调用")
        self.assertEqual(len(timers), 1)
        delay, fn = timers[0]
        self.assertAlmostEqual(delay, 0.6)
        fn()
        self.assertEqual(opened, [
            f"http://127.0.0.1:{self.port}/?token=explicit&next=%2F"])

if __name__ == "__main__":
    unittest.main()
