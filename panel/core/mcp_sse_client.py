# -*- coding: utf-8 -*-
"""旧版 HTTP+SSE（GET 事件流 + endpoint 事件）的客户端混入。

只负责握手、事件分发、pending 等待和清理；配置 URL 校验、HTTP 请求、
JSON-RPC 结果映射由 ``HttpMcpClient`` 提供。服务端发来的 method 永不执行。
"""
from __future__ import annotations

import json
import queue
import threading
import time
import urllib.parse
from typing import Any, Mapping

from core.mcp_errors import (McpCancelled, McpError, McpNetworkError, McpProtocolError,
                             McpRequestError, McpTimeoutError)
from core.mcp_protocol import jsonrpc_notification, jsonrpc_request
from core.mcp_refs import redact_text
from core.mcp_sse import SseParser, set_stream_timeout, shutdown_stream


class LegacySseMixin:
    """供 ``HttpMcpClient`` 继承的旧版 SSE 状态机。"""

    def _open_legacy_locked(self, *, timeout: float | None = None,
                            cancel: threading.Event | None = None) -> None:
        if cancel is not None and cancel.is_set():
            raise McpCancelled("MCP SSE 请求已取消；未建立事件流")
        limit = self._timeout if timeout is None else max(0.001, float(timeout))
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
        conn, resp, timer = self._open_http(
            "GET", self._url, None, headers, limit, cancel, method_label="initialize")
        timer.cancel()
        set_stream_timeout(conn, resp, None)
        stop = threading.Event()
        thread = None
        try:
            status = int(getattr(resp, "status", 0) or 0)
            if status < 200 or status >= 300:
                raise McpProtocolError(f"MCP SSE 握手返回 HTTP 状态 {status}")
            ctype = str(resp.getheader("Content-Type") or "").lower()
            if "text/event-stream" not in ctype:
                raise McpProtocolError("MCP SSE 握手响应不是 text/event-stream")
            session = resp.getheader("Mcp-Session-Id")
            if isinstance(session, str) and session and len(session) <= 512:
                self._session_id = session
            with self._pending_lock:
                self._legacy_endpoint = ""
                self._legacy_error = None
                self._legacy_conn = conn
                self._legacy_resp = resp
                self._legacy_stop = stop
            thread = threading.Thread(
                target=self._legacy_reader_loop, args=(conn, resp, stop),
                name=f"mcp-{self._server}-sse", daemon=True)
            self._legacy_thread = thread
            thread.start()
            deadline = time.monotonic() + limit
            while True:
                if cancel is not None and cancel.is_set():
                    raise McpCancelled("MCP SSE 握手已取消")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise McpTimeoutError(
                        f"MCP SSE endpoint 事件超时（{limit:g} 秒）；未自动重试")
                with self._pending_lock:
                    endpoint = self._legacy_endpoint
                    error = self._legacy_error
                    self._legacy_cond.wait(timeout=min(0.05, remaining))
                if error is not None:
                    raise error
                if endpoint:
                    break
        except Exception:
            stop.set()
            shutdown_stream(conn, resp)
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2.0)
            if thread is None or not thread.is_alive():
                for item in (resp, conn):
                    try:
                        item.close()
                    except Exception:  # noqa: BLE001
                        pass
            with self._pending_lock:
                self._legacy_conn = None
                self._legacy_resp = None
                self._legacy_thread = None
                self._legacy_stop = None
                self._legacy_endpoint = ""
            raise
        finally:
            timer.cancel()

    def _validate_endpoint(self, raw: str) -> str:
        text = str(raw or "").strip()
        if not text or len(text) > 2048 or any(ord(ch) < 32 or ch.isspace() for ch in text):
            raise McpProtocolError("MCP SSE endpoint 事件为空或非法")
        absolute = urllib.parse.urljoin(self._url, text)
        target = urllib.parse.urlsplit(absolute)
        base = urllib.parse.urlsplit(self._url)
        if target.scheme not in ("http", "https") or target.username or target.password:
            raise McpProtocolError("MCP SSE endpoint 只能是同源 http/https URL")
        if target.scheme != base.scheme or target.hostname != base.hostname \
                or target.port != base.port or target.fragment:
            raise McpProtocolError("MCP SSE endpoint 与配置 URL 不同源，已拒绝")
        return absolute

    def _handle_legacy_endpoint(self, data: str) -> None:
        endpoint = self._validate_endpoint(data)
        with self._pending_lock:
            if self._legacy_endpoint and self._legacy_endpoint != endpoint:
                raise McpProtocolError("MCP SSE 重复声明了不同的 endpoint")
            self._legacy_endpoint = endpoint
            self._legacy_cond.notify_all()

    def _handle_legacy_message(self, data: str) -> None:
        try:
            message = json.loads(data)
        except ValueError as exc:
            raise McpProtocolError("MCP SSE 消息不是合法 JSON") from exc
        if not isinstance(message, Mapping):
            raise McpProtocolError("MCP SSE 消息不是 JSON 对象")
        if "method" in message:
            # server→client 请求/通知默认不启用：不执行，也不把它当本地指令。
            self.ignored_server_messages += 1
            return
        request_id = message.get("id")
        if request_id is not None and not isinstance(request_id, (str, int, float)):
            raise McpProtocolError("MCP SSE 响应 id 非法")
        with self._pending_lock:
            waiter = self._pending.get(request_id)
        if waiter is not None:
            try:
                waiter.put_nowait(dict(message))
            except queue.Full:
                pass
        elif request_id is None and isinstance(message.get("error"), Mapping):
            error = message["error"]
            raise McpRequestError(
                "MCP SSE 协议错误",
                rpc_code=error.get("code"),
                rpc_message=redact_text(str(error.get("message") or "")[:500],
                                        self.secret_values))

    def _legacy_reader_loop(self, conn: Any, resp: Any, stop: threading.Event) -> None:
        parser = SseParser(max_event_bytes=self._max_response_bytes)
        read = getattr(resp, "read1", None) or resp.read
        try:
            while not stop.is_set():
                try:
                    chunk = read(8192)
                except TimeoutError:
                    continue
                if not chunk:
                    if not stop.is_set():
                        self._fail_legacy(McpNetworkError(
                            "MCP SSE 连接已断开；未自动重连"))
                    return
                for event in parser.feed(bytes(chunk)):
                    if stop.is_set():
                        return
                    if event.get("event") == "endpoint":
                        self._handle_legacy_endpoint(str(event.get("data") or ""))
                    else:
                        self._handle_legacy_message(str(event.get("data") or ""))
        except Exception as exc:  # noqa: BLE001 - 读线程异常必须转给调用方
            if not stop.is_set():
                detail = redact_text(str(exc)[:200], self.secret_values)
                error = exc if isinstance(exc, McpError) else McpNetworkError(
                    f"MCP SSE 读取失败：{type(exc).__name__}: {detail}")
                self._fail_legacy(error)
                shutdown_stream(conn, resp)

    def _fail_legacy(self, exc: Exception) -> None:
        with self._pending_lock:
            self._legacy_error = exc
            waiters = list(self._pending.values())
            self._pending.clear()
            self._legacy_cond.notify_all()
        for waiter in waiters:
            try:
                waiter.put_nowait(exc)
            except queue.Full:
                pass

    def _close_legacy_locked(self) -> None:
        with self._pending_lock:
            conn = self._legacy_conn
            resp = self._legacy_resp
            thread = self._legacy_thread
            stop = self._legacy_stop
            self._legacy_conn = None
            self._legacy_resp = None
            self._legacy_thread = None
            self._legacy_stop = None
            self._legacy_endpoint = ""
        if stop is not None:
            stop.set()
        if conn is not None:
            shutdown_stream(conn, resp)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if thread is not None and thread.is_alive():
            return
        for item in (resp, conn):
            if item is not None:
                try:
                    item.close()
                except Exception:  # noqa: BLE001
                    pass
        with self._pending_lock:
            self._legacy_error = None

    def _notify_cancel_legacy(self, request_id: Any, reason: str) -> None:
        target = self._legacy_endpoint
        if not target:
            return
        try:
            self._post(
                jsonrpc_notification("notifications/cancelled",
                                     {"requestId": request_id, "reason": reason}),
                timeout=min(0.5, self._timeout), cancel=None, expect_response=False,
                url=target, notification=True)
        except Exception:  # noqa: BLE001 - 取消通知是尽力而为
            pass

    def _abort_legacy_locked(self, exc: Exception, request_id: Any, reason: str) -> None:
        self._notify_cancel_legacy(request_id, reason)
        self._close_legacy_locked()
        self._initialized = False
        self._init_result = None
        self._fail_legacy(exc)

    def _legacy_rpc_locked(self, request_id: Any, method: str,
                           params: Mapping[str, Any], *,
                           timeout: float | None = None,
                           cancel: threading.Event | None = None) -> Any:
        with self._pending_lock:
            waiter: queue.Queue = queue.Queue(maxsize=1)
            self._pending[request_id] = waiter
            endpoint = self._legacy_endpoint
        try:
            immediate = self._post(
                jsonrpc_request(request_id, method, params), timeout=timeout,
                cancel=cancel, expect_response=False, request_id=request_id,
                url=endpoint, notification=False)
            if immediate is not None:
                return self._result_from_message(immediate, method, request_id)
            limit = self._timeout if timeout is None else max(0.001, float(timeout))
            deadline = time.monotonic() + limit
            while True:
                if cancel is not None and cancel.is_set():
                    exc = McpCancelled(
                        f"MCP SSE 请求已取消（{method}）；未自动重试")
                    self._abort_legacy_locked(exc, request_id, "cancelled")
                    raise exc
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    exc = McpTimeoutError(
                        f"MCP SSE 请求超时（{method}，{limit:g} 秒）；"
                        "连接已关闭，未自动重试")
                    self._abort_legacy_locked(exc, request_id, "timeout")
                    raise exc
                try:
                    item = waiter.get(timeout=min(remaining, 0.05))
                except queue.Empty:
                    continue
                if isinstance(item, BaseException):
                    raise item
                return self._result_from_message(item, method, request_id)
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
