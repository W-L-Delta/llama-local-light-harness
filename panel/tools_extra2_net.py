# -*- coding: utf-8 -*-
"""http_local 工具后端：受控访问本机 loopback HTTP 服务（host-side，默认关闭）。

安全模型：
- 入口要求 full；主代理还应把 http_local 标为 host-side/受治理工具并走审批。
- 端口白名单默认空；可由 ``allowed_ports`` 关键字注入、模块级 set_allowed_ports()，
  或配置 ``[tools] http_local_allowed_ports`` 提供。永远拒绝当前面板端口
  （默认 8090、环境变量 LLAMA_PANEL_PORT、已加载 app.PANEL_PORT）与非 loopback 主机。
- 只允许 http:// 且主机必须是 loopback 字面 IP 或 localhost（解析结果必须全部为
  loopback）；拒绝账号口令、私网、0.0.0.0、IPv4 映射地址、反斜杠与控制字符。
- 每次请求新建直连 HTTPConnection，不读系统代理环境变量；不跟随重定向；不自动
  携带任何凭据。请求头里的 Authorization/Cookie/Token/Secret/Api-Key 等一律拒绝，
  Host/Connection/Content-Length 等由本工具自己设置。请求体与响应体均有上限。
- 错误信息只包含主机/端口/错误类型，不回显请求头或请求体。
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.parse

from core import net
from tools_common import _err
from tools_extra2_util import require_level

CONFIG_SECTION = "tools"
CONFIG_KEY = "http_local_allowed_ports"
DEFAULT_TIMEOUT = 10.0
MIN_TIMEOUT = 0.1
MAX_TIMEOUT = 30.0
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 256 * 1024
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
_PANEL_DEFAULT_PORT = 8090
_CHUNK = 64 * 1024
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_HEADER_BLOCK = frozenset({
    "host", "connection", "content-length", "transfer-encoding", "proxy-connection",
    "proxy-authorization", "upgrade", "expect",
})
_HEADER_CREDENTIAL = frozenset({
    "authorization", "cookie", "x-api-key", "api-key", "x-key", "x-auth-token",
    "x-panel-token", "x-access-token", "x-csrf-token",
})
_HEADER_CREDENTIAL_PARTS = ("token", "secret", "password", "credential", "session-id",
                            "sessionid", "auth")

_INJECTED_PORTS: tuple[int, ...] | None = None


class HttpLocalError(ValueError):
    """http_local 的可预期失败（带下一步提示）。"""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


class HttpLocalTimeout(HttpLocalError):
    pass


def _raise(message: str, hint: str = ""):
    raise HttpLocalError(message, hint)


def parse_ports(value) -> tuple[int, ...]:
    """解析端口白名单：int、逗号/空格分隔字符串、或它们的序列；非法值抛 ValueError。"""
    if value is None:
        return ()
    if isinstance(value, bool):
        raise ValueError("端口列表不能包含布尔值")
    if isinstance(value, int):
        tokens: list = [value]
    elif isinstance(value, str):
        tokens = [t for t in re.split(r"[\s,;]+", value.strip()) if t]
    elif isinstance(value, (list, tuple, set, frozenset)):
        tokens = []
        for item in value:
            if isinstance(item, bool):
                raise ValueError("端口列表不能包含布尔值")
            if isinstance(item, int):
                tokens.append(item)
            elif isinstance(item, str):
                tokens.extend(t for t in re.split(r"[\s,;]+", item.strip()) if t)
            else:
                raise ValueError(f"端口必须是整数：{item!r}")
    else:
        raise ValueError("allowed_ports 必须是端口数组或逗号分隔字符串")
    ports: set[int] = set()
    for token in tokens:
        if isinstance(token, str):
            if not token.isdigit():
                raise ValueError(f"非法端口：{token[:20]!r}")
            number = int(token)
        else:
            number = int(token)
        if not 1 <= number <= 65535:
            raise ValueError(f"端口超出范围（1-65535）：{number}")
        ports.add(number)
    return tuple(sorted(ports))


def set_allowed_ports(ports) -> None:
    """模块级注入白名单（None 清除；空序列表示显式关闭）。仅供主代理/测试接线。"""
    global _INJECTED_PORTS
    _INJECTED_PORTS = None if ports is None else parse_ports(ports)


def _config_ports() -> tuple[int, ...]:
    try:
        from config import cfg_get, parse_conf
        raw = cfg_get(parse_conf(), CONFIG_SECTION, CONFIG_KEY, "")
    except Exception:  # noqa: BLE001 - 配置读不到时保持默认关闭
        return ()
    try:
        return parse_ports(raw)
    except ValueError as exc:
        raise HttpLocalError(f"配置 [{CONFIG_SECTION}] {CONFIG_KEY} 有误：{exc}",
                             "改成逗号分隔的端口号，例如 http_local_allowed_ports = 8080, 11434"
                             ) from exc


def _panel_ports(extra=None) -> set[int]:
    """当前面板端口集合：默认 8090 + 环境变量 + 已加载 app.PANEL_PORT + 注入值。"""
    ports = {_PANEL_DEFAULT_PORT}
    env = os.environ.get("LLAMA_PANEL_PORT", "").strip()
    if env.isdigit() and 1 <= int(env) <= 65535:
        ports.add(int(env))
    app_mod = sys.modules.get("app")
    value = getattr(app_mod, "PANEL_PORT", None) if app_mod is not None else None
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 65535:
        ports.add(value)
    if extra is not None:
        ports.update(parse_ports(extra))
    return ports


def _clamp_timeout(value) -> float:
    try:
        text = "" if value is None else str(value).strip()
        number = DEFAULT_TIMEOUT if text == "" else float(text)
    except (TypeError, ValueError, OverflowError):
        number = DEFAULT_TIMEOUT
    if number != number:  # NaN
        number = DEFAULT_TIMEOUT
    return max(MIN_TIMEOUT, min(MAX_TIMEOUT, number))


def _parse_target(raw: str) -> tuple[str, int, str]:
    """解析本机 URL，返回 (host, port, request-target)。不联网、不做白名单判断。"""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        _raise("URL 包含控制字符", "给出单行 URL")
    if "\\" in raw:
        _raise("URL 不能包含反斜杠", "只允许 http://主机:端口/路径 形式")
    if not raw:
        _raise("缺少 url", "例如 http://127.0.0.1:8080/health")
    try:
        parsed = urllib.parse.urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        _raise(f"URL 无法解析：{exc}", "检查主机/端口；端口必须是 1-65535")
    if parsed.scheme.lower() != "http":
        _raise("http_local 只允许 http://（本机 loopback HTTP）",
               "公网 https 用 http_request / web_fetch；本机请给出 http://127.0.0.1:<端口>/…")
    if parsed.username or parsed.password:
        _raise("URL 不能携带账号口令", "http_local 不转发任何凭据；把凭据留在服务端配置里")
    host = (parsed.hostname or "").lower()
    if not host:
        _raise("URL 缺少主机名", "例如 http://127.0.0.1:8080/health")
    if port is None:
        port = 80
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
        _raise("URL 路径包含控制字符", "检查 path/query")
    return host, int(port), target


def _loopback_addrs(host: str, port: int) -> list[str]:
    """只接受 loopback 字面 IP 或 localhost（解析结果必须全部为 loopback）。"""
    if host == "localhost":
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            _raise(f"无法解析 localhost：{exc}", "检查本机 hosts 与名称解析；也可直接用 127.0.0.1")
        addrs: list[str] = []
        for info in infos:
            addr = str(info[4][0]).split("%")[0]
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if ip.version == 6 and ip.ipv4_mapped is not None:
                ip = ip.ipv4_mapped
            if not ip.is_loopback:
                _raise(f"localhost 解析到非 loopback 地址 {addr}，已拒绝",
                       "只允许 127.0.0.1 / ::1")
            if addr not in addrs:
                addrs.append(addr)
        if not addrs:
            _raise("localhost 没有可用的 loopback 地址", "改用 127.0.0.1")
        addrs.sort(key=lambda a: 1 if ":" in a else 0)
        return addrs
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise HttpLocalError(f"只允许 loopback 主机（127.0.0.1 / ::1 / localhost）：{host}",
                             "不要用 0.0.0.0、私网 IP 或其它主机名；公网用 http_request") from exc
    if ip.version == 6 and ip.ipv4_mapped is not None:
        _raise("不接受 IPv4 映射地址，请直接使用 127.0.0.1", "使用 IPv4 或 ::1 字面地址")
    if not ip.is_loopback:
        _raise(f"禁止访问非 loopback 地址：{host}", "http_local 只访问本机服务；公网用 http_request")
    return [str(ip)]


def _is_credential_header(name_lower: str) -> bool:
    if name_lower in _HEADER_CREDENTIAL:
        return True
    if name_lower in ("authorization", "proxy-authorization", "cookie", "set-cookie"):
        return True
    return any(part in name_lower for part in _HEADER_CREDENTIAL_PARTS)


def _clean_headers(raw) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        _raise("headers 必须是字符串对象", '形如 {"Content-Type":"application/json"}')
    if len(raw) > 32:
        _raise("headers 太多（上限 32 个）", "只保留必要的请求头")
    out: dict[str, str] = {}
    for key, value in raw.items():
        name = str(key or "").strip()
        if not name or not _HEADER_NAME.match(name):
            _raise(f"header 名称不合法：{name[:80]!r}", "用标准 HTTP header 名称")
        low = name.lower()
        if low in _HEADER_BLOCK:
            _raise(f"不允许自定义 {name} header",
                   "由 http_local 自己设置 Host/Connection/Content-Length 等头")
        if _is_credential_header(low):
            _raise(f"不允许携带凭据类 header：{name}",
                   "http_local 不会发送 Authorization/Cookie/Token 等凭据")
        text = str(value if value is not None else "")
        if any(ch in text for ch in "\r\n"):
            _raise(f"header {name} 的值包含换行", "header 值必须是单行字符串")
        if len(text) > 8192:
            _raise(f"header {name} 太长", "减少 header 长度")
        out[name] = text
    return out


def _build_body(args: dict, method: str, headers: dict[str, str]) -> bytes | None:
    has_body = "body" in args and args.get("body") is not None
    has_json = "json" in args and args.get("json") is not None
    if has_body and has_json:
        _raise("body 和 json 只能给一个", "原始字符串用 body；JSON 用 json")
    if (has_body or has_json) and method in ("GET", "HEAD"):
        _raise(f"{method} 不接受请求体", "GET/HEAD 只读取；要提交数据请用 POST/PUT/PATCH/DELETE")
    body: bytes | None = None
    if has_json:
        try:
            body = json.dumps(args.get("json"), ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise HttpLocalError(f"json 无法序列化：{exc}", "给合法的 JSON 对象或数组") from exc
        if not any(k.lower() == "content-type" for k in headers):
            headers["Content-Type"] = "application/json"
    elif has_body:
        raw = args.get("body")
        if not isinstance(raw, str):
            _raise("body 必须是字符串", "JSON 请改用 json 参数")
        body = raw.encode("utf-8")
    if body is not None and len(body) > MAX_REQUEST_BYTES:
        _raise(f"请求体太大（上限 {MAX_REQUEST_BYTES} 字节）", "减少 body/json 体积")
    return body


def _single_request(addrs: list[str], port: int, target: str, method: str,
                    headers: dict[str, str], body: bytes | None, timeout: float,
                    host_header: str):
    """对已确认的 loopback 地址发一次请求；不跟随重定向。"""
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    timeout_msg = f"请求超时（总时限 {timeout:g} 秒）"
    timeout_hint = "调大 timeout 或确认本机服务响应正常"
    for addr in addrs:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HttpLocalTimeout(timeout_msg, timeout_hint)
        conn = http.client.HTTPConnection(addr, port, timeout=remaining)
        sent = False
        try:
            req_headers = dict(headers)
            req_headers["Host"] = host_header
            req_headers.setdefault("User-Agent", net.UA)
            req_headers.setdefault("Accept", "*/*")
            req_headers.setdefault("Accept-Encoding", "identity")
            req_headers.setdefault("Connection", "close")
            conn.request(method, target, body=body, headers=req_headers)
            sent = True
            if conn.sock is not None:
                conn.sock.settimeout(max(0.001, deadline - time.monotonic()))
            resp = conn.getresponse()
            status = int(resp.status)
            reason = str(resp.reason or "")
            resp_headers = {str(k): str(v) for k, v in resp.getheaders()}
            buf = bytearray()
            truncated = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HttpLocalTimeout(timeout_msg, timeout_hint)
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(max(0.001, remaining))
                    except OSError:
                        pass
                try:
                    chunk = resp.read(_CHUNK)
                except (TimeoutError, socket.timeout) as exc:
                    raise HttpLocalTimeout(
                        f"读取响应超时（总时限 {timeout:g} 秒）", timeout_hint) from exc
                if not chunk:
                    break
                if len(buf) + len(chunk) > MAX_RESPONSE_BYTES:
                    take = MAX_RESPONSE_BYTES - len(buf)
                    if take > 0:
                        buf.extend(chunk[:take])
                    truncated = True
                    break
                buf.extend(chunk)
            return status, reason, resp_headers, bytes(buf), truncated
        except HttpLocalTimeout:
            raise
        except (TimeoutError, socket.timeout) as exc:
            last_error = exc
            if time.monotonic() >= deadline:
                raise HttpLocalTimeout(timeout_msg, timeout_hint) from exc
            if sent and method not in ("GET", "HEAD"):
                raise HttpLocalError(
                    "请求已发送但连接中断，未自动重试（避免重复写入）",
                    "确认本机服务状态后，再决定是否重试") from exc
            continue
        except (OSError, http.client.HTTPException) as exc:
            last_error = exc
            if time.monotonic() >= deadline:
                raise HttpLocalTimeout(timeout_msg, timeout_hint) from exc
            if sent and method not in ("GET", "HEAD"):
                raise HttpLocalError(
                    "请求已发送但连接中断，未自动重试（避免重复写入）",
                    "确认本机服务状态后，再决定是否重试") from exc
            continue
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    if last_error is not None:
        raise last_error
    raise OSError("连接失败")


def _host_header(host: str, port: int) -> str:
    shown = f"[{host}]" if ":" in host else host
    return shown if port == 80 else f"{shown}:{port}"


def _tool_http_local(args: dict, workspace: str, level: str, web_ok: bool | None = None,
                     *, allowed_ports=None, panel_ports=None):
    """受控访问本机 loopback HTTP：返回格式化响应文本或 _err。"""
    bad = require_level("http_local", level, "full")
    if bad:
        return bad
    try:
        if allowed_ports is not None:
            ports = parse_ports(allowed_ports)
        elif _INJECTED_PORTS is not None:
            ports = _INJECTED_PORTS
        else:
            ports = _config_ports()
    except HttpLocalError as exc:
        return _err("http_local", str(exc), exc.hint)
    except ValueError as exc:
        return _err("http_local", f"allowed_ports 有误：{exc}",
                    "用端口数组或逗号分隔字符串，例如 8080,11434")
    if not ports:
        return _err("http_local", "http_local 默认关闭：未配置 loopback 端口白名单",
                    "由操作者在配置 [tools] http_local_allowed_ports 中列入明确端口（逗号分隔），"
                    "或由主代理通过 allowed_ports 注入")
    try:
        blocked = _panel_ports(panel_ports)
    except ValueError as exc:
        return _err("http_local", f"panel_ports 有误：{exc}", "内部接线错误：检查 panel_ports 注入")
    raw_url = str(args.get("url") or "").strip()
    if not raw_url:
        return _err("http_local", "缺少 url", "给出本机服务地址，例如 http://127.0.0.1:8080/health")
    method = str(args.get("method") or "GET").strip().upper()
    if method not in METHODS:
        return _err("http_local", f"method 只能是 {'/'.join(METHODS)}：{method}",
                    "只开放 GET/HEAD/POST/PUT/PATCH/DELETE")
    timeout = _clamp_timeout(args.get("timeout"))
    try:
        host, port, target = _parse_target(raw_url)
        if port in blocked:
            _raise(f"禁止访问当前面板端口：{port}",
                   "面板 API 不走 http_local；本机其它服务请在白名单中列端口")
        if port not in ports:
            allowed_text = ", ".join(str(p) for p in ports)
            _raise(f"端口 {port} 不在 http_local 白名单内（允许：{allowed_text}）",
                   "由操作者把端口加入 [tools] http_local_allowed_ports 后重试")
        addrs = _loopback_addrs(host, port)
        headers = _clean_headers(args.get("headers"))
        body = _build_body(args, method, headers)
        host_header = _host_header(host, port)
        status, reason, resp_headers, raw_body, truncated = _single_request(
            addrs, port, target, method, headers, body, timeout, host_header)
    except HttpLocalTimeout as exc:
        return _err("http_local", str(exc), exc.hint)
    except HttpLocalError as exc:
        return _err("http_local", str(exc), exc.hint)
    except ConnectionRefusedError:
        return _err("http_local", f"连接被拒绝：{host}:{port} 没有可访问的本机服务",
                    "确认服务已启动并监听该端口")
    except (TimeoutError, socket.timeout):
        return _err("http_local", f"请求超时（{timeout:g} 秒）", "调大 timeout 或确认本机服务响应正常")
    except (OSError, http.client.HTTPException) as exc:
        return _err("http_local", f"请求失败：{type(exc).__name__}: {exc}",
                    "确认本机服务地址/端口正确、协议为 http，且服务未中途断开")
    ctype = resp_headers.get("Content-Type") or resp_headers.get("content-type") or ""
    text = net._http_body_text(raw_body, ctype)
    result = {"status": status, "reason": reason, "headers": resp_headers,
              "raw_bytes": len(raw_body), "truncated": truncated, "content_type": ctype,
              "text": text, "url": raw_url}
    out = net.format_http_response(result)
    if status in net.REDIRECT_CODES:
        out += "\n（未跟随重定向；http_local 不自动跳转。需要访问目标地址请另行调用。）"
    return out


__all__ = ["HttpLocalError", "_tool_http_local", "parse_ports", "set_allowed_ports"]
