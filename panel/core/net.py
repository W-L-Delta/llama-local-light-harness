"""联网安全护栏与 HTTP 层：SSRF 拦截、URL 校验、带缓存 opener、超时取回。

对外只需要 _http_get() 和 safe_url()；其余为内部实现。
注意：本模块内部一律用裸名互相调用，外部调用方请用 net.xxx()，
这样打补丁只需要改本模块的属性。

SSRF 策略（2026-12-14 审计收口）：
* safe_url()：只允许 http/https；解析域名并逐个 IP 校验，拒绝内网/回环/保留地址。
* 直连路径（block_private 开、非 trusted_local、未开系统代理）：连接时**直接连到
  已校验的 IP**（Host / SNI 仍用原主机名，TLS 证书照常按主机名校验），不再第二次
  解析域名 —— DNS 重绑定没有再把请求发给内网 IP 的机会；重定向逐跳重新解析、校验并钉 IP。
* 开启 [web] use_system_proxy 时请求交给代理，目标地址由代理解析，本端只能做解析
  前置校验（代理解析到什么地址不受本端控制）——这是已知残余，README/CONFIG 写明。
* trusted_local=True（显式配置的本机端点）与 block_private=False 走普通 urllib 路径。
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from core.webconf import WEB

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
BLOCK_HOSTS = ("localhost", "localhost.localdomain")
REDIRECT_CODES = (301, 302, 303, 307, 308)
# 总时限（含连接/响应头/响应体/全部重定向跳）：逐次 socket timeout 会被慢速滴流重置，
# 这里再加一道不可重置的 deadline。
HTTP_TOTAL_TIMEOUT = 60.0
GET_TOTAL_TIMEOUT = 60.0


class SSRFBlocked(ValueError):
    """目标被 SSRF 防护拒绝：内网/回环/保留地址，或重定向/连接实际落在这些地址上。

    继承 ValueError，原有按 ValueError 捕获的调用方行为不变；需要区分「安全拒绝」
    与普通 URL/网络错误的调用方（fetch.web_fetch 不再进入 Jina/浏览器兜底）
    用 isinstance(exc, net.SSRFBlocked) 判断。
    """


class HTTPTimeout(TimeoutError, ValueError):
    """一次 HTTP 调用超过总时限（连接/响应头/响应体慢速滴流）；同时是 TimeoutError 与
    ValueError，超时一律不返回半截响应当成功。"""


# 显式拒绝网段（is_global 对它们不可靠，见 CVE-2024-4032 的语义变更）
_DENY_NETS = [
    ipaddress.ip_network(n) for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
        "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16",
        "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4",
        "240.0.0.0/4", "::/128", "::1/128", "fc00::/7", "fe80::/10", "fec0::/10",
        "ff00::/8", "2001:db8::/32",
    )
]


def _ip_blocked(ip: ipaddress._BaseAddress) -> bool:
    """非公网地址一律拒绝：is_global 为 False 或命中显式 deny 表都算。

    100.64.0.0/10 是运营商 CGNAT + 阿里云元数据 100.100.100.200 所在网段，
    fec0::/10 是 IPv6 site-local，这两种 is_global 的判定在不同 Python 版本里不一致。
    """
    if not ip.is_global:
        return True
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return _ip_blocked(ip.ipv4_mapped)
    return any(ip in net for net in _DENY_NETS if net.version == ip.version)


def _resolve_checked(host: str, port: int) -> list[str]:
    """解析主机并校验**全部**地址；返回去重后的合法 IP 列表（任一命中内网即拒绝）。

    解析失败是普通 ValueError（不是 SSRFBlocked）；只有命中内网/保留网段才是 SSRFBlocked。
    """
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"域名解析失败：{host}（{exc}）") from exc
    addrs: list[str] = []
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            continue
        if _ip_blocked(ip):
            raise SSRFBlocked(f"禁止访问内网地址：{host} -> {addr}")
        if addr not in addrs:
            addrs.append(addr)
    if not addrs:
        raise ValueError(f"域名解析失败：{host}（没有可用地址）")
    return addrs


def _split_checked_url(url: str, *, trusted_local: bool = False,
                       force_block_private: bool = False):
    """校验 URL，返回 (clean_url, host, port, addrs)。

    addrs 只在「需要拦截内网」时有值：即接下来直连时要钉住的已校验 IP 列表
    （trusted_local / block_private=False 时为空，走普通 urllib 路径）。
    force_block_private=True 给 http_request 用：无论 [web] 配置如何都必须挡内网。
    """
    url = (url or "").strip()
    if not url:
        raise ValueError("URL 为空")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("只允许 http / https")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("URL 缺少主机名")
    if not trusted_local and (host in BLOCK_HOSTS or host.endswith(".local")
                              or host.endswith(".internal")):
        raise SSRFBlocked(f"禁止访问本机/内网主机：{host}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    addrs: list[str] = []
    if not trusted_local and (force_block_private or WEB.get("block_private", True)):
        addrs = _resolve_checked(host, port)
    return parsed.geturl(), host, port, addrs


def safe_url(url: str, *, trusted_local: bool = False) -> str:
    """校验 URL：只允许 http/https，禁止内网/回环地址（防 SSRF）。

    trusted_local=True 只给「自己显式配置的本机端点」用（例如 127.0.0.1 上的
    SearXNG）——这是主动选择的可信地址，不是任意输入的网址。
    """
    return _split_checked_url(url, trusted_local=trusted_local)[0]


def _refresh_header_url(value: str, base: str) -> str:
    """解析 HTTP ``Refresh: 0; url=...`` 头，返回绝对 URL（没有则空串）。"""
    raw = str(value or "")
    m = re.search(r"url\s*=\s*([^;\"'\s]+)", raw, re.I)
    if not m:
        return ""
    return urllib.parse.urljoin(base, m.group(1))


# --------------------------------------------------------------------------
# 直连钉 IP 的 HTTP(S) 客户端：不再二次解析域名（DNS 重绑定收口）
# --------------------------------------------------------------------------
def _host_ascii(host: str) -> str:
    """IDN → ASCII（Host 头与 TLS SNI 需要 ASCII 主机名）。"""
    return host if host.isascii() else host.encode("idna").decode("ascii")


def _connect_ip(ip: str, port: int, timeout: float) -> socket.socket:
    """直接连到给定 IP（不做 DNS 解析）。"""
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((ip, port))
    except Exception:  # noqa: BLE001
        try:
            sock.close()
        except OSError:
            pass
        raise
    return sock


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """连到已校验 IP 的 HTTP 连接；Host 头仍用原主机名（http.client 从 self.host 生成）。"""

    def __init__(self, host: str, port: int, ip: str, **kwargs):
        self._pin_ip = ip
        super().__init__(host, port, **kwargs)

    def connect(self):
        self.sock = _connect_ip(self._pin_ip, self.port, self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连到已校验 IP 的 HTTPS 连接：SNI 与证书主机名校验仍按原主机名。"""

    def __init__(self, host: str, port: int, ip: str, **kwargs):
        self._pin_ip = ip
        super().__init__(host, port, **kwargs)

    def connect(self):
        raw = _connect_ip(self._pin_ip, self.port, self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:  # noqa: BLE001
            try:
                raw.close()
            except OSError:
                pass
            raise


def _timeout_error(limit: float, url: str = "") -> HTTPTimeout:
    where = f"（{url}）" if url else ""
    return HTTPTimeout(f"读取超时：本次请求超过总时限 {float(limit):g} 秒{where}，已中止（不返回半截内容）")


def _deadline_after(limit: float) -> float:
    return time.monotonic() + max(0.01, float(limit))


def _total_limit(cap: float, timeout: float) -> float:
    """总时限至少 cap；调用方显式给了更大的逐次超时则按它放宽（不缩短已有配置）。"""
    return max(max(0.01, float(cap)), float(timeout or 0))


def _cut_connection(conn) -> None:
    """总 deadline 到点 shutdown 连接：慢速响应头/阻塞读取也会被一起掐断。"""
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:  # noqa: BLE001 - 已关闭/尚未连接时无需处理
            pass


def _arm_deadline(conn, deadline: float):
    # 给定时器留约 50ms 宽限：Windows 的定时器线程可能略早于 deadline 被唤醒，shutdown 后
    # 读取会抛 ConnectionAbortedError；若 monotonic 还差一点点没到 deadline，异常分支就会
    # 把它当普通网络错误而不是总时限超时（CI Windows py3.10 曾偶发）。稍晚掐断可保证
    # 中止一定发生在 deadline 之后，仍远小于逐次/socket 超时与测试余量。
    delay = max(0.0, deadline - time.monotonic()) + 0.05
    timer = threading.Timer(delay, _cut_connection, args=(conn,))
    timer.daemon = True
    timer.start()
    return timer


def _read_body(resp, limit: int, deadline: float, conn, total_limit: float,
               url: str = "") -> bytes:
    """分块读响应体并核对总 deadline；超时抛 HTTPTimeout，不把半截当成功。"""
    chunks: list[bytes] = []
    size = 0
    target = max(1, int(limit))
    read1 = getattr(resp, "read1", None)
    while size < target:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _timeout_error(total_limit, url)
        try:
            conn.sock.settimeout(max(0.001, remaining))
        except (AttributeError, OSError):
            pass
        try:
            n = min(65536, target - size)
            chunk = read1(n) if read1 is not None else resp.read(n)
        except HTTPTimeout:
            raise
        except TimeoutError as exc:
            raise _timeout_error(total_limit, url) from exc
        except (OSError, http.client.HTTPException) as exc:
            if time.monotonic() >= deadline:
                raise _timeout_error(total_limit, url) from exc
            raise
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    if time.monotonic() > deadline:
        raise _timeout_error(total_limit, url)
    return b"".join(chunks)


def _pinned_exchange(method: str, url: str, host: str, port: int, addrs: list[str],
                     timeout: float, headers: dict, body: bytes | None, *,
                     limit: int, total_limit: float, deadline: float | None = None):
    """按已校验 IP 逐个直连（不跟随重定向），在总 deadline 内读回 (status, reason, headers, raw)。"""
    parsed = urllib.parse.urlsplit(url)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    connect_host = _host_ascii(host)
    if deadline is None:
        deadline = _deadline_after(total_limit)
    last_exc: Exception | None = None
    for ip in addrs:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _timeout_error(total_limit, url)
        conn = timer = None
        try:
            sock_timeout = max(0.01, min(float(timeout), remaining))
            if parsed.scheme == "https":
                conn = _PinnedHTTPSConnection(
                    connect_host, port, ip, timeout=sock_timeout,
                    context=ssl.create_default_context())
            else:
                conn = _PinnedHTTPConnection(connect_host, port, ip, timeout=sock_timeout)
            conn.request(method, target, body=body, headers=headers)
            if time.monotonic() >= deadline:
                raise _timeout_error(total_limit, url)
            timer = _arm_deadline(conn, deadline)
            resp = conn.getresponse()
            raw = _read_body(resp, limit, deadline, conn, total_limit, url)
            return resp.status, str(resp.reason or ""), resp.headers, raw
        except HTTPTimeout:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            if time.monotonic() >= deadline:
                raise _timeout_error(total_limit, url) from exc
            last_exc = exc
        finally:
            if timer is not None:
                timer.cancel()
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
    if last_exc is not None:
        if isinstance(last_exc, TimeoutError):
            raise HTTPTimeout(f"请求超时：{url} 在总时限内没有完成（{last_exc}）") from last_exc
        raise last_exc
    raise OSError(f"连接失败：{url}")


def _pinned_get(url: str, host: str, port: int, addrs: list[str],
                timeout: float, headers: dict, *,
                deadline: float | None = None) -> tuple[int, object, bytes]:
    """按已校验 IP 列表逐个尝试直连（不跟随重定向）；多 IP 重试共享总 deadline，超时抛 HTTPTimeout。"""
    status, _reason, resp_headers, body = _pinned_exchange(
        "GET", url, host, port, addrs, timeout, headers, None,
        limit=MAX_BYTES, total_limit=_total_limit(GET_TOTAL_TIMEOUT, timeout),
        deadline=deadline)
    return status, resp_headers, body


# --------------------------------------------------------------------------
# http_request：任意方法、不跟随重定向、永远只允许公网且钉住解析 IP
# --------------------------------------------------------------------------
HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
HTTP_TIMEOUT = 20.0
HTTP_MAX_RESPONSE = 256 * 1024
HTTP_MAX_REQUEST_BYTES = 256 * 1024


def _pinned_request(method: str, url: str, host: str, port: int, addrs: list[str],
                    timeout: float, headers: dict, body: bytes | None,
                    max_bytes: int):
    """单次请求（不跟随重定向）；多 IP 重试共享总 deadline=HTTP_TOTAL_TIMEOUT，超时抛 HTTPTimeout。"""
    status, reason, resp_headers, raw = _pinned_exchange(
        method, url, host, port, addrs, timeout, headers, body,
        limit=max_bytes + 1, total_limit=_total_limit(HTTP_TOTAL_TIMEOUT, timeout))
    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    return status, reason, dict(resp_headers), raw, truncated


def _http_charset(ctype: str) -> str | None:
    m = re.search(r"charset\s*=\s*[\"']?([^;\"'\s]+)", str(ctype or ""), re.I)
    return m.group(1) if m else None


def _http_body_text(raw: bytes, ctype: str) -> str:
    """文本响应解码；明显二进制只给占位，不把乱码塞给模型。"""
    low = str(ctype or "").lower()
    textual = (not low or low.startswith("text/")
               or any(x in low for x in ("json", "xml", "javascript",
                                         "x-www-form-urlencoded", "yaml")))
    if raw and not textual:
        return f"[二进制响应，已省略 {len(raw)} 字节]"
    if raw and b"\x00" in raw[:2048]:
        return f"[二进制响应，已省略 {len(raw)} 字节]"
    return _decode(raw, _http_charset(ctype))


def http_request(url: str, *, method: str = "GET", headers: dict | None = None,
                 body: bytes | None = None, timeout: float = HTTP_TIMEOUT,
                 max_bytes: int = HTTP_MAX_RESPONSE) -> dict:
    """发送单次原始 HTTP 请求（禁止内网/系统代理/自动重定向）；timeout 是逐次 socket 超时，
    整次调用另受 HTTP_TOTAL_TIMEOUT 总时限约束，超时抛 HTTPTimeout（不返回半截响应）。
    """
    method = str(method or "GET").strip().upper()
    if method not in HTTP_METHODS:
        raise ValueError(f"method 只能是 {'/'.join(HTTP_METHODS)}")
    base_headers = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    if headers:
        base_headers.update({str(k): str(v) for k, v in headers.items()})
    # 强制挡内网，且永远走钉 IP 路径（即使系统配置了代理/关闭了 block_private）。
    cur, host, port, addrs = _split_checked_url(url, force_block_private=True)
    status, reason, resp_headers, raw, truncated = _pinned_request(
        method, cur, host, port, addrs, float(timeout), base_headers, body, int(max_bytes))
    ctype = resp_headers.get("Content-Type") or resp_headers.get("content-type") or ""
    return {
        "status": int(status), "reason": reason, "headers": resp_headers,
        "raw_bytes": len(raw), "truncated": bool(truncated), "content_type": ctype,
        "text": _http_body_text(raw, ctype), "url": cur,
    }


def format_http_response(result: dict) -> str:
    """把 http_request 的结果格式化成模型友好的纯文本。"""
    headers = result.get("headers") or {}
    lower = {str(k).lower(): str(v) for k, v in headers.items()}
    lines = [
        f"HTTP {int(result.get('status') or 0)} {str(result.get('reason') or '').strip()}".rstrip(),
        f"Content-Type: {result.get('content_type') or '(none)'}",
        f"Bytes: {int(result.get('raw_bytes') or 0)}（truncated: "
        f"{'true' if result.get('truncated') else 'false'}）",
    ]
    for key, label in (("location", "Location"), ("retry-after", "Retry-After")):
        value = lower.get(key)
        if value:
            lines.append(f"{label}: {value}")
    lines.append("")
    lines.append(str(result.get("text") or ""))
    return "\n".join(lines).rstrip()


# --------------------------------------------------------------------------
# 普通 urllib 路径（系统代理 / trusted_local / block_private=False）
# --------------------------------------------------------------------------
def _urllib_get(url: str, timeout: float, headers: dict) -> tuple[int, object, bytes, str]:
    """走 urllib 发一次 GET（不跟随重定向）；返回 (status, headers, body, final_url)。"""
    req = urllib.request.Request(url, headers=headers)
    opener = _opener(no_redirect=True)
    try:
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read(MAX_BYTES)
        except Exception:  # noqa: BLE001
            pass
        try:
            exc.close()
        except Exception:  # noqa: BLE001
            pass
        return exc.code, exc.headers, body, url
    try:
        body = resp.read(MAX_BYTES)
        return resp.status, resp.headers, body, (resp.geturl() or url)
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001
            pass


def _http_get(url: str, timeout: float | None = None, headers: dict | None = None,
              *, trusted_local: bool = False) -> tuple[str, str, str]:
    """带逐跳校验的 GET（手动跟随重定向）。返回 (final_url, content_type, body_text)。

    headers：额外请求头（自定义搜索 API 的鉴权头）。
    trusted_local：显式配置的本机端点，跳过内网拦截。
    直连（block_private 开、未开系统代理）时连接钉在已校验 IP 上；走系统代理时
    交给代理解析，只做前置校验（见模块 docstring）。直连的全部重定向跳共享一个
    总时限 GET_TOTAL_TIMEOUT，慢速滴流超时抛 HTTPTimeout。
    """
    if timeout is None:
        timeout = float(WEB.get("timeout", 15))
    total_limit = _total_limit(GET_TOTAL_TIMEOUT, timeout)
    deadline = _deadline_after(total_limit)
    base_headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
    }
    if headers:
        base_headers.update({str(k): str(v) for k, v in headers.items()})

    # 只有「直连 + 开内网拦截 + 非本机可信端点」才钉 IP；系统代理下地址由代理解析。
    strict = (bool(WEB.get("block_private", True)) and not trusted_local
              and not bool(WEB.get("use_system_proxy")))
    cur, host, port, addrs = _split_checked_url(url, trusted_local=trusted_local)

    for _ in range(MAX_REDIRECTS + 1):
        if strict:
            status, resp_headers, raw = _pinned_get(cur, host, port, addrs, timeout,
                                                    base_headers, deadline=deadline)
            final = cur
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _timeout_error(total_limit, cur)
            status, resp_headers, raw, final = _urllib_get(
                cur, max(0.01, min(float(timeout), remaining)), base_headers)

        if status in REDIRECT_CODES:
            loc = resp_headers.get("Location") or ""
            if not loc:
                raise ValueError(f"HTTP {status} 但缺少 Location")
            nxt = urllib.parse.urljoin(cur, loc)
            # 每一跳都重新校验；strict 下同时拿到下一跳要钉的已校验 IP 列表
            cur, host, port, addrs = _split_checked_url(nxt, trusted_local=trusted_local)
            continue

        if not (200 <= status < 300):
            err_body = ""
            try:
                err_body = _decode(raw, None)
            except Exception:  # noqa: BLE001
                pass
            err = ValueError(f"HTTP {status}：{cur}")
            err.body = err_body
            raise err

        # HTTP Refresh 头也是浏览器会跟随的导航；无头渲染兜底会无视逐跳校验。
        # 目标若解析到内网，直接按 SSRF 拒绝（web_fetch 不再进渲染/Jina）。
        refresh = _refresh_header_url(resp_headers.get("Refresh") or "", cur)
        if refresh:
            try:
                _split_checked_url(refresh, trusted_local=trusted_local)
            except SSRFBlocked:
                raise
            except ValueError:
                pass

        raw = raw or b""
        truncated = False
        try:
            total = int(resp_headers.get("Content-Length") or 0)
            truncated = total > len(raw)
        except (TypeError, ValueError):
            truncated = len(raw) >= MAX_BYTES
        ctype = resp_headers.get("Content-Type", "")
        if "application/pdf" in (ctype or "").lower() or raw[:5] == b"%PDF-":
            # PDF 交给上层决定：先试 Jina Reader，否则给出明确说明
            err = ValueError(f"这是 PDF 文件（约 {len(raw) // 1024} KB），直连无法解析文本")
            err.pdf = True
            err.raw = raw
            raise err
        charset = resp_headers.get_content_charset()
        text = _decode(raw, charset)
        if truncated:
            text += f"\n…（响应超过 {MAX_BYTES // 1024 // 1024} MB，已截断）"
        return final or cur, ctype, text
    raise ValueError("重定向次数过多")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _decode(raw: bytes, charset: str | None) -> str:
    for enc in (charset, "utf-8", "gb18030"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


_OPENER_CACHE: dict = {}


def _opener(no_redirect: bool = False):
    """按 [web] use_system_proxy 选择 opener。

    False（默认）：ProxyHandler({}) 强制直连，避免系统里配了半死的代理导致全部超时。
    True：跟随系统代理（Clash / Watt Toolkit 等），需要在代理里访问外网时打开。
    """
    use_proxy = bool(WEB.get("use_system_proxy"))
    key = (use_proxy, no_redirect)
    cached = _OPENER_CACHE.get(key)
    if cached is not None:
        return cached
    handlers = []
    if not use_proxy:
        handlers.append(urllib.request.ProxyHandler({}))
    if no_redirect:
        handlers.append(_NoRedirect())
    opener = urllib.request.build_opener(*handlers) if handlers else urllib.request.build_opener()
    _OPENER_CACHE[key] = opener
    return opener
