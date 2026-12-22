# -*- coding: utf-8 -*-
"""安全审计 2026-12-23 回归：SEC-02 浏览器渲染 SSRF（校验代理 + 渲染准入）。

覆盖：
* 校验代理：回环 / 私网 / 保留地址 / 非 http(s) 的绝对 URI 与 CONNECT 一律 403 且
  不发起连接；公网 mock 主机放行并经已校验 IP 转发（HTTP 与 CONNECT 隧道）。
* web_fetch 等价 PoC：攻击者站点对直连返回 403（或 200 短壳），对 Edge 返回
  meta refresh 指向 127.0.0.1：直连 403 不进入渲染；直连 200 短壳进入渲染时，
  Edge（模拟）经校验代理跟随 refresh 被拒，内网端点收不到任何请求、不泄露内容。
* `_render_fallback_allowed` 对空 body / 直连失败（错误 body）为 False。
"""
import http.client
import re
import socket
import sys
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import fetch as fetch_mod  # noqa: E402
from core import net as net_mod  # noqa: E402
from core import webproxy  # noqa: E402
from core.webconf import WEB  # noqa: E402

EDGE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 Edg/124.0")
PUBLIC_TEST_IP = "93.184.216.34"
SECRET_TEXT = "INTERNAL-PANEL-SECRET-42"


def _serve(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, int(srv.server_address[1])


def _make_internal(hits, secret=SECRET_TEXT):
    class Internal(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append(self.path)
            body = ('<html><body><h1>' + secret + '</h1>'
                    '<p>chat-sessions.json contents would appear here</p></body></html>').encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return Internal


def _make_attacker(internal_url, hits, *, direct_403):
    class Attacker(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            ua = self.headers.get("User-Agent", "")
            hits.append((self.path, ua))
            if "Edg/" in ua:
                body = ('<html><head><meta http-equiv="refresh" '
                        f'content="0;url={internal_url}"></head>'
                        '<body>loading shell</body></html>').encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif direct_403:
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                # 直连（非 Edge UA）拿到 200 短壳；正文 < 40 字 → 仍会尝试浏览器渲染。
                body = b"<html><body>loading shell</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
    return Attacker


def _make_public(hits):
    class Public(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append((self.path, self.headers.get("Host", "")))
            body = b"<html><body>PUBLIC-OK</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return Public


def _read_until_close(sock, timeout=15.0):
    sock.settimeout(timeout)
    chunks = []
    while True:
        try:
            data = sock.recv(65536)
        except socket.timeout:
            break
        if not data:
            break
        chunks.append(data)
    return b"".join(chunks)


def _proxy_get(proxy_port, url, *, ua=EDGE_UA, timeout=15.0):
    """通过本地校验代理发一个绝对 URI GET；返回 (status, headers, body)。"""
    parsed = urllib.parse.urlsplit(url)
    sock = socket.create_connection(("127.0.0.1", int(proxy_port)), timeout=timeout)
    try:
        request = (f"GET {url} HTTP/1.1\r\nHost: {parsed.netloc}\r\n"
                   f"User-Agent: {ua}\r\nAccept: */*\r\nConnection: close\r\n\r\n")
        sock.sendall(request.encode("utf-8"))
        raw = _read_until_close(sock, timeout)
    finally:
        sock.close()
    head, _sep, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", "replace").splitlines()
    try:
        status = int(lines[0].split()[1])
    except (IndexError, ValueError):
        status = 0
    return status, lines[1:], body


def _raw_request(proxy_port, raw, timeout=10.0):
    sock = socket.create_connection(("127.0.0.1", int(proxy_port)), timeout=timeout)
    try:
        sock.sendall(raw)
        return _read_until_close(sock, timeout)
    finally:
        sock.close()


def _status_of(raw: bytes) -> int:
    try:
        return int(raw.split(b"\r\n", 1)[0].split()[1])
    except (IndexError, ValueError):
        return 0


def _connect_tunnel(proxy_port, authority, payload=b"", timeout=10.0):
    """发 CONNECT；成功（200）后在同一条连接上发 payload 并读回。返回 (status, data)。"""
    sock = socket.create_connection(("127.0.0.1", int(proxy_port)), timeout=timeout)
    try:
        sock.sendall(
            f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode("utf-8"))
        header = b""
        sock.settimeout(timeout)
        while b"\r\n\r\n" not in header:
            chunk = sock.recv(4096)
            if not chunk:
                break
            header += chunk
        head, _sep, rest = header.partition(b"\r\n\r\n")
        status = _status_of(head + b"\r\n")
        if status != 200:
            return status, b""
        sock.sendall(payload)
        data = rest + _read_until_close(sock, timeout)
        return status, data
    finally:
        sock.close()


class _WebCase(unittest.TestCase):
    def setUp(self):
        self._web = dict(WEB)
        self.addCleanup(self._restore_web)
        WEB.update({"block_private": True, "render": "auto", "site_api": False,
                    "jina": False, "search_fallback": False, "timeout": 5,
                    "render_timeout": 20, "render_max_kb": 256, "enabled": False})

    def _restore_web(self):
        WEB.clear()
        WEB.update(self._web)


class ProxyTargetValidationTest(_WebCase):
    """校验代理：逐请求校验 + 只允许 http(s) + 连接已校验 IP。"""

    def setUp(self):
        super().setUp()
        self.internal_hits = []
        self.attacker_hits = []
        self.public_hits = []
        self.internal, self.internal_port = _serve(_make_internal(self.internal_hits))
        self.addCleanup(self.internal.server_close)
        self.addCleanup(self.internal.shutdown)
        self.attacker, attacker_port = _serve(
            _make_attacker(f"http://127.0.0.1:{self.internal_port}/secret",
                           self.attacker_hits, direct_403=True))
        self.attacker_port = attacker_port
        self.addCleanup(self.attacker.server_close)
        self.addCleanup(self.attacker.shutdown)
        self.public, self.public_port = _serve(_make_public(self.public_hits))
        self.addCleanup(self.public.server_close)
        self.addCleanup(self.public.shutdown)
        self.proxy = webproxy.start_proxy(timeout=6.0)
        self.addCleanup(self.proxy.stop)

    def _patch_dns_public(self):
        """把 public.test 解析到公网 IP，并把对该 IP 的连接重定向到本机测试服务器。"""
        real_gai = socket.getaddrinfo
        real_connect = net_mod._connect_ip
        connect_calls = []

        def fake_gai(host, port, *a, **kw):
            if str(host).lower() == "public.test":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                         (PUBLIC_TEST_IP, int(port)))]
            return real_gai(host, port, *a, **kw)

        def redirect_connect(ip, port, timeout):
            connect_calls.append((str(ip), int(port)))
            if str(ip) == PUBLIC_TEST_IP:
                ip = "127.0.0.1"
            return real_connect(ip, port, timeout)

        patches = [
            mock.patch.object(socket, "getaddrinfo", side_effect=fake_gai),
            mock.patch.object(net_mod, "_connect_ip", side_effect=redirect_connect),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return connect_calls

    def _connect_spy(self):
        calls = []
        real_connect = net_mod._connect_ip

        def spy(ip, port, timeout):
            calls.append((str(ip), int(port)))
            return real_connect(ip, port, timeout)

        p = mock.patch.object(net_mod, "_connect_ip", side_effect=spy)
        p.start()
        self.addCleanup(p.stop)
        return calls

    def test_loopback_private_metadata_http_targets_are_rejected(self):
        targets = [
            f"http://127.0.0.1:{self.internal_port}/secret",
            f"http://[::1]:{self.internal_port}/secret",
            f"http://localhost:{self.internal_port}/secret",
            "http://10.0.0.5/secret",
            "http://192.168.1.10/secret",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.100.100.200/latest/meta-data/",
            "http://[::ffff:127.0.0.1]/secret",
        ]
        for url in targets:
            status, _headers, _body = _proxy_get(self.proxy.port, url)
            self.assertEqual(status, 403, url)
        self.assertEqual(self.internal_hits, [], "被拒目标不能收到任何请求")
        self.assertEqual(self.public_hits, [])
        self.assertGreaterEqual(len(self.proxy.rejections), len(targets))
        self.assertEqual(self.proxy.requests, [])

    def test_connect_to_loopback_private_metadata_is_rejected(self):
        calls = self._connect_spy()
        targets = [
            f"127.0.0.1:{self.internal_port}",
            f"[::1]:{self.internal_port}",
            "localhost:8090",
            "10.0.0.5:443",
            "192.168.1.10:80",
            "169.254.169.254:80",
        ]
        for authority in targets:
            status, _data = _connect_tunnel(self.proxy.port, authority)
            self.assertEqual(status, 403, authority)
        self.assertEqual(calls, [], "被拒的 CONNECT 不得建立任何上游连接")
        self.assertEqual(self.internal_hits, [])

    def test_non_http_schemes_are_rejected(self):
        for url in ("ftp://example.com/file", "file:///C:/Windows/win.ini",
                    "gopher://example.com/x", "ws://example.com/socket"):
            status, _headers, _body = _proxy_get(self.proxy.port, url)
            self.assertEqual(status, 403, url)
        raw = _raw_request(
            self.proxy.port,
            b"GET ftp://example.com/file HTTP/1.1\r\nHost: example.com\r\n\r\n")
        self.assertEqual(_status_of(raw), 403)

    def test_dns_answer_to_private_ip_is_rejected(self):
        real_gai = socket.getaddrinfo

        def fake_gai(host, port, *a, **kw):
            if str(host).lower() == "evil.test":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", int(port)))]
            return real_gai(host, port, *a, **kw)

        calls = self._connect_spy()
        with mock.patch.object(socket, "getaddrinfo", side_effect=fake_gai):
            status, _headers, _body = _proxy_get(self.proxy.port, "http://evil.test/x")
        self.assertEqual(status, 403)
        self.assertEqual(calls, [])

    def test_public_http_forward_is_pinned_to_validated_ip(self):
        calls = self._patch_dns_public()
        url = f"http://public.test:{self.public_port}/ok"
        status, _headers, body = _proxy_get(self.proxy.port, url)
        self.assertEqual(status, 200, body[:200])
        self.assertIn(b"PUBLIC-OK", body)
        self.assertIn((PUBLIC_TEST_IP, self.public_port), calls,
                      "代理必须连到已校验的 IP（不是再次解析后的其它地址）")
        self.assertEqual(self.public_hits, [("/ok", f"public.test:{self.public_port}")])
        self.assertIn("public.test", [r["host"] for r in self.proxy.requests])

    def test_public_connect_tunnel_is_pinned_to_validated_ip(self):
        calls = self._patch_dns_public()
        payload = (f"GET /tunnel HTTP/1.1\r\nHost: public.test:{self.public_port}\r\n"
                   "User-Agent: test\r\nConnection: close\r\n\r\n").encode()
        status, data = _connect_tunnel(
            self.proxy.port, f"public.test:{self.public_port}", payload)
        self.assertEqual(status, 200, data[:200])
        self.assertIn(b"PUBLIC-OK", data)
        self.assertIn((PUBLIC_TEST_IP, self.public_port), calls,
                      "CONNECT 隧道也必须先连到已校验 IP")
        self.assertEqual(self.public_hits[0][0], "/tunnel")


class _FakeEdge:
    """模拟无头 Edge：只通过 --proxy-server 指来的校验代理发请求，并跟随 meta refresh。"""

    def __init__(self):
        self.calls = []
        self.argv = None
        self.proxy_urls = []
        self.seen_urls = []

    def __call__(self, argv, capture_output=False, timeout=None):
        self.argv = list(argv)
        proxy_url = next((a.split("=", 1)[1] for a in argv
                          if a.startswith("--proxy-server=")), "")
        self.proxy_urls.append(proxy_url)
        port = int(proxy_url.rstrip("/").rsplit(":", 1)[1])
        target = argv[-1]
        self.seen_urls.append(target)
        status, _headers, body = _proxy_get(port, target, ua=EDGE_UA)
        self.calls.append((target, status))
        match = re.search(rb'url=([^"\'>\s]+)', body)
        if match:
            nxt = match.group(1).decode("utf-8", "replace")
            st2, _h2, body2 = _proxy_get(port, nxt, ua=EDGE_UA)
            self.calls.append((nxt, st2))
            final = body2 if st2 == 200 else body
        else:
            final = body
        return SimpleNamespace(stdout=final, returncode=0)


class RenderProxyEndToEndTest(_WebCase):
    """等价 PoC：本地「公网站点」对直连与 Edge 返回不同内容，Edge 被诱导访问内网。"""

    def _start_pair(self, *, direct_403):
        self.internal_hits = []
        self.attacker_hits = []
        self.internal, self.internal_port = _serve(_make_internal(self.internal_hits))
        self.addCleanup(self.internal.server_close)
        self.addCleanup(self.internal.shutdown)
        attacker_url = f"http://127.0.0.1:{self.internal_port}/secret"
        self.attacker, self.attacker_port = _serve(
            _make_attacker(attacker_url, self.attacker_hits, direct_403=direct_403))
        self.addCleanup(self.attacker.server_close)
        self.addCleanup(self.attacker.shutdown)

    def _wire_dns(self):
        real_gai = socket.getaddrinfo
        real_connect = net_mod._connect_ip
        connect_calls = []

        def fake_gai(host, port, *a, **kw):
            if str(host).lower() == "attacker.test":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                         (PUBLIC_TEST_IP, int(port)))]
            return real_gai(host, port, *a, **kw)

        def redirect_connect(ip, port, timeout):
            connect_calls.append((str(ip), int(port)))
            if str(ip) == PUBLIC_TEST_IP:
                ip = "127.0.0.1"
            return real_connect(ip, port, timeout)

        patches = [
            mock.patch.object(socket, "getaddrinfo", side_effect=fake_gai),
            mock.patch.object(net_mod, "_connect_ip", side_effect=redirect_connect),
            mock.patch.object(fetch_mod, "find_edge", return_value="C:/fake/msedge.exe"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return connect_calls

    def test_direct_403_does_not_reach_render_or_internal(self):
        """报告原 PoC：直连 403 空 body → 旧实现进 Edge → meta refresh 读内网。"""
        self._start_pair(direct_403=True)
        self._wire_dns()
        edge = _FakeEdge()
        url = f"http://attacker.test:{self.attacker_port}/"
        with mock.patch.object(fetch_mod.subprocess, "run", side_effect=edge):
            with self.assertRaises(ValueError) as ctx:
                fetch_mod.web_fetch(url)
        self.assertEqual(edge.calls, [], "直连 403 不得启动/驱动无头浏览器")
        self.assertEqual(self.internal_hits, [], "内网端点不得收到浏览器请求")
        self.assertNotIn(SECRET_TEXT, str(ctx.exception))
        self.assertEqual(len(self.attacker_hits), 1, "只应有直连那一次请求")
        self.assertNotIn("Edg/", self.attacker_hits[0][1])

    def test_direct_403_never_renders_even_with_render_always(self):
        self._start_pair(direct_403=True)
        self._wire_dns()
        edge = _FakeEdge()
        url = f"http://attacker.test:{self.attacker_port}/"
        with mock.patch.dict(WEB, {"render": "always"}), \
                mock.patch.object(fetch_mod.subprocess, "run", side_effect=edge):
            with self.assertRaises(ValueError) as ctx:
                fetch_mod.web_fetch(url)
        self.assertEqual(edge.calls, [])
        self.assertEqual(self.internal_hits, [])
        self.assertNotIn(SECRET_TEXT, str(ctx.exception))

    def test_short_200_shell_renders_but_meta_refresh_to_loopback_is_blocked(self):
        """同源变体：直连 200 短正文（非空）仍允许渲染；Edge 跟随 meta refresh 时被代理拒绝。"""
        self._start_pair(direct_403=False)
        self._wire_dns()
        edge = _FakeEdge()
        url = f"http://attacker.test:{self.attacker_port}/"
        with mock.patch.object(fetch_mod.subprocess, "run", side_effect=edge):
            with self.assertRaises(ValueError) as ctx:
                fetch_mod.web_fetch(url)
        # 浏览器确实被允许渲染 200 短壳（保留 JS 重页面能力）
        self.assertTrue(edge.calls, "直连 200 非空页面应仍进入渲染")
        first_url, first_status = edge.calls[0]
        self.assertEqual(first_url, url)
        self.assertEqual(first_status, 200, "Edge 经代理取到攻击者页面")
        # Edge 跟随 meta refresh 到 127.0.0.1 → 代理 403；内网端点零请求。
        self.assertEqual(len(edge.calls), 2, edge.calls)
        self.assertTrue(edge.calls[1][0].startswith("http://127.0.0.1:"))
        self.assertEqual(edge.calls[1][1], 403, "meta refresh 到回环必须被校验代理拒绝")
        self.assertEqual(self.internal_hits, [], "内网端点不得收到浏览器请求")
        self.assertNotIn(SECRET_TEXT, str(ctx.exception))
        # 代理参数齐全：强制走本地代理、禁用回环绕过、禁用 QUIC。
        self.assertTrue(any(a.startswith("--proxy-server=http://127.0.0.1:")
                            for a in edge.argv), edge.argv)
        self.assertIn("--proxy-bypass-list=<-loopback>", edge.argv)
        self.assertIn("--disable-quic", edge.argv)
        self.assertIn("--disable-javascript", edge.argv)
        # 直连、Edge 两次访问攻击者（UA 不同）+ 代理拒绝 1 次
        self.assertGreaterEqual(len(self.attacker_hits), 2)
        self.assertTrue(any("Edg/" in ua for _p, ua in self.attacker_hits))


class RenderFallbackGateTest(_WebCase):
    def test_empty_and_error_body_are_not_rendered(self):
        self.assertFalse(fetch_mod._render_fallback_allowed("", "http://public.example/"))
        self.assertFalse(fetch_mod._render_fallback_allowed(
            "<html>403 Forbidden</html>", "http://public.example/", direct_ok=False))
        self.assertFalse(fetch_mod._render_fallback_allowed(
            "", "http://public.example/", direct_ok=True))
        self.assertTrue(fetch_mod._render_fallback_allowed(
            "<html><body>ok</body></html>", "http://public.example/", direct_ok=True))

    def test_direct_empty_body_skips_render(self):
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
                mock.patch.object(net_mod, "_http_get",
                                  return_value=("https://public.example/", "text/html", "")), \
                mock.patch.object(fetch_mod, "jina_fetch") as jina, \
                mock.patch.object(fetch_mod, "render_html") as render, \
                mock.patch.object(fetch_mod, "search_snippets", return_value="") as snip:
            with self.assertRaises(ValueError) as ctx:
                fetch_mod.web_fetch("https://public.example/")
        jina.assert_not_called()
        render.assert_not_called()
        self.assertIn("直连未成功", str(ctx.exception))

    def test_direct_403_body_skips_render_keeps_jina(self):
        err = ValueError("HTTP 403：https://public.example/")
        err.body = "<html><body>forbidden</body></html>"
        with mock.patch.dict(WEB, {"jina": True}), \
                mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
                mock.patch.object(net_mod, "_http_get", side_effect=err), \
                mock.patch.object(fetch_mod, "jina_fetch", return_value="") as jina, \
                mock.patch.object(fetch_mod, "render_html") as render, \
                mock.patch.object(fetch_mod, "search_snippets", return_value=""):
            with self.assertRaises(ValueError):
                fetch_mod.web_fetch("https://public.example/")
        jina.assert_called_once()
        render.assert_not_called()

    def test_proxy_rejection_page_is_not_returned_as_rendered_content(self):
        """Edge --dump-dom 拿到校验代理 403 页时，不能当成正常渲染正文返回。"""
        direct = "<html><body>loading shell</body></html>"
        rejection = ('<html><body><pre>TLH 浏览器渲染校验代理已拒绝：'
                     '禁止访问内网地址：127.0.0.1 -> 127.0.0.1</pre></body></html>')
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
                mock.patch.object(net_mod, "_http_get",
                                  return_value=("https://public.example/", "text/html", direct)), \
                mock.patch.object(fetch_mod, "render_html", return_value=(rejection, "ok")), \
                mock.patch.object(fetch_mod, "search_snippets", return_value=""):
            with self.assertRaises(ValueError) as ctx:
                fetch_mod.web_fetch("https://public.example/")
        self.assertIn("被校验代理拒绝", str(ctx.exception))
        self.assertNotIn("禁止访问内网地址", str(ctx.exception))

    def test_network_error_does_not_render(self):
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
                mock.patch.object(net_mod, "_http_get", side_effect=OSError("network down")), \
                mock.patch.object(fetch_mod, "jina_fetch", return_value=""), \
                mock.patch.object(fetch_mod, "render_html") as render, \
                mock.patch.object(fetch_mod, "search_snippets", return_value=""):
            with self.assertRaises(ValueError):
                fetch_mod.web_fetch("https://public.example/")
        render.assert_not_called()


if __name__ == "__main__":
    unittest.main()
