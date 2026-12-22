# -*- coding: utf-8 -*-
"""2026-12-23 安全加固回归：审批授权撤销、HTTP 总时限、Host / Sec-Fetch-Site。

三块：
1. 权限/工具/信任询问模式变严时，撤销会话的「始终允许」grant；升权、工具增加、
   询问放宽与无关字段变化不撤（只清 asked）。
2. `http_request` 与 `web_fetch` 直连增加总 deadline：慢速滴流（响应体或响应头）
   在总时限内中止并报「读取超时」，快速响应/截断语义不变。
3. `_guard`：缺 Host 拒绝、正常 Host 通过；`Sec-Fetch-Site: cross-site` 拒绝；
   same-origin / same-site / none / 无该头通过。
"""

import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import runtime  # noqa: E402
from agent.view import SessionView  # noqa: E402
from core import approval, authguard, fetch, net, panelsess  # noqa: E402
from core.webconf import WEB  # noqa: E402
from httpbase import PanelHTTPBase  # noqa: E402


def make_view(*, conv="h1", perm="full", tools=("read_file", "write_file", "run_command"),
              tools_sig="", trust="standard", ask="kind", limits=None):
    return SessionView(
        conv=conv, perm=perm, effective_perm=perm, workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=100,
        tool_names=tuple(tools),
        all_tools=("read_file", "write_file", "run_command", "http_request"),
        tool_levels={"read_file": "read", "write_file": "write", "run_command": "full"},
        trust_level=trust, trust_ask=ask, tool_limits=dict(limits or {}),
        tools_sig=tools_sig,
    )


class GrantRevokeCase(unittest.TestCase):
    """runtime.permission_note_for：签名变严时撤 grant；升权/放宽/无关不撤。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-grant-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._old_paths = (panelsess.SESS_FILE, panelsess.MSG_DIR,
                           panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR)
        panelsess.SESS_FILE = self.tmp / "chat-sessions.json"
        panelsess.MSG_DIR = self.tmp / "session-messages"
        panelsess.SESS_BACKUP_DIR = self.tmp / "backups"
        panelsess.DELETED_DIR = self.tmp / "backups" / "deleted"
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""
        self._old_approval = (approval.STATE_FILE, approval.AUDIT_FILE)
        approval.STATE_FILE = self.tmp / "approval-state.json"
        approval.AUDIT_FILE = self.tmp / "approval.log"
        approval._STATE = None
        approval._TICKETS.clear()
        self._ask = mock.patch.object(approval, "_ask_mode", lambda role: "always")
        self._ask.start()
        self.addCleanup(self._restore)

    def _restore(self):
        self._ask.stop()
        (panelsess.SESS_FILE, panelsess.MSG_DIR, panelsess.SESS_BACKUP_DIR,
         panelsess.DELETED_DIR) = self._old_paths
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""
        (approval.STATE_FILE, approval.AUDIT_FILE) = self._old_approval
        approval._STATE = None
        approval._TICKETS.clear()

    def _write_conv(self, cid="h1", perm="full", tools_sig=""):
        conv = {"id": cid, "title": "会话", "perm": perm,
                "messages": [{"role": "user", "content": "q"}]}
        if tools_sig:
            conv["toolsSig"] = tools_sig
        panelsess.save_sessions({
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": cid, "updatedAt": 1,
            "workspaces": [{"id": "w1", "name": "w", "folder": "D:/ws",
                            "includeListing": False, "convs": [conv]}],
        })

    def _record(self, view):
        """模拟首轮：只记录签名（首见不提醒）。返回写入的签名。"""
        self._write_conv(cid=view.conv, perm=view.perm)
        self.assertEqual(runtime.permission_note_for(view), "")
        return runtime.tools_signature(view)

    def _grant(self, conv="h1"):
        self.assertTrue(approval.grant(conv, "run_command")["ok"])

    def _check(self, level="full"):
        return approval.check("h1", "run_command", {"command": "echo hi"},
                              level, "base", "D:/ws")

    def _audit_text(self):
        path = self.tmp / "approval.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    # ---- 变严 → 撤销 ------------------------------------------------------
    def test_perm_downgrade_with_tool_removal_revokes_grant(self):
        old = make_view()
        sig = self._record(old)
        self._grant()
        before = self._check("full")
        self.assertFalse(before["needs_confirm"])
        self.assertTrue(before["was_granted"], "grant 生效时 check 必须标出 was_granted")

        low = make_view(perm="write", tools=("read_file", "write_file"), tools_sig=sig)
        note = runtime.permission_note_for(low)
        self.assertIn("已移除工具", note)
        self.assertIn("run_command", note)
        self.assertEqual(approval.snapshot("h1")["grants"], [])
        after = self._check("write")
        self.assertTrue(after["needs_confirm"], "降权撤 grant 后再次 check 必须要求确认")
        self.assertFalse(after["was_granted"])
        self.assertIn('"event": "revoke"', self._audit_text())

    def test_tool_removed_alone_revokes_grant(self):
        old = make_view(perm="full", tools=("read_file", "write_file", "run_command"))
        sig = self._record(old)
        self._grant()
        new = make_view(perm="full", tools=("read_file", "write_file"), tools_sig=sig)
        note = runtime.permission_note_for(new)
        self.assertIn("已移除工具", note)
        self.assertEqual(approval.snapshot("h1")["grants"], [])
        self.assertTrue(self._check("full")["needs_confirm"])

    def test_perm_downgrade_alone_revokes_grant(self):
        old = make_view(perm="full", tools=("run_command",))
        sig = self._record(old)
        self._grant()
        # 工具名单不变、仅有效权限降级，也要撤销（不能靠「工具还在」保留旧授权）。
        new = make_view(perm="write", tools=("run_command",), tools_sig=sig)
        runtime.permission_note_for(new)
        self.assertEqual(approval.snapshot("h1")["grants"], [])
        self.assertTrue(self._check("write")["needs_confirm"])

    def test_stricter_ask_revokes_grant(self):
        old = make_view(trust="lenient", ask="risk")
        sig = self._record(old)
        self._grant()
        new = make_view(trust="conservative", ask="always", tools_sig=sig)
        runtime.permission_note_for(new)
        self.assertEqual(approval.snapshot("h1")["grants"], [])
        after = self._check("full")
        self.assertTrue(after["needs_confirm"])
        self.assertFalse(after["was_granted"])

    def test_lowered_tool_limit_revokes_grant(self):
        old = make_view(trust="custom", ask="kind", limits={"run_command": 5})
        sig = self._record(old)
        self._grant()
        new = make_view(trust="custom", ask="kind", limits={"run_command": 2}, tools_sig=sig)
        runtime.permission_note_for(new)
        self.assertEqual(approval.snapshot("h1")["grants"], [])
        self.assertTrue(self._check("full")["needs_confirm"])

    def test_legacy_array_signature_detects_removal(self):
        legacy = json.dumps(["full", ["read_file", "run_command"]])
        self._write_conv(perm="full", tools_sig=legacy)
        self._grant()
        new = make_view(perm="full", tools=("read_file",), tools_sig=legacy)
        note = runtime.permission_note_for(new)
        self.assertIn("已移除工具", note)
        self.assertEqual(approval.snapshot("h1")["grants"], [])

    # ---- 升权 / 放宽 / 无关 → 保留 ----------------------------------------
    def test_tool_added_keeps_grant(self):
        old = make_view(perm="write", tools=("read_file", "write_file", "run_command"))
        sig = self._record(old)
        self._grant()
        new = make_view(perm="write",
                        tools=("read_file", "write_file", "run_command", "http_request"),
                        tools_sig=sig)
        note = runtime.permission_note_for(new)
        self.assertIn("新增可用工具", note)
        self.assertEqual(approval.snapshot("h1")["grants"], ["run_command"],
                         "工具增加（升权）不撤「始终允许」")
        after = self._check("write")
        self.assertFalse(after["needs_confirm"])
        self.assertTrue(after["was_granted"])

    def test_perm_upgrade_keeps_grant(self):
        old = make_view(perm="write", tools=("read_file", "write_file", "run_command"))
        sig = self._record(old)
        self._grant()
        new = make_view(perm="full", tools=("read_file", "write_file", "run_command"),
                        tools_sig=sig)
        self.assertEqual(runtime.permission_note_for(new), "")
        self.assertEqual(approval.snapshot("h1")["grants"], ["run_command"])
        after = self._check("full")
        self.assertFalse(after["needs_confirm"])
        self.assertTrue(after["was_granted"])

    def test_looser_ask_keeps_grant(self):
        old = make_view(trust="conservative", ask="always")
        sig = self._record(old)
        self._grant()
        new = make_view(trust="lenient", ask="risk", tools_sig=sig)
        self.assertEqual(runtime.permission_note_for(new), "")
        self.assertEqual(approval.snapshot("h1")["grants"], ["run_command"])
        after = self._check("full")
        self.assertFalse(after["needs_confirm"])
        self.assertTrue(after["was_granted"])

    def test_unrelated_field_change_keeps_grant_and_clears_asked(self):
        old = make_view(trust="standard", ask="kind", limits={"run_command": 2})
        sig = self._record(old)
        self._grant()
        approval._STATE["convs"]["h1"]["asked"] = ["exec!"]
        # 信任档换成 custom、限额调高（放宽）：签名变化但没有任何收紧
        new = make_view(trust="custom", ask="kind", limits={"run_command": 5}, tools_sig=sig)
        self.assertEqual(runtime.permission_note_for(new), "")
        snap = approval.snapshot("h1")
        self.assertEqual(snap["grants"], ["run_command"], "无关字段变化不撤 grant")
        self.assertEqual(snap["asked"], [], "签名变化仍清「同类已问过」")
        self.assertIn("reset-asked", self._audit_text())

    def test_persist_false_never_revokes_or_clears(self):
        old = make_view()
        sig = self._record(old)
        self._grant()
        approval._STATE["convs"]["h1"]["asked"] = ["exec!"]
        low = make_view(perm="read", tools=("read_file",), tools_sig=sig)
        note = runtime.permission_note_for(low, persist=False)
        self.assertIn("已移除工具", note)
        snap = approval.snapshot("h1")
        self.assertEqual(snap["grants"], ["run_command"], "persist=False 不写审批状态")
        self.assertEqual(snap["asked"], ["exec!"])

    # ---- 没有旧签名可比时（首见 / 旧数据）-------------------------------
    def test_reupgrade_after_revoke_does_not_restore_grant(self):
        """审计怀疑 2 的核心序列：grant → 降权 → 再升权，不能恢复免审批。"""
        old = make_view()
        sig = self._record(old)
        self._grant()
        low = make_view(perm="write", tools=("read_file", "write_file"), tools_sig=sig)
        runtime.permission_note_for(low)
        self.assertEqual(approval.snapshot("h1")["grants"], [])
        back = make_view(perm="full", tools=("read_file", "write_file", "run_command"),
                         tools_sig=runtime.tools_signature(low))
        note = runtime.permission_note_for(back)
        self.assertIn("新增可用工具", note)
        self.assertEqual(approval.snapshot("h1")["grants"], [],
                         "升权不会把已撤销的授权带回来")
        after = self._check("full")
        self.assertTrue(after["needs_confirm"])
        self.assertFalse(after["was_granted"])

    def test_first_sight_drops_grant_for_unavailable_tool(self):
        self._write_conv(perm="read", tools_sig="")
        self._grant()
        first = make_view(perm="read", tools=("read_file",), tools_sig="")
        self.assertEqual(runtime.permission_note_for(first), "")
        self.assertEqual(approval.snapshot("h1")["grants"], [],
                         "没有旧签名的旧会话：当前不存在的工具授权不能留到以后复活")

    def test_first_sight_keeps_grant_for_available_tool(self):
        self._write_conv(perm="full", tools_sig="")
        self._grant()
        first = make_view(perm="full", tools=("run_command",), tools_sig="")
        self.assertEqual(runtime.permission_note_for(first), "")
        self.assertEqual(approval.snapshot("h1")["grants"], ["run_command"],
                         "当前仍可用的旧授权保留（不扩大撤销范围）")


class _DripHandler(BaseHTTPRequestHandler):
    """本地回环：快响应 + 响应体慢滴流 + 响应头慢滴流 + 大响应（截断用）。"""

    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        if self.path == "/fast":
            body = b"fast response"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/redir-slow":
            self.send_response(302)
            self.send_header("Location", "/drip")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/big":
            body = b"y" * 300
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/drip":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "4096")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                for _ in range(50):     # 最多约 10 秒，够覆盖 0.8s 的 deadline 余量
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
            return
        if self.path == "/drip-header":
            self.close_connection = True
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n")
                self.wfile.flush()
                for _ in range(50):
                    self.wfile.write(b"X-Slow: 1\r\n")
                    self.wfile.flush()
                    time.sleep(0.2)
                self.wfile.write(b"Content-Length: 2\r\n\r\nok")
                self.wfile.flush()
            except OSError:
                pass
            return
        self.send_error(404)

    def log_message(self, *args):
        pass


class HttpDeadlineCase(unittest.TestCase):
    """总时限：慢速滴流不能无限拖；快请求、截断语义保持不变。"""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _DripHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._web = dict(WEB)
        self.addCleanup(self._restore)
        # 逐次超时给 0.5s：配合把总时限常量 patch 成 0.8s，总时限=max(常量, 逐次超时)。
        WEB.update({"block_private": True, "use_system_proxy": False,
                    "timeout": 0.5, "render": "off", "jina": False,
                    "search_fallback": False, "site_api": False})
        resolver = mock.patch.object(net, "_resolve_checked", return_value=["127.0.0.1"])
        blocker = mock.patch.object(net, "_ip_blocked", lambda ip: False)
        resolver.start()
        blocker.start()
        self.addCleanup(resolver.stop)
        self.addCleanup(blocker.stop)

    def _restore(self):
        WEB.clear()
        WEB.update(self._web)

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def _timed(self, func):
        t0 = time.monotonic()
        with self.assertRaises(net.HTTPTimeout) as ctx:
            func()
        return ctx.exception, time.monotonic() - t0

    def test_http_request_fast_response_still_works(self):
        out = net.http_request(self._url("/fast"))
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["text"], "fast response")
        self.assertFalse(out["truncated"])

    def test_total_limit_never_shortens_a_larger_timeout(self):
        self.assertEqual(net._total_limit(60.0, 15.0), 60.0)
        self.assertEqual(net._total_limit(60.0, 120.0), 120.0)
        self.assertEqual(net._total_limit(0.8, 0.5), 0.8)

    def test_http_request_slow_body_hits_total_deadline(self):
        with mock.patch.object(net, "HTTP_TOTAL_TIMEOUT", 0.8):
            exc, elapsed = self._timed(
                lambda: net.http_request(self._url("/drip"), timeout=0.5))
        self.assertLess(elapsed, 2.5, "慢速滴流必须在总时限附近结束，不能一直拖")
        self.assertGreaterEqual(elapsed, 0.5)
        self.assertIn("读取超时", str(exc))
        self.assertIsInstance(exc, TimeoutError)
        self.assertIsInstance(exc, ValueError, "既有按 ValueError 捕获的调用方仍要接得住")
        self.assertNotIsInstance(exc, net.SSRFBlocked, "慢速响应是超时，不是 SSRF")
        self.assertIn("总时限", str(exc))

    def test_http_request_slow_headers_hit_total_deadline(self):
        with mock.patch.object(net, "HTTP_TOTAL_TIMEOUT", 0.8):
            exc, elapsed = self._timed(
                lambda: net.http_request(self._url("/drip-header"), timeout=0.5))
        self.assertLess(elapsed, 2.5, "慢速响应头也不能绕过总时限")
        self.assertIn("读取超时", str(exc))

    def test_http_request_truncation_unchanged(self):
        out = net.http_request(self._url("/big"), max_bytes=100)
        self.assertEqual(out["status"], 200)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["raw_bytes"], 100)
        self.assertEqual(len(out["text"]), 100)

    def test_http_get_fast_response_still_works(self):
        final, ctype, text = net._http_get(self._url("/fast"))
        self.assertEqual(final, self._url("/fast"))
        self.assertIn("text/plain", ctype)
        self.assertEqual(text, "fast response")

    def test_http_get_slow_body_hits_total_deadline(self):
        with mock.patch.object(net, "GET_TOTAL_TIMEOUT", 0.8):
            exc, elapsed = self._timed(lambda: net._http_get(self._url("/drip")))
        self.assertLess(elapsed, 2.5)
        self.assertIn("读取超时", str(exc))
        self.assertNotIsInstance(exc, net.SSRFBlocked)

    def test_http_get_slow_headers_hit_total_deadline(self):
        with mock.patch.object(net, "GET_TOTAL_TIMEOUT", 0.8):
            exc, elapsed = self._timed(lambda: net._http_get(self._url("/drip-header")))
        self.assertLess(elapsed, 2.5)
        self.assertIn("读取超时", str(exc))

    def test_http_get_redirect_chain_shares_one_total_deadline(self):
        with mock.patch.object(net, "GET_TOTAL_TIMEOUT", 0.8):
            exc, elapsed = self._timed(lambda: net._http_get(self._url("/redir-slow")))
        self.assertLess(elapsed, 2.5, "重定向后的第二跳仍受同一个总 deadline 约束")
        self.assertIn("读取超时", str(exc))

    def test_web_fetch_direct_timeout_uses_existing_fallback_flow(self):
        """直连超时走既有 except 兜底（不当 SSRF、不返回半截）；全关兜底时抛明确错误。"""
        with mock.patch.object(net, "GET_TOTAL_TIMEOUT", 0.8):
            t0 = time.monotonic()
            with self.assertRaises(ValueError) as ctx:
                fetch.web_fetch(self._url("/drip"))
            elapsed = time.monotonic() - t0
        text = str(ctx.exception)
        self.assertLess(elapsed, 3.0)
        self.assertIn("读取超时", text)
        self.assertIn("直连", text)
        self.assertNotIn("已拒绝（SSRF 防护）", text)


class _GuardHandler:
    """只实现 `_guard()` 用到的属性/方法。"""

    panel_port = 18090
    bind_host = "127.0.0.1"

    def __init__(self, path="/api/state", headers=None):
        self.path = path
        self.headers = dict(headers or {})
        self.errors = []

    def _error(self, message, status=400):
        self.errors.append((message, status))

    def _send(self, *args, **kwargs):
        self.errors.append(("send", args, kwargs))


class GuardHardeningCase(unittest.TestCase):
    """`_guard`：Host 必须存在且为回环；跨站 Sec-Fetch-Site 拒绝；合法请求照常通过。"""

    def _guard(self, headers=None, path="/api/state", token=""):
        handler = _GuardHandler(path, headers)
        with mock.patch.object(authguard, "panel_token", return_value=token):
            ok = PanelHTTPBase._guard(handler)
        return ok, handler

    def _ok_headers(self, **extra):
        return {"Host": "127.0.0.1:18090", **extra}

    def test_missing_host_is_rejected(self):
        ok, handler = self._guard({})
        self.assertFalse(ok, "空 Host 不能当作放行")
        self.assertEqual(handler.errors[-1][1], 400)

    def test_empty_host_is_rejected(self):
        ok, handler = self._guard({"Host": "   "})
        self.assertFalse(ok)
        self.assertIn(handler.errors[-1][1], (400, 403))

    def test_normal_hosts_pass(self):
        for host in ("127.0.0.1:18090", "localhost:18090", "[::1]:18090",
                     "127.0.0.1", "localhost"):
            ok, handler = self._guard({"Host": host})
            self.assertTrue(ok, (host, handler.errors))
            self.assertEqual(handler.errors, [])

    def test_cross_site_rejected_even_for_ping(self):
        for path in ("/api/state", "/api/ping", "/"):
            ok, handler = self._guard(self._ok_headers(**{"Sec-Fetch-Site": "cross-site"}),
                                      path=path)
            self.assertFalse(ok, path)
            self.assertEqual(handler.errors[-1][1], 403)

    def test_same_origin_same_site_none_and_absent_pass(self):
        for value in (None, "same-origin", "same-site", "none", "SAME-ORIGIN"):
            headers = self._ok_headers()
            if value is not None:
                headers["Sec-Fetch-Site"] = value
            ok, handler = self._guard(headers)
            self.assertTrue(ok, (value, handler.errors))
            self.assertEqual(handler.errors, [])

    def test_unknown_fetch_site_rejected(self):
        ok, handler = self._guard(self._ok_headers(**{"Sec-Fetch-Site": "cross-origin"}))
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)

    def test_cross_site_with_allowed_origin_still_rejected(self):
        ok, handler = self._guard(self._ok_headers(**{
            "Origin": "http://127.0.0.1:18090", "Sec-Fetch-Site": "cross-site"}))
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)

    def test_evil_origin_and_evil_host_still_rejected(self):
        ok, handler = self._guard(self._ok_headers(Origin="http://evil.example"))
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)
        ok, handler = self._guard({"Host": "evil.example:18090"})
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 403)

    def test_token_check_still_applies_after_header_checks(self):
        ok, handler = self._guard(self._ok_headers(), token="secret")
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 401)
        # 缺 Host 先于口令：不被当作合法请求，也不泄露 401 流程
        ok, handler = self._guard({}, token="secret")
        self.assertFalse(ok)
        self.assertEqual(handler.errors[-1][1], 400)
        ok, handler = self._guard(self._ok_headers(**{"X-Panel-Token": "secret"}), token="secret")
        self.assertTrue(ok, handler.errors)
        self.assertEqual(handler.errors, [])


if __name__ == "__main__":
    unittest.main()
