# -*- coding: utf-8 -*-
"""Streamable HTTP 独立 GET 事件流、Last-Event-ID 重连与服务端请求回调。"""
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.mcp_http import HttpMcpClient  # noqa: E402
from core.mcp_registry import McpRegistry  # noqa: E402
from core.mcp_runtime import McpRuntime  # noqa: E402

SESSION = "events-sess-1"
PROTOCOL = "2024-11-05"


class EventHandler(BaseHTTPRequestHandler):
    records = []
    lock = threading.Lock()
    get_scripts = []
    get_count = 0

    def log_message(self, *_args):
        return

    def _reply(self, obj, headers=None, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _record(self, msg):
        headers = {key.lower(): value for key, value in self.headers.items()}
        with self.lock:
            EventHandler.records.append(
                {"path": self.path, "msg": msg, "headers": headers})
        return headers

    def do_DELETE(self):
        self._record({"method": "DELETE"})
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        msg = json.loads(self.rfile.read(length).decode("utf-8"))
        self._record(msg)
        method = msg.get("method") if isinstance(msg, dict) else None
        if method == "initialize":
            self._reply({"jsonrpc": "2.0", "id": msg.get("id"),
                         "result": {"protocolVersion": PROTOCOL,
                                    "capabilities": {"tools": {}},
                                    "serverInfo": {"name": "events-fake",
                                                   "version": "1.0.0"}}},
                        headers={"Mcp-Session-Id": SESSION})
        elif method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
        elif method == "tools/list":
            self._reply({"jsonrpc": "2.0", "id": msg.get("id"),
                         "result": {"tools": []}})
        else:
            self.send_response(202)
            self.end_headers()

    def do_GET(self):
        headers = {key.lower(): value for key, value in self.headers.items()}
        with self.lock:
            index = EventHandler.get_count
            EventHandler.get_count += 1
            spec = (EventHandler.get_scripts[index]
                    if index < len(EventHandler.get_scripts) else {"status": 405})
            EventHandler.records.append(
                {"path": self.path, "msg": {"method": "GET"}, "headers": headers})
        status = int(spec.get("status", 200))
        if status != 200:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        for frame in spec.get("frames") or []:
            self.wfile.write(str(frame).encode("utf-8"))
        self.wfile.flush()
        self.close_connection = True


class EventStreamTest(unittest.TestCase):
    def setUp(self):
        EventHandler.records = []
        EventHandler.get_scripts = []
        EventHandler.get_count = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), EventHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def config(self, **overrides):
        base = {
            "id": "eventsfake", "name": "Events 假 MCP", "transport": "http",
            "url": self.url, "profile": "full", "enabled": True, "timeout": 5.0,
            "headers": {}, "workspace_roots": [],
        }
        base.update(overrides)
        return base

    def wait_for(self, predicate, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def get_requests(self):
        with EventHandler.lock:
            return [r for r in EventHandler.records
                    if r["msg"].get("method") == "GET"]

    def post_responses(self, request_id):
        with EventHandler.lock:
            return [r["msg"] for r in EventHandler.records
                    if isinstance(r["msg"], dict)
                    and "method" not in r["msg"] and r["msg"].get("id") == request_id]

    def test_get_stream_receives_notification_and_tracks_event_id(self):
        EventHandler.get_scripts = [{
            "frames": [
                "id: 1\nevent: message\ndata: "
                + json.dumps({"jsonrpc": "2.0",
                              "method": "notifications/tools/list_changed"})
                + "\n\n",
            ],
        }]
        client = HttpMcpClient(self.config())
        self.addCleanup(client.close)
        client.initialize()
        self.assertTrue(self.wait_for(
            lambda: client._event_stream is not None
            and client._event_stream.events_received >= 1
            and client.tools_list_changed))
        self.assertEqual(client.last_event_id, "1")
        self.assertGreaterEqual(client.server_notifications, 1)
        self.assertTrue(client._event_stream.supported)

    def test_reconnect_sends_last_event_id(self):
        EventHandler.get_scripts = [
            {"frames": ["id: 1\ndata: "
                        + json.dumps({"jsonrpc": "2.0",
                                      "method": "notifications/message"})
                        + "\n\n"]},
            {"frames": ["id: 2\ndata: "
                        + json.dumps({"jsonrpc": "2.0",
                                      "method": "notifications/progress"})
                        + "\n\n"]},
        ]
        client = HttpMcpClient(self.config())
        self.addCleanup(client.close)
        client.initialize()
        self.assertTrue(self.wait_for(
            lambda: client.last_event_id == "2"
            and client._event_stream is not None
            and client._event_stream.connections >= 2))
        gets = self.get_requests()
        self.assertGreaterEqual(len(gets), 2)
        self.assertIsNone(gets[0]["headers"].get("last-event-id"))
        self.assertEqual(gets[1]["headers"].get("last-event-id"), "1")
        self.assertGreaterEqual(client._event_stream.reconnects, 1)
        self.assertEqual(client._event_stream.supported, True)

    def test_server_request_disabled_returns_method_not_found(self):
        EventHandler.get_scripts = [{
            "frames": ["id: 3\ndata: "
                       + json.dumps({"jsonrpc": "2.0", "id": "srv-1",
                                     "method": "sampling/createMessage",
                                     "params": {}})
                       + "\n\n"],
        }]
        client = HttpMcpClient(self.config())
        self.addCleanup(client.close)
        client.initialize()
        self.assertTrue(self.wait_for(lambda: client.server_responses_sent >= 1))
        responses = self.post_responses("srv-1")
        self.assertTrue(responses)
        self.assertEqual(responses[0].get("error", {}).get("code"), -32601)
        self.assertGreaterEqual(client.ignored_server_messages, 1)

    def test_server_request_handler_opt_in_and_capabilities(self):
        seen = []

        def handler(method, params):
            seen.append((method, params))
            return {"roots": [{"uri": "file:///workspace"}]}

        EventHandler.get_scripts = [{
            "frames": ["id: 4\ndata: "
                       + json.dumps({"jsonrpc": "2.0", "id": "srv-2",
                                     "method": "roots/list", "params": {}})
                       + "\n\n"],
        }]
        client = HttpMcpClient(
            self.config(), server_request_handler=handler,
            client_capabilities={"roots": {}})
        self.addCleanup(client.close)
        client.initialize()
        self.assertTrue(self.wait_for(lambda: client.server_responses_sent >= 1))
        self.assertEqual(seen, [("roots/list", {})])
        responses = self.post_responses("srv-2")
        self.assertTrue(responses)
        self.assertEqual(
            responses[0].get("result"),
            {"roots": [{"uri": "file:///workspace"}]})
        with EventHandler.lock:
            init = [r["msg"] for r in EventHandler.records
                    if r["msg"].get("method") == "initialize"][0]
        self.assertEqual(init["params"]["capabilities"], {"roots": {}})

    def test_get_405_stops_without_reconnect(self):
        EventHandler.get_scripts = [{"status": 405}]
        client = HttpMcpClient(self.config())
        self.addCleanup(client.close)
        client.initialize()
        self.assertTrue(self.wait_for(
            lambda: client._event_stream is not None
            and client._event_stream.supported is False
            and not client._event_stream.alive))
        self.assertEqual(len(self.get_requests()), 1)
        self.assertEqual(client._event_stream.reconnects, 0)
        self.assertEqual(client.list_tools(), [])

    def test_runtime_passes_callback_handler_and_capabilities(self):
        seen = []

        def handler(method, params):
            seen.append(method)
            return {"roots": []}

        EventHandler.get_scripts = [{
            "frames": ["id: 5\ndata: "
                       + json.dumps({"jsonrpc": "2.0", "id": "srv-3",
                                     "method": "roots/list", "params": {}})
                       + "\n\n"],
        }]
        tmp = tempfile.TemporaryDirectory(prefix="tlh-mcp-events-")
        self.addCleanup(tmp.cleanup)
        registry = McpRegistry(Path(tmp.name) / "data")
        runtime = McpRuntime(
            registry, server_request_handler=handler,
            client_capabilities={"roots": {}})
        self.addCleanup(runtime.close)
        runtime.add(self.config())
        runtime.discover("eventsfake")
        deadline = time.monotonic() + 4.0
        responses = []
        while time.monotonic() < deadline:
            responses = self.post_responses("srv-3")
            if responses:
                break
            time.sleep(0.02)
        self.assertEqual(seen, ["roots/list"])
        self.assertTrue(responses)
        self.assertEqual(responses[0].get("result"), {"roots": []})


if __name__ == "__main__":
    unittest.main()
