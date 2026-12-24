# -*- coding: utf-8 -*-
"""HTTP 基类：输出、静态资源、回环 Host + 同源 Origin + 可选口令校验。"""
from __future__ import annotations

import errno
import json
import select
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler

import i18n as local_i18n
from config import PANEL_DIR, ROOT
from core import authguard
from core.helpers import is_loopback_host
from core.panelfs import _sanitize_json

# 并发上限（审计 Q6/A-P3-8）：ThreadingHTTPServer 不设上限，热循环/坏客户端能把
# 线程数拉爆。超限直接回 503，不启动 handler；读请求很快，16 个槽位够用。
CONCURRENCY_LIMIT = 16
_SLOTS = threading.BoundedSemaphore(CONCURRENCY_LIMIT)
# 长连接（SSE）单独计量。一次流式对话可能持续几分钟，不能一直占着上面的短请求槽位——
# 否则 16 个聊天窗口就能把面板饿死（所有 API 一起 503）。
# 流式请求在发完响应头后立刻把短槽位还回去，改用这里的额度。
STREAM_LIMIT = 8
_STREAM_SLOTS = threading.BoundedSemaphore(STREAM_LIMIT)
# 空闲 keep-alive 连接最长占一个线程的时间（秒）。BaseHTTPRequestHandler 从
# StreamRequestHandler 继承这个类属性并设置 socket 超时。
IDLE_TIMEOUT = 30

# 客户端提前断开/写不出去：不是服务端内部错误，不该记「内部错误」Traceback（B-19）。
# WinError 10053/10054/10058/10060 分别对应 CONNABORTED/CONNRESET/SHUTDOWN/TIMEDOUT；
# POSIX 用 errno 里的同名值（Windows 上 errno 常量就是 WSA 码）。
_CLIENT_DISCONNECT_ERRNOS = frozenset(
    getattr(errno, name) for name in
    ("ECONNRESET", "EPIPE", "ECONNABORTED", "ESHUTDOWN", "ETIMEDOUT")
    if hasattr(errno, name)
)
_CLIENT_DISCONNECT_WINERRORS = frozenset({10053, 10054, 10058, 10060})


def is_client_disconnect(exc: BaseException) -> bool:
    """异常是否属于「对端已经断开/写不出去」。

    只认明确的断连类（BrokenPipe/ConnectionReset/Aborted、WinError 10053/10054 等）；
    其余 OSError 仍按服务端内部错误处理，避免把真故障吞掉。
    """
    if isinstance(exc, (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)):
        return True
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _CLIENT_DISCONNECT_WINERRORS:
            return True
        if getattr(exc, "errno", None) in _CLIENT_DISCONNECT_ERRNOS:
            return True
    return False

# ---------------------------------------------------------------------------
# 浏览器安全响应头（v0.2.5）
#
# CSP 挡的是「页面被注入」的后果：聊天页把模型输出 / 网页抓取内容 / 工具回显
# 拼成 HTML 再塞进 DOM，只要有地方漏转义，注入的脚本就会拿到整个面板 API。
# 这里把脚本收紧到同源：两个页面都没有内联 <script> 和 on* 处理器（见
# tests/test_security_headers.py），注入的 <script>/onerror=/javascript: 一律不执行。
#
# style-src 必须放 'unsafe-inline'：chat.html 4 处 + ui.html 27 处内联 style 属性，
# 登录页还有一段 <style>，否则 #modelWarn / #permMenu 这类靠 display:none 藏着的元素
# 会直接露出来。收紧它需要把内联样式改成 class，收益不值，先留着。
# ---------------------------------------------------------------------------
CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    # 聊天页会浏览器直连 llama-server（8080 / 常驻实例端口）拉 /v1/models 和流式对话，
    # 端口可配，所以放行整个回环网段；外网仍然一律不放（Host/Origin 校验另有把关）。
    "connect-src 'self' http://127.0.0.1:* http://localhost:*; "
    "media-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", CSP),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
)


class PanelHTTPBase(BaseHTTPRequestHandler):
    server_version = "llama-panel/1.0"
    protocol_version = "HTTP/1.1"
    timeout = IDLE_TIMEOUT

    # 由 app.main() 按 --port/--host 覆盖（路由里的 A.PANEL_PORT 另有单独一份）
    panel_port = 8090
    bind_host = "127.0.0.1"

    def handle_one_request(self):
        """每个请求占一个并发槽位；拿不到就回最小 503（审计 Q6）。"""
        # 记住「本次 acquire 的是哪个信号量」再释放，不要到 finally 里重新读全局：
        # 测试会把 _SLOTS 换成更小的 BoundedSemaphore 来验证上限，如果在 finally 里
        # 重新读，释放的可能是另一个对象 → "Semaphore released too many times"
        # （CI 日志里出现过：上一次重试留下的服务线程仍在收尾）。
        slots = _SLOTS
        if not slots.acquire(blocking=False):
            self.close_connection = True
            try:
                # 还没解析请求行，不能走 _send（send_response 会读 self.requestline）。
                # 直接写最小响应后关连接（审计 Q6）。
                self.wfile.write(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: text/plain; charset=utf-8\r\n"
                    b"Content-Length: 4\r\nConnection: close\r\n\r\nbusy")
                self.wfile.flush()
            except Exception:  # noqa: BLE001  回不出 503 也不能把线程拖在这里
                pass
            return
        self._slot = slots
        try:
            super().handle_one_request()
        finally:
            self._release_request_slot()

    def _release_request_slot(self) -> None:
        """归还短请求槽位；可以重复调用（流式路径会提前还一次）。

        记着自己当初拿到的是哪个信号量：测试会在处理期间替换全局 `_SLOTS`，
        到 finally 里重新读全局就会 release 到别的对象上（CI 报过
        "Semaphore released too many times"）。
        """
        slot = getattr(self, "_slot", None)
        if slot is None:
            return
        self._slot = None
        try:
            slot.release()
        except ValueError:  # 已经还过一次
            pass

    def log_message(self, fmt, *args):  # 安静一点
        return

    # ---- 输出 ----
    def _send(self, status: int, body: bytes, content_type: str,
              extra: list[tuple[str, str]] | None = None, cache: str = "no-store"):
        """发响应。

        `cache` 是默认缓存策略；调用方在 `extra` 里显式给了 Cache-Control 就以它为准，
        不再追加默认头——同一条响应发两个 Cache-Control 会让 `public, max-age=…`
        被前面的 `no-store` 抵消（审计 P2-3）。
        """
        extra = list(extra or [])
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            explicit = {name.strip().lower() for name, _ in extra}
            if cache and "cache-control" not in explicit:
                self.send_header("Cache-Control", cache)
            for name, value in SECURITY_HEADERS:
                self.send_header(name, value)
            for name, value in extra:
                self.send_header(name, value)
            # end_headers() 会真的写响应头；浏览器关页/刷新时这里也可能抛
            # WinError 10053/10054（旧实现只在 write(body) 外捕获，导致 500/Traceback）。
            self.end_headers()
            self.wfile.write(body)
        except OSError as exc:
            if not is_client_disconnect(exc):
                raise
            self.close_connection = True

    # ---- 流式输出（SSE） ----
    #
    # `_send()` 每次都写 Content-Length，所以现在**发不出**流式响应。下面三个方法补上
    # 长连接路径；设计文档 §9 要求「每连接一个线程或轻量事件循环，明确上限并拒绝超额」，
    # 所以进流式后立刻把短请求槽位还回去，改用 STREAM_LIMIT 单独计量。
    def _stream_start(self, content_type: str = "text/event-stream; charset=utf-8",
                      extra: list[tuple[str, str]] | None = None) -> bool:
        """开始一个长响应：无 Content-Length、`Connection: close`、逐块 flush。

        返回 False 表示长连接额度已满（已经回过 503），调用方直接返回即可。
        """
        stream_slots = _STREAM_SLOTS
        if not stream_slots.acquire(blocking=False):
            self.close_connection = True
            self._error("长连接已达上限，请稍后再试", 503)
            return False
        self._stream_slot = stream_slots
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            # 有反代时别让它攒着：SSE 必须逐块到达
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            for name, value in SECURITY_HEADERS:
                self.send_header(name, value)
            for name, value in extra or []:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.flush()
        except OSError as exc:
            # 客户端在发响应头前就断开：归还两个额度、静默收尾（真故障仍按 500 记）
            self._stream_end()
            self._release_request_slot()
            if not is_client_disconnect(exc):
                raise
            return False
        # 关键：长连接不再占用短请求槽位，否则几个聊天窗口就能把面板饿死
        self._release_request_slot()
        return True

    def _client_gone(self) -> bool:
        """对端是否已经关闭连接（FIN 到达）。

        只看写失败是不够的：SSE 的帧很小，浏览器关掉标签页之后，接下来几次
        `wfile.write` 仍会成功（进内核缓冲），服务端会以为还在看，
        把整轮跑完——"点停止"于是变成了"界面断开但模型继续生成"。
        这里对请求 socket 做一次非阻塞探活：可读且读到 EOF 就是关了。
        """
        sock = getattr(self, "connection", None)
        if sock is None:
            return False
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _stream_write(self, text: str) -> bool:
        """写一块并 flush；客户端已经断开时返回 False（调用方据此停掉上游）。"""
        if self._client_gone():
            return False
        try:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def _stream_end(self) -> None:
        """结束长响应：归还长连接额度（可重复调用）。"""
        slot = getattr(self, "_stream_slot", None)
        if slot is None:
            return
        self._stream_slot = None
        try:
            slot.release()
        except ValueError:
            pass

    def _lang(self) -> str:
        return local_i18n.normalize_lang(
            self.headers.get("X-Llama-Lang") or self.headers.get("Accept-Language"))

    def _localize_payload(self, value, depth: int = 0):
        """只翻译错误/提示类字段，避免碰对话内容和日志正文。"""
        if self._lang() != "en" or depth > 6:
            return value
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in ("error", "hint") and isinstance(v, str):
                    out[k] = local_i18n.translate(v, "en")
                else:
                    out[k] = self._localize_payload(v, depth + 1)
            return out
        if isinstance(value, list):
            return [self._localize_payload(v, depth + 1) for v in value]
        return value

    def _json(self, payload, status: int = 200, extra: list[tuple[str, str]] | None = None):
        if hasattr(self, "_localize_payload"):
            payload = self._localize_payload(payload)
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            # POSIX 非 UTF-8 文件名会以孤立代理项出现在字符串里；
            # 先替换成可编码文本，保证接口不 500/400（可逆性由反斜杠转义保留）。
            body = json.dumps(_sanitize_json(payload), ensure_ascii=False).encode("utf-8")
        if extra:
            # 只有显式给了额外头才传第四参：兼容只实现 3 参 _send 的旧桩/假 handler。
            self._send(status, body, "application/json; charset=utf-8", extra)
        else:
            self._send(status, body, "application/json; charset=utf-8")

    def _asset(self, path: str):
        """静态资源：/assets/* 来自 web/assets，/ui-assets/* 来自 panel/assets。"""
        if path.startswith("/assets/"):
            base = (ROOT / "web" / "assets").resolve()
            rel = path[len("/assets/"):]
        else:
            base = (PANEL_DIR / "assets").resolve()
            rel = path[len("/ui-assets/"):]
        target = (base / urllib.parse.unquote(rel)).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            return self._error("forbidden", 403)
        if not target.is_file():
            return self._error("not found", 404)
        ctype = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".png": "image/png",
            ".svg": "image/svg+xml",
            ".woff2": "font/woff2",
        }.get(target.suffix.lower(), "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype)

    def _error(self, message: str, status: int = 400):
        self._json({"error": message}, status)

    # ---- 路由 ----
    def _guard(self) -> bool:
        """所有请求的统一入口校验：必须有 Host、Host 必须是本机回环、Origin 必须同源。

        只接受回环 Host（127.0.0.1 / localhost / ::1，以及 --host 指定回环 IP 时
        的同一个 IP）。防 DNS 重绑定：恶意站点把自己的域名解析到 127.0.0.1 时，
        浏览器发出的 Host / Origin 仍是 evil.com:8090，这里直接拒绝。缺 Host 的
        请求直接拒绝（HTTP/1.1 客户端都会带；不再把空 Host 当作放行）。
        带 ``Sec-Fetch-Site: cross-site`` 的跨站请求（例如第三方页面的 img GET
        触发昂贵路由）一律 403；无该头的脚本/CLI 请求不受影响。

        不支持 LAN 访问：--host 给非回环地址会在启动时被拒绝（见 main），
        否则浏览器 Host 白名单就得放开到网卡 IP，DNS rebinding 防护会失效。
        远程访问请用 SSH 端口转发：
            ssh -L 8090:127.0.0.1:8090 账号@这台机器
        """
        port = self.panel_port
        bind = str(self.bind_host or "").strip().lower()
        extra_hosts: list[str] = []
        if bind and bind not in ("127.0.0.1", "localhost", "::1") and is_loopback_host(bind):
            extra_hosts.append(f"[{bind}]" if ":" in bind else bind)
        allowed_hosts = {
            f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}",
            "127.0.0.1", "localhost", "[::1]",
        }
        for extra in extra_hosts:
            allowed_hosts.add(f"{extra}:{port}")
            allowed_hosts.add(extra)
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            self._error("host header required", 400)
            return False
        if host not in allowed_hosts:
            self._error("host not allowed", 403)
            return False
        # Fetch Metadata：跨站页面发起的请求（含 GET / img / 表单）直接拒绝。缺席该头
        # 的老客户端（curl/脚本/测试）不拦；same-origin / same-site / none 放行。
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site and fetch_site not in ("same-origin", "same-site", "none"):
            self._error("cross-site request not allowed", 403)
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}",
                           f"http://[::1]:{port}"}
        for extra in extra_hosts:
            allowed_origins.add(f"http://{extra}:{port}")
        if origin and origin not in allowed_origins:
            self._error("origin not allowed", 403)
            return False
        # 可选鉴权：没配 [panel] token 时下面这段等于不存在（默认行为不变）。
        # 防的是「同一台机器上的其它账户/进程」，不是公网访问。
        #
        # AUTH-01：/api/ping 例外。启动脚本 / 桌面入口靠它判断「面板有没有在跑」，
        # 探测请求不带 token；配了口令后如果 ping 也 401，就会被误判成没起来、
        # 重复拉起抢端口。ping 只回 {"ok": true}，不泄露任何状态；Host / Origin
        # 校验仍在上面的统一入口里照常生效。
        token = authguard.panel_token()
        if token:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/api/ping":
                # P2-3：?token= 只允许登录入口（GET / 或 GET /index.html）使用——
                # 由 app.py 的登录路由换成 HttpOnly cookie 后 303。API（/api/*）、
                # /chat、静态资源和 POST 等一律不把 query 当凭据，只认 header / cookie
                # （或 GET 登录入口上的 ?token=），避免口令跟任意 URL 扩散到历史/日志。
                query = urllib.parse.parse_qs(parsed.query)
                login_entry = authguard.is_login_entry(
                    getattr(self, "command", ""), parsed.path)
                try:
                    allowed = authguard.check(token, self.headers,
                                              query if login_entry else None)
                except Exception:  # noqa: BLE001  鉴权自身出错时：既不放行，也不能把连接掐断
                    allowed = False
                if not allowed:
                    if parsed.path.startswith("/api/"):
                        self._error("需要访问口令（[panel] token）", 401)
                    else:
                        self._send(401, authguard.login_html().encode("utf-8"),
                                   "text/html; charset=utf-8")
                    return False
        return True

