# -*- coding: utf-8 -*-
"""无头浏览器校验代理：Edge 渲染时的全部 HTTP(S) 流量都必须经过本地校验。

背景：web_fetch 直连层会逐跳校验 SSRF，但 headless Edge 是独立网络客户端，
meta refresh / 302 / 子资源都可能绕过直连层去访问回环、内网、云元数据。这里在
127.0.0.1 上起一个只监听本机的 HTTP forward proxy，把 Edge 的 ``--proxy-server``
指过来，并用 ``--proxy-bypass-list=<-loopback>`` 关掉 Chromium 对回环的隐式绕过：

* 只允许 http / https（CONNECT 视为 https），其它 scheme 一律 403。
* 每个请求（含 CONNECT）都解析目标主机、逐个 IP 做与 ``net.safe_url`` 相同的
  ``net._ip_blocked`` 校验（``[web] block_private=false`` 时按配置跳过内网拦截），
  然后直接连接已校验 IP（Host / TLS SNI 仍用原主机名），不二次解析。
* 被拒的请求返回 403，且不会向目标发出任何连接。
"""
from __future__ import annotations

import http.client
import http.server
import ipaddress
import select
import socket
import ssl
import threading
import urllib.parse

from core import net
from core.webconf import WEB

MAX_REQUEST_BODY = 8 * 1024 * 1024
MAX_RESPONSE_BODY = 16 * 1024 * 1024
# 拒绝页的正文标记：web_fetch 用它识别「--dump-dom 拿到的是代理 403 错误页」，
# 不把拒绝说明当浏览器渲染出的页面正文返回。
REJECT_MARKER = "TLH 浏览器渲染校验代理已拒绝"
_HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "trailers", "transfer-encoding", "upgrade",
})


def parse_authority(authority: str, default_port: int | None = None) -> tuple[str, int]:
    """解析 ``host:port`` / ``[v6]:port``（CONNECT 目标）→ (host, port)。"""
    raw = str(authority or "").strip()
    if not raw or any(ch in raw for ch in ("/", "@", "?", "#")):
        raise ValueError("目标必须是 host:port")
    try:
        parsed = urllib.parse.urlsplit("//" + raw)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"目标非法：{raw}") from exc
    if not host:
        raise ValueError("缺少主机名")
    if port is None:
        port = default_port or 0
    if not (1 <= int(port) <= 65535):
        raise ValueError(f"端口非法：{raw}")
    return host.lower(), int(port)


def _resolve_target(host: str, port: int) -> list[str]:
    """解析并校验目标主机，返回要钉住的 IP 列表；命中内网抛 net.SSRFBlocked。"""
    name = str(host or "").strip().lower().rstrip(".")
    if not name:
        raise net.SSRFBlocked("URL 缺少主机名")
    # 与 net._split_checked_url 一致：localhost/.local/.internal 永远拒绝。
    if name in net.BLOCK_HOSTS or name.endswith(".local") or name.endswith(".internal"):
        raise net.SSRFBlocked(f"禁止访问本机/内网主机：{name}")
    if not (1 <= int(port) <= 65535):
        raise net.SSRFBlocked(f"端口非法：{port}")
    addrs: list[str] = []
    literal = name.strip("[]")
    try:
        ipaddress.ip_address(literal.split("%")[0])
        addrs = [literal]
    except ValueError:
        try:
            infos = socket.getaddrinfo(name, port, proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise ValueError(f"域名解析失败：{name}（{exc}）") from exc
        for info in infos:
            addr = str(info[4][0])
            if addr and addr not in addrs:
                addrs.append(addr)
        if not addrs:
            raise ValueError(f"域名解析失败：{name}（没有可用地址）") from None
    if WEB.get("block_private", True):
        for addr in addrs:
            try:
                ip = ipaddress.ip_address(addr.split("%")[0])
            except ValueError:
                continue
            if net._ip_blocked(ip):
                raise net.SSRFBlocked(f"禁止访问内网地址：{name} -> {addr}")
    return addrs


def validate_url(url: str) -> tuple[str, str, int, list[str]]:
    """校验代理请求的绝对 URL；返回 (url, host, port, 已校验 IP 列表)。"""
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise net.SSRFBlocked(f"只允许 http / https，拒绝 scheme：{scheme or '(空)'}")
    host = (parsed.hostname or "").lower()
    if not host:
        raise net.SSRFBlocked("URL 缺少主机名")
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise net.SSRFBlocked(f"端口非法：{parsed.netloc}") from exc
    addrs = _resolve_target(host, port)
    return parsed.geturl(), host, port, addrs


class LocalValidatingProxy:
    """只绑定 127.0.0.1 的临时校验代理；``start()`` 后把 ``url`` 传给 --proxy-server。"""

    def __init__(self, *, timeout: float = 30.0):
        self.timeout = max(5.0, float(timeout))
        self.port = 0
        self.rejections: list[dict] = []
        self.requests: list[dict] = []
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._conns: set[socket.socket] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def record(self, *, host: str = "", port: int = 0, allowed: bool = False,
               error: str = "") -> None:
        item = {"host": str(host), "port": int(port), "allowed": bool(allowed),
                "error": str(error or "")}
        with self._lock:
            (self.requests if allowed else self.rejections).append(item)

    def track(self, sock: socket.socket) -> None:
        with self._lock:
            self._conns.add(sock)

    def untrack(self, sock: socket.socket) -> None:
        with self._lock:
            self._conns.discard(sock)

    def start(self) -> "LocalValidatingProxy":
        proxy = self

        class _Server(http.server.ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True
            block_on_close = False

            def __init__(self, addr):
                super().__init__(addr, _ProxyHandler)
                self.proxy = proxy

        self._server = _Server(("127.0.0.1", 0))
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.1},
            daemon=True, name="tlh-webproxy")
        self._thread.start()
        return self

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            try:
                server.shutdown()
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            conns = list(self._conns)
            self._conns.clear()
        for sock in conns:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if server is not None:
            try:
                server.server_close()
            except Exception:  # noqa: BLE001
                pass
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)


class _ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TLH-Proxy/1.0"
    sys_version = ""

    def log_message(self, fmt, *args):  # noqa: A003 - BaseHTTPRequestHandler API
        return

    @property
    def _proxy(self) -> LocalValidatingProxy:
        return self.server.proxy  # type: ignore[attr-defined]

    def setup(self):
        super().setup()
        try:
            self._proxy.track(self.connection)
        except Exception:  # noqa: BLE001
            pass

    def finish(self):
        try:
            self._proxy.untrack(self.connection)
        except Exception:  # noqa: BLE001
            pass
        try:
            super().finish()
        except OSError:
            pass

    # ---- 响应辅助 ----
    def _send_raw(self, status: int, reason: str, headers: list[tuple[str, str]],
                  body: bytes = b"") -> None:
        lines = [f"HTTP/1.1 {int(status)} {reason}"]
        lines.extend(f"{key}: {value}" for key, value in headers)
        head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1", "replace")
        try:
            self.wfile.write(head)
            if body:
                self.wfile.write(body)
            self.wfile.flush()
        except OSError:
            pass
        self.close_connection = True

    def _reject(self, status: int, reason: str, message: str, *,
                host: str = "", port: int = 0) -> None:
        self._proxy.record(host=host, port=port, allowed=False, error=message)
        body = (REJECT_MARKER + "：" + str(message) + "\n").encode("utf-8")
        self._send_raw(status, reason, [
            ("Content-Type", "text/plain; charset=utf-8"),
            ("Content-Length", str(len(body))),
            ("Connection", "close"),
            ("Cache-Control", "no-store"),
        ], body)

    def _read_body(self) -> bytes | None:
        encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in encoding:
            chunks: list[bytes] = []
            total = 0
            while True:
                line = self.rfile.readline(65536)
                if not line:
                    raise ValueError("chunked 请求体不完整")
                try:
                    size = int(line.split(b";", 1)[0].strip(), 16)
                except ValueError as exc:
                    raise ValueError("chunked 请求体长度非法") from exc
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(65536)
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    break
                total += size
                if total > MAX_REQUEST_BODY:
                    raise ValueError("请求体过大")
                data = self.rfile.read(size)
                if len(data) != size:
                    raise ValueError("chunked 请求体不完整")
                chunks.append(data)
                if self.rfile.readline(4) not in (b"\r\n", b"\n"):
                    raise ValueError("chunked 请求体格式错误")
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if length is None:
            return None
        try:
            size = int(length)
        except ValueError as exc:
            raise ValueError("Content-Length 非法") from exc
        if size < 0 or size > MAX_REQUEST_BODY:
            raise ValueError("请求体过大")
        if size == 0:
            return b""
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError("请求体不完整")
        return data

    @staticmethod
    def _guess_host(url: str) -> str:
        try:
            return str(urllib.parse.urlsplit(str(url or "")).hostname or "")
        except ValueError:
            return ""

    # ---- 绝对 URI 的转发（http / https） ----
    def _handle_http(self) -> None:
        raw_path = str(self.path or "")
        try:
            url, host, port, addrs = validate_url(raw_path)
        except net.SSRFBlocked as exc:
            self._reject(403, "Forbidden", str(exc), host=self._guess_host(raw_path))
            return
        except ValueError as exc:
            self._reject(400, "Bad Request", str(exc), host=self._guess_host(raw_path))
            return
        try:
            body = self._read_body()
        except ValueError as exc:
            self._reject(400, "Bad Request", str(exc), host=host, port=port)
            return
        parsed = urllib.parse.urlsplit(url)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        headers: dict[str, str] = {}
        for key, value in self.headers.items():
            low = key.lower()
            if low in _HOP_BY_HOP or low in ("proxy-connection", "proxy-authorization"):
                continue
            headers[key] = value
        headers["Connection"] = "close"
        connect_host = net._host_ascii(host)
        conn = None
        last_exc: Exception | None = None
        for ip in addrs:
            try:
                if parsed.scheme == "https":
                    conn = net._PinnedHTTPSConnection(
                        connect_host, port, ip, timeout=self._proxy.timeout,
                        context=ssl.create_default_context())
                else:
                    conn = net._PinnedHTTPConnection(
                        connect_host, port, ip, timeout=self._proxy.timeout)
                conn.request(self.command, target, body=body, headers=headers)
                resp = conn.getresponse()
                break
            except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                last_exc = exc
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                conn = None
        if conn is None:
            self._reject(502, "Bad Gateway",
                         f"连接目标失败：{host}:{port}（{last_exc or '无可用地址'}）",
                         host=host, port=port)
            return
        try:
            status = int(resp.status)
            reason = str(resp.reason or "")
            raw = resp.read(MAX_RESPONSE_BODY + 1)
            truncated = len(raw) > MAX_RESPONSE_BODY
            if truncated:
                raw = raw[:MAX_RESPONSE_BODY]
            upstream = list(resp.getheaders())
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            self._reject(502, "Bad Gateway", f"读取目标响应失败：{exc}",
                         host=host, port=port)
            return
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        self._proxy.record(host=host, port=port, allowed=True)
        skip = _HOP_BY_HOP | {"content-length"}
        out: list[tuple[str, str]] = [(k, v) for k, v in upstream
                                      if k.lower() not in skip]
        no_body = (self.command == "HEAD" or status in (204, 304)
                   or 100 <= status < 200)
        if not no_body:
            out.append(("Content-Length", str(len(raw))))
        out.append(("Connection", "close"))
        self._send_raw(status, reason, out, b"" if no_body else raw)

    def do_GET(self):
        self._handle_http()

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    # ---- CONNECT 隧道（https）：先校验、再连已校验 IP ----
    def do_CONNECT(self):
        raw_authority = str(self.path or "")
        try:
            host, port = parse_authority(raw_authority, 443)
            addrs = _resolve_target(host, port)
        except net.SSRFBlocked as exc:
            self._reject(403, "Forbidden", str(exc),
                         host=self._guess_host("//" + raw_authority))
            return
        except ValueError as exc:
            self._reject(400, "Bad Request", str(exc),
                         host=self._guess_host("//" + raw_authority))
            return
        upstream = None
        last_exc: Exception | None = None
        for ip in addrs:
            try:
                upstream = net._connect_ip(ip, port, self._proxy.timeout)
                break
            except OSError as exc:
                last_exc = exc
        if upstream is None:
            self._reject(502, "Bad Gateway",
                         f"连接目标失败：{host}:{port}（{last_exc or '无可用地址'}）",
                         host=host, port=port)
            return
        self._proxy.record(host=host, port=port, allowed=True)
        self._proxy.track(upstream)
        try:
            self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self.wfile.flush()
            self._tunnel(self.connection, upstream)
        except OSError:
            pass
        finally:
            self._proxy.untrack(upstream)
            try:
                upstream.close()
            except OSError:
                pass
        self.close_connection = True

    def _tunnel(self, client: socket.socket, upstream: socket.socket) -> None:
        timeout = self._proxy.timeout
        client.settimeout(timeout)
        upstream.settimeout(timeout)
        peers = [client, upstream]
        while True:
            try:
                readable, _, _ = select.select(peers, [], [], timeout)
            except (OSError, ValueError):
                return
            if not readable:
                return
            for sock in readable:
                try:
                    data = sock.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                other = upstream if sock is client else client
                try:
                    other.sendall(data)
                except OSError:
                    return


def start_proxy(*, timeout: float = 30.0) -> LocalValidatingProxy:
    """起一个临时校验代理（调用方负责 ``stop()``）。"""
    return LocalValidatingProxy(timeout=timeout).start()
