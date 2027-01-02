# -*- coding: utf-8 -*-
"""HTTP JSON-RPC 版 MCP 客户端（远端固定 full，数据会离开本机）。

只实现可用的 HTTP POST JSON-RPC 基础：

- 不跟随重定向、不自动重试；连接使用 net 的已校验 IP 直连与总时限；
- 记录 ``Mcp-Session-Id`` 并在后续请求携带；``notifications/initialized`` 按通知发送；
- 服务器返回 ``text/event-stream`` 时明确 fail-closed（SSE 传输尚未启用），
  不把 SSE 文本当 JSON 结果，也不假装成功；
- 配置里的 headers 只能是引用（env:/${}/secret:），解析后的值只留在内存并参与脱敏。
"""
from __future__ import annotations

import copy
import json
import socket
import threading
from typing import Any, Callable, Mapping

from core import net
from core.mcp_errors import (McpCancelled, McpConfigError, McpError, McpNetworkError,
                             McpProtocolError, McpRequestError, McpTimeoutError,
                             McpTransportUnavailable)
from core.mcp_profile import build_http_headers, require_profile
from core.mcp_protocol import (CLIENT_INFO, MAX_LIST_PAGES, MAX_RESPONSE_BYTES,
                               MAX_TOOLS, PROTOCOL_VERSION, check_pinned_version,
                               jsonrpc_notification, jsonrpc_request)
from core.mcp_refs import redact_text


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


class HttpMcpClient:
    """MCP Streamable HTTP 的 JSON 响应子集；不启用 SSE。"""

    def __init__(self, config: Mapping[str, Any], *,
                 environ: Mapping[str, str] | None = None,
                 secret_lookup: Callable[[str], str | None] | None = None,
                 max_response_bytes: int = MAX_RESPONSE_BYTES):
        self._config = dict(config)
        self._server = str(config.get("id") or "mcp")
        transport = str(config.get("transport") or "http").strip().lower()
        if transport == "sse":
            raise McpTransportUnavailable(
                "MCP SSE 传输尚未启用（fail-closed）；请改用 http JSON-RPC 或显式停用该 server")
        if transport != "http":
            raise McpConfigError("HttpMcpClient 只接受 http transport")
        require_profile(transport, str(config.get("profile") or "full"))
        self._url = str(config.get("url") or "")
        if not self._url:
            raise McpConfigError("HTTP MCP server 缺少 url")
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

    def initialize(self, *, timeout: float | None = None,
                   cancel: threading.Event | None = None) -> dict:
        with self._op_lock:
            if self._initialized and self._init_result is not None:
                return copy.deepcopy(self._init_result)
            result = self._rpc_locked(
                "initialize",
                {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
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
            return copy.deepcopy(self._init_result)

    def list_tools(self, *, timeout: float | None = None,
                   cancel: threading.Event | None = None) -> list:
        with self._op_lock:
            if not self._initialized:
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
            if not self._initialized:
                self.initialize(timeout=timeout, cancel=cancel)
            return self._rpc_locked(
                "tools/call", {"name": name, "arguments": dict(arguments or {})},
                timeout=timeout, cancel=cancel)

    def close(self) -> None:
        with self._op_lock:
            self._initialized = False
            self._init_result = None
            self._session_id = ""
            self._protocol_version = ""

    def _send_notification_locked(self, method: str, *,
                                  timeout: float | None = None,
                                  cancel: threading.Event | None = None) -> None:
        self._post(jsonrpc_notification(method), timeout=timeout, cancel=cancel,
                   expect_response=False)

    def _rpc_locked(self, method: str, params: Mapping[str, Any], *,
                    timeout: float | None = None,
                    cancel: threading.Event | None = None) -> Any:
        if cancel is not None and cancel.is_set():
            raise McpCancelled(f"MCP HTTP 请求已取消（{method}）；未发送")
        self._next_id += 1
        request_id = self._next_id
        data = self._post(jsonrpc_request(request_id, method, params),
                          timeout=timeout, cancel=cancel, expect_response=True)
        if cancel is not None and cancel.is_set():
            raise McpCancelled(f"MCP HTTP 请求已取消（{method}）；未自动重试")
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

    def _post(self, payload: Mapping[str, Any], *, timeout: float | None,
              cancel: threading.Event | None, expect_response: bool) -> Any:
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
        limit = self._timeout if timeout is None else max(0.001, float(timeout))
        try:
            clean, host, port, _addrs = net._split_checked_url(
                self._url, trusted_local=True)
        except ValueError as exc:
            raise McpConfigError("MCP HTTP url 非法") from exc
        addrs = _resolve_addrs(host, port)
        try:
            status, _reason, resp_headers, raw = net._pinned_exchange(
                "POST", clean, host, port, addrs, limit, headers, body,
                limit=self._max_response_bytes + 1, total_limit=limit)
        except net.HTTPTimeout as exc:
            raise McpTimeoutError(
                f"MCP HTTP 请求超时（{limit:g} 秒）；未自动重试") from exc
        except McpError:
            raise
        except Exception as exc:  # noqa: BLE001 - 连接/TLS/协议层失败统一成网络错误
            raise McpNetworkError(
                f"MCP HTTP 请求失败：{host}（{type(exc).__name__}）") from exc
        session = resp_headers.get("Mcp-Session-Id") if resp_headers is not None else None
        if isinstance(session, str) and session and len(session) <= 512:
            self._session_id = session
        if len(raw) > self._max_response_bytes:
            raise McpProtocolError(
                f"MCP HTTP 响应超过上限 {self._max_response_bytes} 字节")
        if status == 202 and not raw:
            if expect_response:
                raise McpProtocolError("MCP HTTP 请求返回 202 但没有 JSON-RPC 结果")
            return None
        ctype = ""
        if resp_headers is not None:
            ctype = str(resp_headers.get("Content-Type") or "")
        if "text/event-stream" in ctype.lower():
            raise McpTransportUnavailable(
                "MCP server 返回 SSE 流；SSE 传输尚未启用（fail-closed），"
                "未把流内容当结果")
        text = raw.decode("utf-8", errors="replace").strip()
        if status < 200 or status >= 300:
            detail = redact_text(text[:300], self.secret_values)
            raise McpProtocolError(f"MCP HTTP 状态 {status}：{detail or '空响应'}")
        if not text:
            if expect_response:
                raise McpProtocolError("MCP HTTP 响应为空")
            return None
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise McpProtocolError("MCP HTTP 响应不是合法 JSON；未按成功处理") from exc
        if not expect_response:
            if isinstance(parsed, Mapping) and isinstance(parsed.get("error"), Mapping):
                error = parsed["error"]
                raise McpRequestError(
                    "MCP 通知被拒绝",
                    rpc_code=error.get("code"),
                    rpc_message=redact_text(str(error.get("message") or "")[:500],
                                            self.secret_values))
            return None
        return parsed
