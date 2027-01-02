# -*- coding: utf-8 -*-
"""HTTP / SSE 版 MCP 客户端（远端固定 full，数据会离开本机）。

支持的真实子集：

- ``transport=http``：Streamable HTTP 的 POST JSON-RPC；响应既可以是
  ``application/json``，也可以是 ``text/event-stream``（按请求 id 取结果）。
  会话 ID 存在时，``close()`` 会尽力发送一次 HTTP ``DELETE`` 显式终止会话
  （服务端 405、其他非 2xx 或网络失败忽略，本地状态照常清理）。
  初始化成功后另开独立 GET 事件流接收服务端通知/请求；断线按退避重连并携带
  ``Last-Event-ID``，405/其他 4xx 或非事件流响应视为服务端不提供该流。
  服务端请求默认回 ``-32601``；只有注入 ``server_request_handler`` 并显式传入
  ``client_capabilities`` 时才启用对应能力，默认不声明 sampling/roots/elicitation。
- ``transport=sse``：旧版 HTTP+SSE：先 GET 事件流，等待 ``endpoint`` 事件，
  再把 JSON-RPC POST 到同源 endpoint，响应从事件流读取。
- 两条路径都沿用 net 的已校验 IP 直连、不跟随重定向、总时限与
  ``Mcp-Session-Id``；配置 headers 只认引用，解析值只在内存并参与脱敏。

服务端发来的 ``method`` 不会直接执行本地逻辑；只有显式注入的处理器才处理
服务端请求，请求只按本地白名单调用。
"""
from __future__ import annotations

import copy
import http.client
import json
import queue
import socket
import ssl
import threading
import time
import urllib.parse
from typing import Any, Callable, Mapping

from core import net
from core.mcp_errors import (McpCancelled, McpConfigError, McpError, McpNetworkError,
                             McpProtocolError, McpRequestError, McpTimeoutError)
from core.mcp_profile import build_http_headers, require_profile
from core.mcp_protocol import (CLIENT_INFO, MAX_LIST_PAGES, MAX_RESPONSE_BYTES,
                               MAX_TOOLS, PROTOCOL_VERSION, check_pinned_version,
                               jsonrpc_notification, jsonrpc_request)
from core.mcp_refs import redact_text
from core.mcp_sse import SseParser, StreamPump
from core.mcp_sse_client import LegacySseMixin
from core.mcp_http_events import StreamableEventMixin


def _resolve_addrs(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise McpNetworkError(f"无法解析 MCP HTTP 主机：{host}") from exc
    addrs: list[str] = []
    for info in infos:
        addr = str(info[4][0]).split("%")[0]
        if addr and addr not in addrs:
            addrs.append(addr)
    if not addrs:
        raise McpNetworkError(f"MCP HTTP 主机没有可用地址：{host}")
    return addrs


class HttpMcpClient(StreamableEventMixin, LegacySseMixin):
    """MCP 远端 HTTP JSON-RPC 与 SSE 传输客户端。"""

    TERMINATE_TIMEOUT = 2.0

    def __init__(self, config: Mapping[str, Any], *,
                 environ: Mapping[str, str] | None = None,
                 secret_lookup: Callable[[str], str | None] | None = None,
                 max_response_bytes: int = MAX_RESPONSE_BYTES,
                 server_request_handler: Callable[[str, Mapping[str, Any]], Any] | None = None,
                 client_capabilities: Mapping[str, Any] | None = None):
        self._config = dict(config)
        self._server = str(config.get("id") or "mcp")
        self._transport = str(config.get("transport") or "http").strip().lower()
        if self._transport not in ("http", "sse"):
            raise McpConfigError("HttpMcpClient 只接受 http/sse transport")
        require_profile(self._transport, str(config.get("profile") or "full"))
        self._url = str(config.get("url") or "")
        if not self._url:
            raise McpConfigError("HTTP/SSE MCP server 缺少 url")
        self._timeout = float(config.get("timeout") or 30.0)
        headers, secrets = build_http_headers(
            config, environ=environ, secret_lookup=secret_lookup)
        self._extra_headers = headers
        self.secret_values: tuple[str, ...] = secrets
        self._max_response_bytes = max(1024, int(max_response_bytes))
        self._op_lock = threading.RLock()
        self._next_id = 0
        self._initialized = False
        self._init_result: dict | None = None
        self._session_id = ""
        self._protocol_version = ""
        # 旧版 SSE 的 pending 与连接状态；HTTP JSON 路径不使用。
        self._pending_lock = threading.Lock()
        self._legacy_cond = threading.Condition(self._pending_lock)
        self._pending: dict[Any, queue.Queue] = {}
        self._legacy_endpoint = ""
        self._legacy_conn: Any = None
        self._legacy_resp: Any = None
        self._legacy_thread: threading.Thread | None = None
        self._legacy_stop: threading.Event | None = None
        self._legacy_error: Exception | None = None
        self.ignored_server_messages = 0
        self._init_event_state(server_request_handler, client_capabilities)

    @property
    def mode(self) -> str:
        return "remote"

    @property
    def is_remote(self) -> bool:
        return True

    def __enter__(self) -> "HttpMcpClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _healthy_locked(self) -> bool:
        if not self._initialized or self._init_result is None:
            return False
        if self._transport == "sse":
            with self._pending_lock:
                return bool(self._legacy_endpoint and self._legacy_resp is not None
                            and self._legacy_error is None)
        return True

    def initialize(self, *, timeout: float | None = None,
                   cancel: threading.Event | None = None) -> dict:
        with self._op_lock:
            if self._healthy_locked():
                return copy.deepcopy(self._init_result or {})
            if self._transport == "sse":
                self._close_legacy_locked()
            self._initialized = False
            self._init_result = None
            try:
                if self._transport == "sse":
                    self._open_legacy_locked(timeout=timeout, cancel=cancel)
                result = self._rpc_locked(
                    "initialize",
                    {"protocolVersion": PROTOCOL_VERSION,
                     "capabilities": dict(self._client_capabilities),
                     "clientInfo": dict(CLIENT_INFO)},
                    timeout=timeout, cancel=cancel)
                if not isinstance(result, Mapping):
                    raise McpProtocolError("initialize 的 result 不是对象")
                check_pinned_version(self._config, result)
                version = result.get("protocolVersion")
                self._protocol_version = str(version) if isinstance(version, str) else ""
                self._send_notification_locked(
                    "notifications/initialized", timeout=timeout, cancel=cancel)
                self._initialized = True
                self._init_result = dict(result)
                if self._transport == "http":
                    self._start_event_stream_locked()
                return copy.deepcopy(self._init_result)
            except Exception:
                if self._transport == "sse":
                    self._close_legacy_locked()
                self._initialized = False
                self._init_result = None
                raise

    def list_tools(self, *, timeout: float | None = None,
                   cancel: threading.Event | None = None) -> list:
        with self._op_lock:
            if not self._healthy_locked():
                self.initialize(timeout=timeout, cancel=cancel)
            tools: list = []
            cursor: str | None = None
            for _page in range(MAX_LIST_PAGES):
                params = {"cursor": cursor} if cursor else {}
                result = self._rpc_locked(
                    "tools/list", params, timeout=timeout, cancel=cancel)
                if not isinstance(result, Mapping) or not isinstance(result.get("tools"), list):
                    raise McpProtocolError("tools/list 的 result 非法")
                tools.extend(result["tools"])
                if len(tools) > MAX_TOOLS:
                    raise McpProtocolError(f"工具数量超过上限 {MAX_TOOLS}")
                next_cursor = result.get("nextCursor")
                if not next_cursor:
                    return tools
                if not isinstance(next_cursor, str):
                    raise McpProtocolError("tools/list 的 nextCursor 非法")
                cursor = next_cursor
            raise McpProtocolError(f"tools/list 分页超过上限 {MAX_LIST_PAGES}")

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None, *,
                  timeout: float | None = None,
                  cancel: threading.Event | None = None) -> Any:
        if not isinstance(name, str) or not name.strip():
            raise McpProtocolError("工具名必须是非空字符串")
        if arguments is not None and not isinstance(arguments, Mapping):
            raise McpProtocolError("工具参数必须是对象")
        with self._op_lock:
            if not self._healthy_locked():
                self.initialize(timeout=timeout, cancel=cancel)
            return self._rpc_locked(
                "tools/call", {"name": name, "arguments": dict(arguments or {})},
                timeout=timeout, cancel=cancel)

    def close(self) -> None:
        self._stop_event_stream()
        with self._op_lock:
            if self._transport == "sse":
                self._close_legacy_locked()
            elif self._session_id:
                self._delete_session_locked()
            self._initialized = False
            self._init_result = None
            self._session_id = ""
            self._protocol_version = ""
            self._event_stream = None

    def _delete_session_locked(self) -> None:
        """Streamable HTTP 终止会话：尽力发送一次 DELETE，任何失败都不抛出。"""
        session = self._session_id
        if not session:
            return
        headers = {
            "Connection": "close",
            "Mcp-Session-Id": session,
        }
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        headers.update(self._extra_headers)
        limit = min(max(0.001, self._timeout), self.TERMINATE_TIMEOUT)
        conn = resp = timer = None
        try:
            conn, resp, timer = self._open_http(
                "DELETE", self._url, None, headers, limit, None,
                method_label="DELETE")
        except Exception:  # noqa: BLE001 - 终止会话是尽力而为，不阻断本地清理
            return
        finally:
            if timer is not None:
                timer.cancel()
            if resp is not None:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def _send_notification_locked(self, method: str, *,
                                  timeout: float | None = None,
                                  cancel: threading.Event | None = None) -> None:
        target = self._legacy_endpoint if self._transport == "sse" else self._url
        self._post(jsonrpc_notification(method), timeout=timeout, cancel=cancel,
                   expect_response=False, url=target, notification=True)

    def _rpc_locked(self, method: str, params: Mapping[str, Any], *,
                    timeout: float | None = None,
                    cancel: threading.Event | None = None) -> Any:
        if cancel is not None and cancel.is_set():
            raise McpCancelled(f"MCP HTTP 请求已取消（{method}）；未发送")
        with self._pending_lock:
            self._next_id += 1
            request_id = self._next_id
        if self._transport == "sse":
            return self._legacy_rpc_locked(request_id, method, params,
                                           timeout=timeout, cancel=cancel)
        data = self._post(jsonrpc_request(request_id, method, params),
                          timeout=timeout, cancel=cancel, expect_response=True,
                          request_id=request_id)
        if cancel is not None and cancel.is_set():
            raise McpCancelled(f"MCP HTTP 请求已取消（{method}）；未自动重试")
        return self._result_from_message(data, method, request_id)

    def _result_from_message(self, data: Any, method: str, request_id: Any) -> Any:
        if not isinstance(data, Mapping):
            raise McpProtocolError("MCP HTTP 响应不是 JSON 对象")
        if data.get("id") not in (None, request_id):
            raise McpProtocolError("MCP HTTP 响应的 id 与请求不匹配")
        if isinstance(data.get("error"), Mapping):
            error = data["error"]
            message = redact_text(str(error.get("message") or "")[:500],
                                  self.secret_values)
            raise McpRequestError(
                f"MCP 请求失败（{method}）：{message or '未知错误'}",
                rpc_code=error.get("code"), rpc_message=message)
        if "result" in data:
            return data["result"]
        raise McpProtocolError("MCP HTTP 响应缺少 result/error")

    # ---- HTTP 请求/流读取 ----------------------------------------------
    def _open_http(self, method: str, url: str, body: bytes | None,
                   headers: dict[str, str], limit: float,
                   cancel: threading.Event | None, *, method_label: str):
        if cancel is not None and cancel.is_set():
            raise McpCancelled(f"MCP HTTP 请求已取消（{method_label}）；未发送")
        try:
            clean, host, port, _addrs = net._split_checked_url(
                url, trusted_local=True)
            addrs = _resolve_addrs(host, port)
        except ValueError as exc:
            raise McpConfigError("MCP HTTP/SSE url 非法") from exc
        except McpError:
            raise
        parsed = urllib.parse.urlsplit(clean)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        connect_host = net._host_ascii(host)
        deadline = time.monotonic() + max(0.001, float(limit))
        last_exc: Exception | None = None
        for ip in addrs:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpTimeoutError(
                    f"MCP HTTP/SSE 请求超时（{limit:g} 秒）；未自动重试")
            if cancel is not None and cancel.is_set():
                raise McpCancelled(f"MCP HTTP 请求已取消（{method_label}）；未发送")
            conn = None
            timer = None
            try:
                sock_timeout = max(0.01, min(float(limit), remaining))
                if parsed.scheme == "https":
                    conn = net._PinnedHTTPSConnection(
                        connect_host, port, ip, timeout=sock_timeout,
                        context=ssl.create_default_context())
                else:
                    conn = net._PinnedHTTPConnection(
                        connect_host, port, ip, timeout=sock_timeout)
                conn.request(method, target, body=body, headers=headers)
                timer = net._arm_deadline(conn, deadline)
                resp = conn.getresponse()
                return conn, resp, timer
            except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                last_exc = exc
                if timer is not None:
                    timer.cancel()
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                if cancel is not None and cancel.is_set():
                    raise McpCancelled(
                        f"MCP HTTP 请求已取消（{method_label}）；未自动重试") from exc
                if time.monotonic() >= deadline:
                    raise McpTimeoutError(
                        f"MCP HTTP/SSE 请求超时（{limit:g} 秒）；未自动重试") from exc
        if isinstance(last_exc, TimeoutError):
            raise McpTimeoutError(
                f"MCP HTTP/SSE 请求超时（{limit:g} 秒）；未自动重试") from last_exc
        raise McpNetworkError(
            f"MCP HTTP 请求失败：{host}（{type(last_exc).__name__ if last_exc else 'Error'}）"
        ) from last_exc

    def _post(self, payload: Mapping[str, Any], *, timeout: float | None,
              cancel: threading.Event | None, expect_response: bool,
              request_id: Any = None, url: str | None = None,
              notification: bool = False) -> Any:
        if cancel is not None and cancel.is_set():
            raise McpCancelled("MCP HTTP 请求已取消；未发送")
        try:
            body = json.dumps(payload, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise McpProtocolError("MCP HTTP 请求无法序列化") from exc
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Connection": "close",
        }
        headers.update(self._extra_headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        target = url or self._url
        limit = self._timeout if timeout is None else max(0.001, float(timeout))
        deadline = time.monotonic() + limit
        conn = resp = pump = timer = None
        try:
            conn, resp, timer = self._open_http(
                "POST", target, body, headers, limit, cancel,
                method_label=str(payload.get("method") or "request"))
            status = int(getattr(resp, "status", 0) or 0)
            session = resp.getheader("Mcp-Session-Id")
            if isinstance(session, str) and session and len(session) <= 512:
                self._session_id = session
            ctype = str(resp.getheader("Content-Type") or "")
            is_sse = "text/event-stream" in ctype.lower()
            if status < 200 or status >= 300:
                detail = ""
                if not is_sse:
                    try:
                        pump = StreamPump(conn, resp).start()
                        raw = self._read_all(pump, limit=min(4096, self._max_response_bytes),
                                             deadline=deadline, cancel=cancel,
                                             method=str(payload.get("method") or "request"))
                        detail = redact_text(
                            raw.decode("utf-8", errors="replace").strip()[:300],
                            self.secret_values)
                    except Exception:  # noqa: BLE001 - 状态错误优先
                        detail = ""
                raise McpProtocolError(
                    f"MCP HTTP 状态 {status}：{detail or '空响应'}")
            if not expect_response:
                if status in (202, 204):
                    return None
                if is_sse:
                    return None
                pump = StreamPump(conn, resp).start()
                raw = self._read_all(
                    pump, limit=self._max_response_bytes, deadline=deadline,
                    cancel=cancel, method=str(payload.get("method") or "notify"))
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    return None
                try:
                    parsed = json.loads(text)
                except ValueError as exc:
                    raise McpProtocolError(
                        "MCP HTTP 响应不是合法 JSON；未按成功处理") from exc
                if notification and isinstance(parsed, Mapping) \
                        and isinstance(parsed.get("error"), Mapping):
                    error = parsed["error"]
                    raise McpRequestError(
                        "MCP 通知被拒绝",
                        rpc_code=error.get("code"),
                        rpc_message=redact_text(
                            str(error.get("message") or "")[:500],
                            self.secret_values))
                return parsed
            if status == 202:
                raise McpProtocolError("MCP HTTP 请求返回 202 但没有 JSON-RPC 结果")
            if is_sse:
                pump = StreamPump(conn, resp).start()
                return self._read_sse_message(
                    pump, request_id, str(payload.get("method") or "request"),
                    deadline=deadline, cancel=cancel)
            pump = StreamPump(conn, resp).start()
            raw = self._read_all(
                pump, limit=self._max_response_bytes, deadline=deadline,
                cancel=cancel, method=str(payload.get("method") or "request"))
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                raise McpProtocolError("MCP HTTP 响应为空")
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise McpProtocolError(
                    "MCP HTTP 响应不是合法 JSON；未按成功处理") from exc
            return parsed
        finally:
            if timer is not None:
                timer.cancel()
            if pump is not None:
                pump.close()
            else:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:  # noqa: BLE001
                        pass
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass

    def _next_chunk(self, pump: StreamPump, deadline: float,
                    cancel: threading.Event | None, method: str) -> Any:
        while True:
            if cancel is not None and cancel.is_set():
                raise McpCancelled(
                    f"MCP HTTP 流式请求已取消（{method}）；未自动重试")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpTimeoutError(
                    f"MCP 流式请求超时（{method}）；连接已关闭，未自动重试")
            try:
                item = pump.get(timeout=min(remaining, 0.05))
            except queue.Empty:
                continue
            if isinstance(item, BaseException):
                if cancel is not None and cancel.is_set():
                    raise McpCancelled(
                        f"MCP HTTP 流式请求已取消（{method}）；未自动重试") from item
                if isinstance(item, TimeoutError):
                    raise McpTimeoutError(
                        f"MCP 流式请求超时（{method}）；未自动重试") from item
                raise McpNetworkError(
                    f"MCP HTTP 流式读取失败：{type(item).__name__}") from item
            return item

    def _read_all(self, pump: StreamPump, *, limit: int, deadline: float,
                  cancel: threading.Event | None, method: str) -> bytes:
        cap = max(1024, min(self._max_response_bytes, int(limit)))
        chunks: list[bytes] = []
        size = 0
        while True:
            item = self._next_chunk(pump, deadline, cancel, method)
            if item is None:
                break
            chunks.append(item)
            size += len(item)
            if size > cap:
                raise McpProtocolError(
                    f"MCP HTTP 响应超过上限 {cap} 字节")
        raw = b"".join(chunks)
        if len(raw) > cap:
            raise McpProtocolError(
                f"MCP HTTP 响应超过上限 {cap} 字节")
        return raw

    def _read_sse_message(self, pump: StreamPump, request_id: Any, method: str,
                          *, deadline: float,
                          cancel: threading.Event | None) -> Any:
        parser = SseParser(max_event_bytes=self._max_response_bytes)
        total = 0
        while True:
            item = self._next_chunk(pump, deadline, cancel, method)
            if item is None:
                raise McpProtocolError(
                    "MCP SSE 流在收到 JSON-RPC 响应前结束；未自动重试")
            total += len(item)
            if total > self._max_response_bytes:
                raise McpProtocolError(
                    f"MCP SSE 响应超过上限 {self._max_response_bytes} 字节")
            for event in parser.feed(item):
                if str(event.get("event") or "message") != "message":
                    continue
                data = str(event.get("data") or "")
                if not data.strip():
                    continue
                try:
                    message = json.loads(data)
                except ValueError as exc:
                    raise McpProtocolError("MCP SSE 消息不是合法 JSON") from exc
                if not isinstance(message, Mapping):
                    raise McpProtocolError("MCP SSE 消息不是 JSON 对象")
                if "method" in message:
                    # 服务端发来的请求/通知绝不执行；仅计数并忽略。
                    self.ignored_server_messages += 1
                    continue
                if message.get("id") not in (None, request_id):
                    continue
                if "result" in message or isinstance(message.get("error"), Mapping):
                    return message
                raise McpProtocolError("MCP SSE 消息缺少 result/error")
