# -*- coding: utf-8 -*-
"""Streamable HTTP MCP：关闭时用 DELETE 显式终止会话，失败不阻断本地清理。"""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.mcp_http import HttpMcpClient  # noqa: E402
from core.mcp_registry import McpRegistry  # noqa: E402
from core.mcp_runtime import McpRuntime  # noqa: E402

BASE_KEYS = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
             "HOME", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL")
SESSION = "delete-sess-1"
PROTOCOL = "2024-11-05"
TOKEN = "Bearer delete-secret-123"


class DeleteHandler(BaseHTTPRequestHandler):
    records = []
    lock = threading.Lock()
    delete_status = 200

    def log_message(self, *_args):
        return

    def _reply(self, obj, headers=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _record(self, msg):
        headers = {key.lower(): value for key, value in self.headers.items()}
        with self.lock:
            DeleteHandler.records.append(
                {"path": self.path, "msg": msg, "headers": headers})
        return headers

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        msg = json.loads(self.rfile.read(length).decode("utf-8"))
        self._record(msg)
        method = msg.get("method")
        request_id = msg.get("id")
        if method == "initialize":
            self._reply({"jsonrpc": "2.0", "id": request_id,
                         "result": {"protocolVersion": PROTOCOL,
                                    "capabilities": {"tools": {}},
                                    "serverInfo": {"name": "delete-fake",
                                                   "version": "1.0.0"}}},
                        headers={"Mcp-Session-Id": SESSION})
        elif method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
        elif method == "tools/list":
            self._reply({"jsonrpc": "2.0", "id": request_id,
                         "result": {"tools": []}})
        else:
            self._reply({"jsonrpc": "2.0", "id": request_id,
                         "error": {"code": -32601, "message": "unknown"}})

    def do_DELETE(self):
        self._record({"method": "DELETE"})
        status = DeleteHandler.delete_status
        if status in (200, 204):
            self.send_response(status)
            self.end_headers()
            return
        data = b"session termination refused"
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class HttpDeleteTest(unittest.TestCase):
    def setUp(self):
        DeleteHandler.records = []
        DeleteHandler.delete_status = 200
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), DeleteHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.url = self.base + "/mcp"
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-delete-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def environ(self):
        env = {key: os.environ[key] for key in BASE_KEYS if key in os.environ}
        env["TLH_TEST_DELETE_TOKEN"] = TOKEN
        return env

    def config(self, **overrides):
        base = {
            "id": "deletefake", "name": "DELETE 假 MCP", "transport": "http",
            "url": self.url, "profile": "full", "enabled": True, "timeout": 5.0,
            "headers": {"Authorization": "env:TLH_TEST_DELETE_TOKEN"},
            "workspace_roots": [],
        }
        base.update(overrides)
        return base

    def deletes(self):
        with DeleteHandler.lock:
            return [r for r in DeleteHandler.records
                    if r["msg"].get("method") == "DELETE"]

    def test_close_sends_delete_with_session_headers_once(self):
        client = HttpMcpClient(self.config(), environ=self.environ())
        self.addCleanup(client.close)
        client.initialize()
        client.list_tools()
        self.assertEqual(self.deletes(), [])
        client.close()
        deletes = self.deletes()
        self.assertEqual(len(deletes), 1)
        record = deletes[0]
        self.assertEqual(record["path"], "/mcp")
        self.assertEqual(record["headers"].get("mcp-session-id"), SESSION)
        self.assertEqual(record["headers"].get("mcp-protocol-version"), PROTOCOL)
        self.assertEqual(record["headers"].get("authorization"), TOKEN)
        self.assertEqual(client._session_id, "")
        self.assertEqual(client._protocol_version, "")
        self.assertFalse(client._initialized)
        self.assertIsNone(client._init_result)
        client.close()
        self.assertEqual(len(self.deletes()), 1)

    def test_close_without_session_sends_nothing(self):
        client = HttpMcpClient(self.config(), environ=self.environ())
        client.close()
        self.assertEqual(self.deletes(), [])
        with DeleteHandler.lock:
            self.assertEqual(DeleteHandler.records, [])

    def test_refused_delete_status_is_ignored(self):
        for status in (405, 500):
            with self.subTest(status=status):
                DeleteHandler.delete_status = status
                with DeleteHandler.lock:
                    DeleteHandler.records = []
                client = HttpMcpClient(self.config(), environ=self.environ())
                self.addCleanup(client.close)
                client.initialize()
                client.close()
                self.assertEqual(len(self.deletes()), 1)
                self.assertEqual(client._session_id, "")
                self.assertFalse(client._initialized)

    def test_connect_failure_during_delete_does_not_block_close(self):
        client = HttpMcpClient(self.config(), environ=self.environ())
        self.addCleanup(client.close)
        client.initialize()
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
        probe.close()
        client._url = f"http://127.0.0.1:{closed_port}/mcp"
        client.close()
        self.assertEqual(client._session_id, "")
        self.assertEqual(client._protocol_version, "")
        self.assertFalse(client._initialized)

    def test_runtime_close_terminates_remote_http_session(self):
        registry = McpRegistry(self.tmp / "data")
        audit = self.tmp / "audit.log"
        runtime = McpRuntime(registry, environ=self.environ(), audit_file=audit)
        self.addCleanup(runtime.close)
        runtime.add(self.config())
        found = runtime.discover("deletefake")
        self.assertTrue(found["is_remote"])
        self.assertEqual(self.deletes(), [])
        runtime.close()
        deletes = self.deletes()
        self.assertEqual(len(deletes), 1)
        self.assertEqual(deletes[0]["headers"].get("mcp-session-id"), SESSION)
        self.assertEqual(deletes[0]["headers"].get("authorization"), TOKEN)


if __name__ == "__main__":
    unittest.main()
