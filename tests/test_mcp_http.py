# -*- coding: utf-8 -*-
"""本地 ThreadingHTTPServer 上的 HTTP JSON-RPC MCP：会话头、错误脱敏、SSE fail-closed。"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.mcp_errors import (McpCancelled, McpProtocolError, McpTransportUnavailable)  # noqa: E402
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
                            "echo", "secret_echo", "fail", "sse", "slow", "huge")]}})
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
            data = ("data: " + json.dumps({"jsonrpc": "2.0", "id": request_id,
                                           "result": {"content": [{"type": "text",
                                                                   "text": "sse"}]}}) + "\n\n")
            self._raw(200, "text/event-stream", data.encode("utf-8"))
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
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"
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
        self.assertFalse(sse["ok"])
        self.assertEqual(sse["meta"]["error_kind"], "mcp_transport_unavailable")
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

    def test_sse_transport_config_is_fail_closed(self):
        registry = McpRegistry(self.tmp / "data2")
        runtime = McpRuntime(registry, environ=self.environ(),
                             audit_file=self.tmp / "audit2.log")
        self.addCleanup(runtime.close)
        runtime.add(self.config(transport="sse"))
        with self.assertRaises(McpTransportUnavailable):
            runtime.discover("httpfake")
        out = runtime.call_tool("httpfake", "echo", {"text": "x"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["meta"]["error_kind"], "mcp_transport_unavailable")
        with Handler.lock:
            self.assertEqual(Handler.records, [])


if __name__ == "__main__":
    unittest.main()
