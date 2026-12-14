# -*- coding: utf-8 -*-
"""SSRF 钉 IP 回归（2026-12-14 审计收口）。

旧实现：safe_url 解析一次 → urllib 连接时再解析一次（DNS 重绑定窗口），请求发出后才
核对对端 IP。新实现：直连路径把连接钉在**已校验的 IP** 上（Host / SNI 仍用原主机名），
不再二次解析；重定向逐跳重新校验并钉 IP。系统代理模式由代理解析，只做前置校验（已知残余）。
"""
import sys
import threading
import unittest
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import net  # noqa: E402
from core.webconf import WEB  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):  # noqa: N802
        self.__class__.seen.append((self.path, self.headers.get("Host")))
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/hello")
            self.end_headers()
            return
        if self.path == "/redirect-away":
            self.send_response(302)
            self.send_header("Location", "http://other.example/next")
            self.end_headers()
            return
        body = ("hello " + (self.headers.get("Host") or "")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class PinnedHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._web = dict(WEB)
        self.addCleanup(self._restore_web)
        WEB.update({"block_private": True, "use_system_proxy": False,
                    "timeout": 5, "render": "off"})
        _Handler.seen.clear()

    def _restore_web(self):
        WEB.clear()
        WEB.update(self._web)

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def test_pinned_connect_uses_validated_ip_and_never_resolves_again(self):
        """连接阶段不能再做 DNS：即使 getaddrinfo 在解析后被换成内网也拿不到机会。"""
        with mock.patch.object(net, "_resolve_checked", return_value=["127.0.0.1"]), \
             mock.patch.object(net, "_ip_blocked", lambda ip: False), \
             mock.patch.object(net.socket, "getaddrinfo",
                               side_effect=AssertionError("连接阶段不应再做 DNS 解析")):
            final, ctype, text = net._http_get(self._url("/hello"))
        self.assertEqual(final, self._url("/hello"))
        self.assertEqual(ctype, "text/plain; charset=utf-8")
        self.assertEqual(text, f"hello 127.0.0.1:{self.port}")
        self.assertEqual(_Handler.seen, [("/hello", f"127.0.0.1:{self.port}")],
                         "Host 头必须还是原主机名+端口")

    def test_resolution_happens_only_once(self):
        """解析只发生一次（连接钉在第一次校验通过的 IP 上）——重绑定没有第二次解析机会。"""
        real_getaddrinfo = net.socket.getaddrinfo
        calls = []

        def fake_getaddrinfo(host, port, *args, **kwargs):
            calls.append((host, port))
            if len(calls) > 1:
                raise AssertionError(f"发生了第二次 DNS 解析（重绑定窗口）：{calls}")
            return real_getaddrinfo(host, port, *args, **kwargs)

        with mock.patch.object(net, "_ip_blocked", lambda ip: False), \
             mock.patch.object(net.socket, "getaddrinfo", side_effect=fake_getaddrinfo):
            _final, _ctype, text = net._http_get(self._url("/hello"))
        self.assertEqual(len(calls), 1)
        self.assertIn("hello", text)

    def test_redirect_revalidates_and_pins_every_hop(self):
        seen = []

        def fake_resolve(host, port):
            seen.append((host, port))
            return ["127.0.0.1"]

        with mock.patch.object(net, "_resolve_checked", side_effect=fake_resolve), \
             mock.patch.object(net, "_ip_blocked", lambda ip: False):
            final, _ctype, text = net._http_get(self._url("/redirect"))
        self.assertEqual(final, self._url("/hello"))
        self.assertEqual(text, f"hello 127.0.0.1:{self.port}")
        self.assertEqual([p for p, _ in _Handler.seen], ["/redirect", "/hello"])
        self.assertEqual(len(seen), 2, "初始 URL 与重定向目标各校验/解析一次")

    def test_redirect_to_blocked_host_is_refused(self):
        calls = []

        def fake_resolve(host, port):
            calls.append(host)
            if len(calls) == 1:
                return ["127.0.0.1"]
            raise net.SSRFBlocked(f"禁止访问内网地址：{host} -> 10.0.0.5")

        with mock.patch.object(net, "_resolve_checked", side_effect=fake_resolve), \
             mock.patch.object(net, "_ip_blocked", lambda ip: False):
            with self.assertRaises(net.SSRFBlocked):
                net._http_get(self._url("/redirect-away"))
        self.assertEqual([p for p, _ in _Handler.seen], ["/redirect-away"],
                         "被拦下的重定向目标不能再发请求")

    def test_private_target_is_blocked_before_any_connection(self):
        with mock.patch.object(net.socket, "getaddrinfo",
                               return_value=[(2, 1, 6, "", ("10.1.2.3", 80))]), \
             mock.patch.object(net, "_pinned_get",
                               side_effect=AssertionError("命中内网时不应进入连接")):
            with self.assertRaises(net.SSRFBlocked):
                net._http_get("http://evil.example/")


class ProxyModeTest(unittest.TestCase):
    """系统代理模式：地址由代理解析，只做前置校验（已知残余，文档写明）。"""

    def setUp(self):
        self._web = dict(WEB)
        self.addCleanup(self._restore_web)
        WEB.update({"block_private": True, "use_system_proxy": True, "timeout": 5})

    def _restore_web(self):
        WEB.clear()
        WEB.update(self._web)

    def test_proxy_mode_uses_urllib_and_only_prechecks(self):
        headers = Message()
        headers["Content-Type"] = "text/plain"
        headers["Content-Length"] = "2"
        with mock.patch.object(net, "_resolve_checked", return_value=["93.184.216.34"]) as resolve, \
             mock.patch.object(net, "_pinned_get",
                               side_effect=AssertionError("代理模式不应走钉 IP 直连")), \
             mock.patch.object(net, "_urllib_get",
                               return_value=(200, headers, b"ok", "http://example.test/")) as urllib_get:
            final, ctype, text = net._http_get("http://example.test/")
        self.assertEqual((final, ctype, text), ("http://example.test/", "text/plain", "ok"))
        self.assertEqual(resolve.call_count, 1, "代理模式仍做解析前置校验")
        self.assertEqual(urllib_get.call_count, 1)


class PinnedConnectionUnitTest(unittest.TestCase):
    """连接类的 Host/SNI 行为：连 IP，但 Host 头与 TLS 主机名仍是原域名。"""

    def test_http_connection_connects_to_pinned_ip(self):
        fake_sock = mock.Mock()
        with mock.patch.object(net, "_connect_ip", return_value=fake_sock) as connect:
            conn = net._PinnedHTTPConnection("example.com", 80, "93.184.216.34", timeout=7)
            conn.connect()
        connect.assert_called_once_with("93.184.216.34", 80, 7)
        self.assertIs(conn.sock, fake_sock)

    def test_https_connection_uses_hostname_for_sni_and_cert(self):
        raw = mock.Mock()
        tls = mock.Mock()
        context = mock.Mock()
        context.wrap_socket.return_value = tls
        with mock.patch.object(net, "_connect_ip", return_value=raw) as connect:
            conn = net._PinnedHTTPSConnection("example.com", 443, "93.184.216.34",
                                              timeout=7, context=context)
            conn.connect()
        connect.assert_called_once_with("93.184.216.34", 443, 7)
        context.wrap_socket.assert_called_once_with(raw, server_hostname="example.com")
        self.assertIs(conn.sock, tls)

    def test_connect_failure_closes_raw_socket(self):
        raw = mock.Mock()
        context = mock.Mock()
        context.wrap_socket.side_effect = OSError("tls boom")
        with mock.patch.object(net, "_connect_ip", return_value=raw):
            conn = net._PinnedHTTPSConnection("example.com", 443, "93.184.216.34",
                                              timeout=7, context=context)
            with self.assertRaises(OSError):
                conn.connect()
        raw.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
