# -*- coding: utf-8 -*-
"""Streamable HTTP 独立 GET 事件流：服务端消息监听与 Last-Event-ID 续传。

GET 流只接收服务端发起的 JSON-RPC 通知/请求，不执行服务端指定的本地逻辑。
没有注册处理器时，服务端请求返回 -32601；默认初始化 capabilities 为空，不主动
声明 sampling/roots/elicitation 能力。断线后按退避重连并携带最后事件 ID；
405/其他 4xx 或非 SSE 200 响应视为服务端不支持独立流，停止重连。
"""
from __future__ import annotations

import json
import threading
from typing import Any, Callable, Mapping

from core.mcp_errors import McpError, McpProtocolError
from core.mcp_protocol import jsonrpc_error, jsonrpc_result
from core.mcp_sse import SseParser, set_stream_timeout, shutdown_stream


class HttpEventStream:
    """独立 GET SSE 流的守护线程；只负责连接、解析和重连。"""

    DEFAULT_RETRY = 1.0
    MIN_RETRY = 0.05
    MAX_RETRY = 30.0
    CONNECT_TIMEOUT = 5.0

    def __init__(self, *, server: str, url: str, timeout: float, open_http,
                 headers_for: Callable[[str], dict[str, str]],
                 max_response_bytes: int,
                 on_message: Callable[[Mapping[str, Any]], None]):
        self._server = server
        self._url = url
        self._timeout = max(0.001, float(timeout))
        self._open_http = open_http
        self._headers_for = headers_for
        self._max = max(1024, int(max_response_bytes))
        self._on_message = on_message
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._conn: Any = None
        self._resp: Any = None
        self._retry_hint: float | None = None
        self.last_event_id = ""
        self.last_error = ""
        self.supported: bool | None = None
        self.connections = 0
        self.reconnects = 0
        self.events_received = 0

    @property
    def alive(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> None:
        with self._lock:
            if self.alive:
                return
            self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._loop, name=f"mcp-{self._server}-events", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            conn, resp = self._conn, self._resp
            thread = self._thread
        if conn is not None or resp is not None:
            try:
                shutdown_stream(conn, resp)
            except Exception:  # noqa: BLE001 - 关闭路径尽力清理
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _wait(self, seconds: float) -> None:
        self._stop.wait(max(0.0, float(seconds)))

    @staticmethod
    def _close_connection(conn: Any, resp: Any) -> None:
        for item in (resp, conn):
            if item is not None:
                try:
                    item.close()
                except Exception:  # noqa: BLE001
                    pass

    def _loop(self) -> None:
        retry = self.DEFAULT_RETRY
        while not self._stop.is_set():
            headers = self._headers_for(self.last_event_id)
            conn = resp = timer = None
            got_event = False
            try:
                conn, resp, timer = self._open_http(
                    "GET", self._url, None, headers,
                    min(self._timeout, self.CONNECT_TIMEOUT), self._stop,
                    method_label="事件流")
                timer.cancel()
                timer = None
                set_stream_timeout(conn, resp, None)
                status = int(getattr(resp, "status", 0) or 0)
                if status == 405 or 400 <= status < 500:
                    self.supported = False
                    return
                if status < 200 or status >= 300:
                    raise McpProtocolError(f"MCP 事件流握手返回 HTTP 状态 {status}")
                ctype = str(resp.getheader("Content-Type") or "").lower()
                if "text/event-stream" not in ctype:
                    self.supported = False
                    return
                self.supported = True
                self.connections += 1
                self.last_error = ""
                with self._lock:
                    self._conn, self._resp = conn, resp
                parser = SseParser(max_event_bytes=self._max)
                read = getattr(resp, "read1", None) or resp.read
                while not self._stop.is_set():
                    try:
                        chunk = read(8192)
                    except TimeoutError:
                        continue
                    if not chunk:
                        break
                    for event in parser.feed(bytes(chunk)):
                        if self._stop.is_set():
                            break
                        event_id = event.get("id")
                        if isinstance(event_id, str) and event_id:
                            self.last_event_id = event_id
                        hint = event.get("retry")
                        if isinstance(hint, int):
                            self._retry_hint = max(
                                self.MIN_RETRY, min(self.MAX_RETRY, hint / 1000.0))
                        data = str(event.get("data") or "")
                        if not data.strip():
                            continue
                        self.events_received += 1
                        got_event = True
                        try:
                            message = json.loads(data)
                        except ValueError:
                            continue
                        if not isinstance(message, Mapping):
                            continue
                        try:
                            self._on_message(message)
                        except Exception:  # noqa: BLE001 - 单条消息失败不杀监听流
                            continue
                if self._stop.is_set():
                    return
                retry = self._retry_hint if self._retry_hint is not None else (
                    self.DEFAULT_RETRY if got_event else min(retry * 2, self.MAX_RETRY))
                self.reconnects += 1
                self._wait(retry)
            except Exception as exc:  # noqa: BLE001 - 网络/协议错误统一重连
                if self._stop.is_set():
                    return
                self.last_error = type(exc).__name__
                retry = self._retry_hint if self._retry_hint is not None else min(
                    retry * 2, self.MAX_RETRY)
                self.reconnects += 1
                self._wait(retry)
            finally:
                if timer is not None:
                    timer.cancel()
                with self._lock:
                    self._conn = None
                    self._resp = None
                self._close_connection(conn, resp)


class StreamableEventMixin:
    """供 ``HttpMcpClient`` 使用的独立 GET 流状态与消息处理。"""

    def _init_event_state(self, handler: Callable[[str, Mapping[str, Any]], Any] | None,
                          capabilities: Mapping[str, Any] | None) -> None:
        self._server_request_handler = handler
        self._client_capabilities = dict(capabilities or {})
        self._event_stream: HttpEventStream | None = None
        self.server_notifications = 0
        self.server_responses_sent = 0
        self.tools_list_changed = False

    @property
    def last_event_id(self) -> str:
        stream = self._event_stream
        return stream.last_event_id if stream is not None else ""

    def _start_event_stream_locked(self) -> None:
        if self._transport != "http":
            return
        stream = self._event_stream
        if stream is not None and stream.alive:
            return
        stream = HttpEventStream(
            server=self._server, url=self._url, timeout=self._timeout,
            open_http=self._open_http, headers_for=self._event_headers,
            max_response_bytes=self._max_response_bytes,
            on_message=self._handle_event_message)
        self._event_stream = stream
        stream.start()

    def _stop_event_stream(self) -> None:
        stream = self._event_stream
        if stream is not None:
            stream.stop()

    def _event_headers(self, last_event_id: str) -> dict[str, str]:
        headers = {
            "Accept": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "close",
        }
        headers.update(self._extra_headers)
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        return headers

    def _handle_event_message(self, message: Mapping[str, Any]) -> None:
        if "method" in message:
            method = str(message.get("method") or "")
            request_id = message.get("id")
            if request_id is None:
                self.server_notifications += 1
                if method == "notifications/tools/list_changed":
                    self.tools_list_changed = True
                return
            self._answer_server_request(request_id, method, message.get("params"))
            return
        self.ignored_server_messages += 1

    def _answer_server_request(self, request_id: Any, method: str,
                               params: Any) -> None:
        handler = self._server_request_handler
        if handler is None:
            self.ignored_server_messages += 1
            response = jsonrpc_error(
                request_id, -32601, "MCP server-initiated requests are disabled")
        else:
            try:
                result = handler(method, dict(params) if isinstance(params, Mapping) else {})
                response = jsonrpc_result(request_id, result)
            except McpError as exc:
                response = jsonrpc_error(request_id, -32603, str(exc)[:500])
            except Exception as exc:  # noqa: BLE001 - 处理器失败不杀监听流
                response = jsonrpc_error(
                    request_id, -32603,
                    "Server request handler failed: " + type(exc).__name__)
        try:
            self._post(response, timeout=min(max(0.001, self._timeout), 5.0),
                       cancel=None, expect_response=False)
            self.server_responses_sent += 1
        except Exception:  # noqa: BLE001 - 响应失败不杀监听流
            pass
