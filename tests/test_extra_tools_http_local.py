# -*- coding: utf-8 -*-
"""tools_extra2 http_local 后端单元测试。

只连接测试内启动的 127.0.0.1 临时 HTTP 服务，不访问外部网络。
"""
import http.server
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

import tools_extra2  # noqa: E402
import tools_extra2_net as net_mod  # noqa: E402

PANEL_DEFAULT_PORT = 8090


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def _record(self):
        try:
            self.server.paths.append(self.path)
        except AttributeError:
            pass

    def do_GET(self):  # noqa: N802
        self._record()
        path = self.path.split("?")[0]
        if path == "/text":
            body = b"hello local"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/text")
            self.end_headers()
        elif path == "/big":
            body = b"x" * 5000
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/slow":
            time.sleep(1.0)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"late")
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):  # noqa: N802
        self._record()
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace")
        ctype = self.headers.get("Content-Type") or ""
        payload = f"POST {self.path} ctype={ctype} body={body}".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class HttpLocalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        net_mod.set_allowed_ports(None)
        self.addCleanup(net_mod.set_allowed_ports, None)
        patcher = mock.patch.object(net_mod, "_config_ports", return_value=())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.paths = []
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _call(self, args, *, allowed=None, level="full", **kwargs):
        if allowed is None:
            allowed = [self.port]
        return tools_extra2._tool_http_local(args, str(self.ws), level, allowed_ports=allowed,
                                             **kwargs)

    def test_default_off(self):
        out = self._call({"url": f"http://127.0.0.1:{self.port}/text"}, allowed=[])
        self.assertIsInstance(out, dict)
        self.assertFalse(out["ok"])
        self.assertIn("默认关闭", out["error"])

    def test_get_loopback_success_and_localhost(self):
        out = self._call({"url": f"http://127.0.0.1:{self.port}/text"})
        self.assertIsInstance(out, str)
        self.assertIn("HTTP 200", out)
        self.assertIn("hello local", out)
        out = self._call({"url": f"http://localhost:{self.port}/text"})
        self.assertIsInstance(out, str)
        self.assertIn("hello local", out)

    def test_port_not_whitelisted(self):
        other = self.port + 1 if self.port < 65000 else self.port - 1
        out = self._call({"url": f"http://127.0.0.1:{other}/text"}, allowed=[other + 1])
        self.assertIsInstance(out, dict)
        self.assertIn("不在 http_local 白名单", out["error"])

    def test_panel_port_blocked_even_if_whitelisted(self):
        out = self._call({"url": f"http://127.0.0.1:{PANEL_DEFAULT_PORT}/api/tools"},
                         allowed=[PANEL_DEFAULT_PORT])
        self.assertIsInstance(out, dict)
        self.assertIn("面板端口", out["error"])
        with mock.patch.dict(os.environ, {"LLAMA_PANEL_PORT": "9123"}):
            out = self._call({"url": "http://127.0.0.1:9123/x"}, allowed=[9123])
            self.assertIsInstance(out, dict)
            self.assertIn("面板端口", out["error"])

    def test_non_loopback_hosts_rejected(self):
        urls = [
            "http://192.168.1.10:8080/x",
            "http://10.0.0.1:8080/x",
            "http://0.0.0.0:8080/x",
            "http://example.com:8080/x",
            "http://[::ffff:127.0.0.1]:8080/x",
        ]
        for url in urls:
            with self.subTest(url=url):
                out = self._call({"url": url}, allowed=[8080])
                self.assertIsInstance(out, dict)
                self.assertFalse(out["ok"])
                self.assertTrue("loopback" in out["error"] or "IPv4 映射" in out["error"],
                                out["error"])

    def test_credentials_headers_rejected_without_leaking(self):
        for header in ("Authorization", "Cookie", "X-Api-Key", "X-Session-Token"):
            with self.subTest(header=header):
                out = self._call({"url": f"http://127.0.0.1:{self.port}/text",
                                  "headers": {header: "Bearer SUPERSECRET"}})
                self.assertIsInstance(out, dict)
                self.assertIn("凭据", out["error"])
                self.assertNotIn("SUPERSECRET", str(out))

    def test_url_userinfo_rejected_without_leaking(self):
        out = self._call({"url": f"http://user:TOPSECRET@127.0.0.1:{self.port}/text"})
        self.assertIsInstance(out, dict)
        self.assertIn("账号口令", out["error"])
        self.assertNotIn("TOPSECRET", str(out))

    def test_post_json_and_body(self):
        out = self._call({"url": f"http://127.0.0.1:{self.port}/echo", "method": "POST",
                          "json": {"a": 1}})
        self.assertIsInstance(out, str)
        self.assertIn("POST /echo", out)
        self.assertIn("application/json", out)
        self.assertIn('{"a":1}', out)
        out = self._call({"url": f"http://127.0.0.1:{self.port}/echo", "method": "POST",
                          "body": "plain"})
        self.assertIsInstance(out, str)
        self.assertIn("plain", out)

    def test_method_and_body_rules(self):
        out = self._call({"url": f"http://127.0.0.1:{self.port}/text", "method": "TRACE"})
        self.assertIsInstance(out, dict)
        self.assertIn("method", out["error"])
        out = self._call({"url": f"http://127.0.0.1:{self.port}/text", "method": "GET",
                          "body": "x"})
        self.assertIsInstance(out, dict)
        self.assertIn("不接受请求体", out["error"])
        with mock.patch.object(net_mod, "MAX_REQUEST_BYTES", 5):
            out = self._call({"url": f"http://127.0.0.1:{self.port}/echo",
                              "method": "POST", "body": "123456"})
            self.assertIsInstance(out, dict)
            self.assertIn("请求体太大", out["error"])

    def test_redirect_not_followed(self):
        self.server.paths.clear()
        out = self._call({"url": f"http://127.0.0.1:{self.port}/redirect"})
        self.assertIsInstance(out, str)
        self.assertIn("HTTP 302", out)
        self.assertIn("Location: /text", out)
        self.assertIn("未跟随重定向", out)
        self.assertEqual(self.server.paths, ["/redirect"])

    def test_response_truncated(self):
        with mock.patch.object(net_mod, "MAX_RESPONSE_BYTES", 100):
            out = self._call({"url": f"http://127.0.0.1:{self.port}/big"})
        self.assertIsInstance(out, str)
        self.assertIn("truncated: true", out)

    def test_timeout(self):
        started = time.monotonic()
        out = self._call({"url": f"http://127.0.0.1:{self.port}/slow", "timeout": 0.2})
        self.assertIsInstance(out, dict)
        self.assertIn("超时", out["error"])
        self.assertLess(time.monotonic() - started, 3.0)

    def test_requires_full_level(self):
        out = self._call({"url": f"http://127.0.0.1:{self.port}/text"}, level="write")
        self.assertIsInstance(out, dict)
        self.assertIn("权限不足", out["error"])

    def test_injected_ports_module_level(self):
        net_mod.set_allowed_ports([self.port])
        out = tools_extra2._tool_http_local(
            {"url": f"http://127.0.0.1:{self.port}/text"}, str(self.ws), "full")
        self.assertIsInstance(out, str)
        self.assertIn("hello local", out)

    def test_parse_ports(self):
        self.assertEqual(net_mod.parse_ports("8080, 11434; 8080"), (8080, 11434))
        self.assertEqual(net_mod.parse_ports([1, "2,3"]), (1, 2, 3))
        self.assertEqual(net_mod.parse_ports(None), ())
        for bad in ("abc", "0", "70000", [True], ["80x"]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    net_mod.parse_ports(bad)


if __name__ == "__main__":
    unittest.main()
