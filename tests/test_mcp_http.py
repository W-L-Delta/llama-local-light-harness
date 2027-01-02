# -*- coding: utf-8 -*-
"""本地 ThreadingHTTPServer 上的 HTTP/SSE MCP：会话头、脱敏、流式响应与断线清理。"""
import json
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.mcp_errors import (McpCancelled, McpNetworkError, McpProtocolError,  # noqa: E402
                             McpTimeoutError)
from core.mcp_http import HttpMcpClient  # noqa: E402
from core.mcp_registry import McpRegistry  # noqa: E402
from core.mcp_runtime import McpRuntime  # noqa: E402

BASE_KEYS = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
             "HOME", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL")
SESSION = "sess-123"
PROTOCOL = "2024-11-05"
TOKEN = "Bearer http-secret-123"


def _tool(name):
    return {"name": name, "description": "HTTP 假工具 " + name,
            "inputSchema": {"type": "object",
                            "properties": {"text": {"type": "string"}}}}


class Handler(BaseHTTPRequestHandler):
    records = []
    lock = threading.Lock()
    legacy_queue = None
    legacy_session = "sse-123"
    endpoint_data = None

    def log_message(self, *_args):
        return

    def _json(self, obj, status=200, headers=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _raw(self, status, ctype, data):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        headers = {key.lower(): value for key, value in self.headers.items()}
        with self.lock:
            self.records.append({"path": self.path, "msg": {"method": "GET"},
                                 "headers": headers})
        if not self.path.startswith("/sse"):
            self._raw(404, "text/plain", b"not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        local_queue = queue.Queue()
        with self.lock:
            Handler.legacy_queue = local_queue
        endpoint = self.endpoint_data or (
            "/messages?sessionId=" + Handler.legacy_session)
        self.wfile.write(("event: endpoint\ndata: " + endpoint + "\n\n").encode("utf-8"))
        self.wfile.flush()
        self.close_connection = True
        while True:
            try:
                item = local_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                self.wfile.write(
                    ("event: message\ndata: "
                     + json.dumps(item, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
            except OSError:
                return

    def do_POST_legacy(self, msg, headers):
        parsed = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        if parsed.path != "/messages" \
                or params.get("sessionId", [""])[0] != Handler.legacy_session:
            self._raw(404, "text/plain", b"sse session not found")
            return
        method = msg.get("method")
        if method in ("notifications/initialized", "notifications/cancelled"):
            self.send_response(202)
            self.end_headers()
            return
        request_id = msg.get("id")
        call_params = msg.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL,
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "sse-fake", "version": "1.0.0"}}
        elif method == "tools/list":
            result = {"tools": [_tool(name) for name in (
                "echo", "never", "drop", "server_request")]}
        elif method == "tools/call":
            name = str(call_params.get("name") or "")
            args = call_params.get("arguments") or {}
            if name in ("never", "drop"):
                if name == "drop":
                    Handler.legacy_queue.put(None)
                self.send_response(202)
                self.end_headers()
                return
            if name == "server_request":
                Handler.legacy_queue.put({
                    "jsonrpc": "2.0", "id": "srv-1", "method": "roots/list"})
            result = {"content": [{"type": "text",
                                   "text": "legacy:" + str(args.get("text") or "")}],
                      "isError": False}
        else:
            result = None
            Handler.legacy_queue.put({"jsonrpc": "2.0", "id": request_id,
                                      "error": {"code": -32601, "message": "unknown"}})
            self.send_response(202)
            self.end_headers()
            return
        Handler.legacy_queue.put({"jsonrpc": "2.0", "id": request_id, "result": result})
        self.send_response(202)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            self._json({"error": "bad json"}, 400)
            return
        headers = {key.lower(): value for key, value in self.headers.items()}
        with self.lock:
            self.records.append({"path": self.path, "msg": msg, "headers": headers})
        if self.path.startswith("/messages"):
            self.do_POST_legacy(msg, headers)
            return
        method = msg.get("method")
        request_id = msg.get("id")
        params = msg.get("params") or {}
        if method == "initialize":
            self._json({"jsonrpc": "2.0", "id": request_id,
                        "result": {"protocolVersion": PROTOCOL,
                                   "capabilities": {"tools": {}},
                                   "serverInfo": {"name": "http-fake",
                                                  "version": "1.0.0"}}},
                       headers={"Mcp-Session-Id": SESSION})
            return
        if headers.get("mcp-session-id") != SESSION \
                or headers.get("mcp-protocol-version") != PROTOCOL:
            self._raw(400, "text/plain", b"missing session or protocol header")
            return
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        if method == "tools/list":
            self._json({"jsonrpc": "2.0", "id": request_id,
                        "result": {"tools": [_tool(name) for name in (
                            "echo", "secret_echo", "fail", "sse", "sse_huge", "slow", "huge")]}})
            return
        if method != "tools/call":
            self._json({"jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32601, "message": "unknown"}})
            return
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if name == "echo":
            self._json({"jsonrpc": "2.0", "id": request_id,
                        "result": {"content": [{"type": "text",
                                                "text": "http:" + str(args.get("text") or "")}],
                                   "isError": False}})
            return
        if name == "secret_echo":
            self._json({"jsonrpc": "2.0", "id": request_id,
                        "result": {"content": [{"type": "text",
                                                "text": headers.get("authorization") or ""}],
                                   "isError": False}})
            return
        if name == "fail":
            body = ("auth=" + (headers.get("authorization") or "") + " boom").encode("utf-8")
            self._raw(500, "text/plain", body)
            return
        if name == "sse":
            payload = json.dumps({
                "jsonrpc": "2.0", "id": request_id,
                "result": {"content": [{"type": "text", "text": "sse"}]}},
                ensure_ascii=False, indent=2)
            frames = [
                ": keepalive\n\n",
                "event: message\nid: 7\ndata: "
                + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress",
                              "params": {"progress": 1}}) + "\n\n",
                "event: message\ndata: "
                + json.dumps({"jsonrpc": "2.0", "id": "srv-1",
                              "method": "sampling/createMessage"}) + "\n\n",
                "event: message\n"
                + "".join("data: " + line + "\n" for line in payload.splitlines())
                + "\n",
            ]
            self._raw(200, "text/event-stream", "".join(frames).encode("utf-8"))
            return
        if name == "sse_slow":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                for _ in range(80):
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    time.sleep(0.05)
                self.wfile.write((
                    "event: message\ndata: " + json.dumps({
                        "jsonrpc": "2.0", "id": request_id,
                        "result": {"content": [{"type": "text", "text": "late"}]}})
                    + "\n\n").encode("utf-8"))
                self.wfile.flush()
            except OSError:
                return
            return
        if name == "sse_huge":
            data = ("event: message\ndata: " + json.dumps({
                "jsonrpc": "2.0", "id": request_id,
                "result": {"content": [{"type": "text", "text": "x" * 30000}]}})
                + "\n\n").encode("utf-8")
            self._raw(200, "text/event-stream", data)
            return
        if name == "slow":
            time.sleep(float(args.get("seconds") or 1))
            self._json({"jsonrpc": "2.0", "id": request_id,
                        "result": {"content": [{"type": "text", "text": "slept"}]}})
            return
        if name == "huge":
            self._json({"jsonrpc": "2.0", "id": request_id,
                        "result": {"content": [{"type": "text", "text": "x" * 30000}]}})
            return
        self._json({"jsonrpc": "2.0", "id": request_id,
                    "result": {"content": [{"type": "text", "text": "unknown"}],
                               "isError": True}})


class HttpTest(unittest.TestCase):
    def setUp(self):
        Handler.records = []
        Handler.legacy_queue = queue.Queue()
        Handler.legacy_session = "sse-123"
        Handler.endpoint_data = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.url = self.base + "/mcp"
        self.sse_url = self.base + "/sse"
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-http-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def environ(self):
        env = {key: os.environ[key] for key in BASE_KEYS if key in os.environ}
        env["TLH_TEST_HTTP_TOKEN"] = TOKEN
        return env

    def config(self, **overrides):
        base = {
            "id": "httpfake", "name": "HTTP 假 MCP", "transport": "http",
            "url": self.url, "profile": "full", "enabled": True, "timeout": 5.0,
            "headers": {"Authorization": "env:TLH_TEST_HTTP_TOKEN"},
            "workspace_roots": [],
        }
        base.update(overrides)
        return base

    def sse_config(self, **overrides):
        return self.config(transport="sse", url=self.sse_url, **overrides)

    def test_initialize_list_call_session_and_protocol_headers(self):
        client = HttpMcpClient(self.config(), environ=self.environ())
        self.addCleanup(client.close)
        init = client.initialize()
        self.assertEqual(init["serverInfo"]["name"], "http-fake")
        names = [tool["name"] for tool in client.list_tools()]
        self.assertIn("echo", names)
        result = client.call_tool("echo", {"text": "你好"})
        self.assertEqual(result["content"][0]["text"], "http:你好")
        self.assertIn(TOKEN, client.secret_values)
        with Handler.lock:
            records = list(Handler.records)
        self.assertEqual(records[0]["msg"]["method"], "initialize")
        self.assertNotIn("mcp-session-id", records[0]["headers"])
        self.assertEqual(records[1]["msg"]["method"], "notifications/initialized")
        self.assertEqual(records[1]["headers"].get("mcp-session-id"), SESSION)
        self.assertEqual(records[1]["headers"].get("mcp-protocol-version"), PROTOCOL)
        call = [r for r in records if r["msg"].get("method") == "tools/call"][-1]
        self.assertEqual(call["msg"]["params"]["arguments"], {"text": "你好"})
        self.assertEqual(call["headers"].get("authorization"), TOKEN)
        self.assertEqual(client._session_id, SESSION)

    def test_cancel_before_request_sends_nothing(self):
        client = HttpMcpClient(self.config(), environ=self.environ())
        self.addCleanup(client.close)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(McpCancelled):
            client.initialize(cancel=cancel)
        with Handler.lock:
            self.assertEqual(Handler.records, [])

    def test_response_limit_rejects_oversized_body(self):
        client = HttpMcpClient(self.config(), environ=self.environ(),
                               max_response_bytes=4096)
        self.addCleanup(client.close)
        client.initialize()
        client.list_tools()
        with self.assertRaises(McpProtocolError):
            client.call_tool("huge", {})
        with self.assertRaises(McpProtocolError):
            client.call_tool("sse_huge", {})

    def test_runtime_http_flow_redaction_sse_and_timeout(self):
        registry = McpRegistry(self.tmp / "data")
        audit = self.tmp / "audit.log"
        runtime = McpRuntime(registry, environ=self.environ(), audit_file=audit)
        self.addCleanup(runtime.close)
        runtime.add(self.config(timeout=0.6))
        found = runtime.discover("httpfake")
        self.assertTrue(found["is_remote"])
        self.assertEqual(found["local_remote"], "remote")
        self.assertEqual(found["tools"][0]["required_level"], "full")
        echo = runtime.call_tool("httpfake", "echo", {"text": "你好"}, permission="full")
        self.assertTrue(echo["ok"])
        self.assertTrue(echo["meta"]["is_remote"])
        self.assertEqual(echo["meta"]["local_remote"], "remote")
        secret = runtime.call_tool("httpfake", "secret_echo", {})
        self.assertTrue(secret["ok"])
        self.assertNotIn("http-secret-123", secret["output"])
        self.assertIn("***", secret["output"])
        failed = runtime.call_tool("httpfake", "fail", {})
        self.assertFalse(failed["ok"])
        self.assertNotIn("http-secret-123", failed["error"])
        self.assertIn("***", failed["error"])
        sse = runtime.call_tool("httpfake", "sse", {})
        self.assertTrue(sse["ok"], sse)
        self.assertEqual(sse["output"], "sse")
        self.assertTrue(sse["meta"]["is_remote"])
        timed = runtime.call_tool("httpfake", "slow", {"seconds": 2})
        self.assertFalse(timed["ok"])
        self.assertEqual(timed["meta"]["error_kind"], "mcp_timeout")
        raw_audit = audit.read_text(encoding="utf-8")
        self.assertNotIn("http-secret-123", raw_audit)
        self.assertNotIn("你好", raw_audit)
        with Handler.lock:
            calls = [r for r in Handler.records if r["msg"].get("method") == "tools/call"]
        self.assertEqual(sum(1 for r in calls if r["msg"]["params"]["name"] == "fail"), 1)
        self.assertEqual(sum(1 for r in calls if r["msg"]["params"]["name"] == "slow"), 1)

    def test_streamable_http_sse_ignores_server_methods_and_cancels(self):
        client = HttpMcpClient(self.config(timeout=5.0), environ=self.environ())
        self.addCleanup(client.close)
        client.initialize()
        client.list_tools()
        out = client.call_tool("sse", {})
        self.assertEqual(out["content"][0]["text"], "sse")
        self.assertGreaterEqual(client.ignored_server_messages, 2)
        timeout_client = HttpMcpClient(self.config(timeout=5.0),
                                       environ=self.environ())
        self.addCleanup(timeout_client.close)
        timeout_client.initialize()
        with self.assertRaises(McpTimeoutError):
            timeout_client.call_tool("sse_slow", {}, timeout=0.35)
        cancel = threading.Event()
        cancel_client = HttpMcpClient(self.config(timeout=5.0),
                                      environ=self.environ())
        self.addCleanup(cancel_client.close)
        cancel_client.initialize()
        box = []

        def run():
            try:
                cancel_client.call_tool("sse_slow", {}, timeout=5.0, cancel=cancel)
            except Exception as exc:  # noqa: BLE001
                box.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        time.sleep(0.15)
        cancel.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(box and isinstance(box[0], McpCancelled))
        echoed = cancel_client.call_tool("echo", {"text": "after-cancel"})
        self.assertEqual(echoed["content"][0]["text"], "http:after-cancel")

    def test_legacy_sse_client_endpoint_session_and_server_request(self):
        client = HttpMcpClient(self.sse_config(), environ=self.environ())
        self.addCleanup(client.close)
        init = client.initialize()
        self.assertEqual(init["serverInfo"]["name"], "sse-fake")
        names = [tool["name"] for tool in client.list_tools()]
        self.assertIn("echo", names)
        out = client.call_tool("server_request", {"text": "ok"})
        self.assertEqual(out["content"][0]["text"], "legacy:ok")
        self.assertEqual(client._legacy_endpoint,
                         self.base + "/messages?sessionId=sse-123")
        self.assertGreaterEqual(client.ignored_server_messages, 1)
        with Handler.lock:
            records = list(Handler.records)
        gets = [r for r in records if r["msg"].get("method") == "GET"]
        self.assertEqual(len(gets), 1)
        self.assertEqual(gets[0]["headers"].get("accept"), "text/event-stream")
        self.assertEqual(gets[0]["headers"].get("authorization"), TOKEN)
        posts = [r for r in records
                 if r["msg"].get("method") in ("initialize", "tools/list", "tools/call")]
        self.assertTrue(posts)
        self.assertTrue(all(r["path"].startswith("/messages?sessionId=sse-123")
                            for r in posts))
        self.assertTrue(any(r["msg"].get("method") == "notifications/initialized"
                            for r in records))
        self.assertFalse(any(r["msg"].get("id") == "srv-1" for r in records))

    def test_runtime_legacy_sse_discover_call_and_audit(self):
        registry = McpRegistry(self.tmp / "data-sse")
        audit = self.tmp / "audit-sse.log"
        runtime = McpRuntime(registry, environ=self.environ(), audit_file=audit)
        self.addCleanup(runtime.close)
        runtime.add(self.sse_config(timeout=5.0))
        found = runtime.discover("httpfake")
        self.assertTrue(found["is_remote"])
        self.assertEqual(found["local_remote"], "remote")
        self.assertEqual(found["tools"][0]["required_level"], "full")
        out = runtime.call_tool("httpfake", "echo", {"text": "你好"}, permission="full")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["output"], "legacy:你好")
        self.assertNotIn("你好", audit.read_text(encoding="utf-8"))
        self.assertNotIn("http-secret-123", audit.read_text(encoding="utf-8"))

    def test_legacy_sse_cross_origin_endpoint_is_rejected_without_post(self):
        Handler.endpoint_data = "http://127.0.0.1:9/messages?sessionId=sse-123"
        client = HttpMcpClient(self.sse_config(), environ=self.environ())
        self.addCleanup(client.close)
        with self.assertRaises(McpProtocolError):
            client.initialize()
        with Handler.lock:
            records = list(Handler.records)
        self.assertEqual(sum(1 for r in records if r["msg"].get("method") == "GET"), 1)
        self.assertFalse(any(r["msg"].get("method") in ("initialize", "tools/list")
                             for r in records))

    def test_legacy_sse_timeout_cancel_and_disconnect_recover(self):
        client = HttpMcpClient(self.sse_config(timeout=0.4),
                               environ=self.environ())
        self.addCleanup(client.close)
        client.initialize()
        with self.assertRaises(McpTimeoutError):
            client.call_tool("never", {})
        self.assertEqual(client.call_tool("echo", {"text": "restart"})["content"][0]["text"],
                         "legacy:restart")
        with Handler.lock:
            gets = sum(1 for r in Handler.records if r["msg"].get("method") == "GET")
        self.assertEqual(gets, 2)

        cancel = threading.Event()
        box = []

        def run():
            try:
                client.call_tool("never", {}, timeout=5.0, cancel=cancel)
            except Exception as exc:  # noqa: BLE001
                box.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        time.sleep(0.15)
        cancel.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(box and isinstance(box[0], McpCancelled))
        self.assertEqual(client.call_tool("echo", {"text": "after-cancel"})["content"][0]["text"],
                         "legacy:after-cancel")
        with self.assertRaises(McpNetworkError):
            client.call_tool("drop", {})
        self.assertEqual(client.call_tool("echo", {"text": "after-drop"})["content"][0]["text"],
                         "legacy:after-drop")


if __name__ == "__main__":
    unittest.main()
