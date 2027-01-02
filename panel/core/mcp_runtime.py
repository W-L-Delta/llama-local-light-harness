# -*- coding: utf-8 -*-
"""MCP 运行时门面：发现工具、调用工具、每 server 并发门、审计与结果映射。

供主代理接线的最小 API：

- ``McpRegistry``：配置持久化 / 增删改查 / 启停 / 工具缓存与变化检测；
- ``McpRuntime.discover(server_id)``：按需初始化并 ``tools/list``，归一化后写缓存；
- ``McpRuntime.call_tool(server_id, tool, arguments, permission=...)``：按需初始化、
  校验缓存清单与权限、调用 ``tools/call``，返回统一 dict：
  ``ok / output / error / hint / meta``（外加 ``tool`` 函数名）；
- ``McpRuntime.catalog_records()``：把缓存工具导出为工具面/目录可消费的记录，
  不启动 server、不自动注入任何卡片。

每次调用前先取得每 server 并发门（默认本地上限 1；可注入未来 ResourceGovernor
适配器）。失败不自动重试；审计摘要只记录 server/工具/档案/耗时/输出大小等，
不记录参数值、凭据值或参数摘要。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from core import auditlog
from core.mcp_client import StdioMcpClient
from core.mcp_errors import (McpCancelled, McpConcurrencyError, McpConfigError,
                             McpDisabled, McpError, McpNetworkError, McpNotFound,
                             McpPermissionError, McpProcessError, McpProfileError,
                             McpProtocolError, McpRequestError, McpTimeoutError,
                             McpToolNotListed, McpTransportUnavailable, McpVersionError)
from core.mcp_http import HttpMcpClient
from core.mcp_profile import (McpSandbox, is_remote_transport, local_remote,
                              profile_support, require_profile)
from core.mcp_protocol import DEFAULT_OUTPUT_CHARS, normalize_call_result, normalize_tools
from core.mcp_refs import redact_text
from core.mcp_registry import McpRegistry
from core.tool_surface import PERM_RANK, TOOL_LEVELS, normalize_permission


class GateLease(Protocol):
    def release(self) -> None:
        ...


class ConcurrencyGate(Protocol):
    def acquire(self, server_id: str, *, timeout: float,
                cancel: threading.Event | None = None) -> GateLease:
        ...


class _LocalLease:
    def __init__(self, semaphore: threading.BoundedSemaphore):
        self._semaphore = semaphore
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._semaphore.release()


class LocalConcurrencyGate:
    """每 server 的本地信号量（默认 1）；ResourceGovernor 未就绪时的安全替代。"""

    def __init__(self, per_server: int = 1):
        self._limit = max(1, int(per_server))
        self._lock = threading.Lock()
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}

    def _semaphore(self, server_id: str) -> threading.BoundedSemaphore:
        with self._lock:
            return self._semaphores.setdefault(
                str(server_id), threading.BoundedSemaphore(self._limit))

    def acquire(self, server_id: str, *, timeout: float,
                cancel: threading.Event | None = None) -> _LocalLease:
        semaphore = self._semaphore(server_id)
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            if cancel is not None and cancel.is_set():
                raise McpCancelled("等待 MCP server 并发槽位时已取消")
            if semaphore.acquire(blocking=False):
                return _LocalLease(semaphore)
            if time.monotonic() >= deadline:
                raise McpConcurrencyError(
                    f"MCP server {server_id} 正忙（并发上限 {self._limit}），等待超时")
            time.sleep(0.01)


class _GovernorLease:
    def __init__(self, governor: Any, lease: Any):
        self._governor = governor
        self._lease = lease
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._governor.release(self._lease)


class _NoopLease:
    """外层执行器已持有同池租约时的占位释放句柄（不重复取同一池）。"""

    def release(self) -> None:
        pass


class ResourceGovernorGate:
    """把 ``core.resource_governor.ResourceGovernor`` 适配成 MCP 并发门。

    使用 ``acquire("mcp:<serverId>", ...)/release(lease)``；排队取消只在进入
    排队前检查一次（底层 acquire 为阻塞调用）。未注入时运行时默认用
    ``LocalConcurrencyGate``，不强制依赖该模块。
    """

    def __init__(self, governor: Any, *, priority: Any = "turn"):
        self._governor = governor
        self._priority = priority

    def acquire(self, server_id: str, *, timeout: float,
                cancel: threading.Event | None = None) -> _GovernorLease:
        if cancel is not None and cancel.is_set():
            raise McpCancelled("等待 MCP server 资源槽位时已取消")
        try:
            from core.resource_governor import mcp_pool
            from core import resource_runtime
        except Exception as exc:  # noqa: BLE001 - 模块缺失时退回本地门由调用方选择
            raise McpConcurrencyError(
                "ResourceGovernor 模块不可用；请注入 LocalConcurrencyGate") from exc
        pool_name = mcp_pool(server_id)
        if resource_runtime.holds_bucket(pool_name):
            return _NoopLease()
        try:
            lease = self._governor.acquire(
                pool_name, units=1, priority=self._priority,
                timeout_ms=max(1, int(float(timeout) * 1000)))
        except Exception as exc:  # noqa: BLE001 - 统一映射为 MCP 错误类型
            code = str(getattr(exc, "code", "") or "")
            if code == "cancelled":
                raise McpCancelled("等待 ResourceGovernor 的 MCP 槽位时已取消") from exc
            if code in ("timeout", "busy"):
                raise McpConcurrencyError(
                    f"MCP server {server_id} 在 ResourceGovernor 排队失败（{code}）") from exc
            raise McpConcurrencyError(
                f"ResourceGovernor 拒绝了 MCP server {server_id}"
                f"（{type(exc).__name__}）") from exc
        return _GovernorLease(self._governor, lease)


def _connection_fingerprint(config: Mapping[str, Any]) -> str:
    keys = ("id", "transport", "command", "args", "env", "url", "headers",
            "profile", "pinned_version", "workspace_roots", "idle_timeout_s")
    payload = {key: config.get(key) for key in keys}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class McpRuntime:
    """注册表 + 按需客户端 + 并发门 + 审计的最小 MCP 运行时。"""

    def __init__(self, registry: McpRegistry, *, sandbox: McpSandbox | None = None,
                 gate: ConcurrencyGate | None = None,
                 environ: Mapping[str, str] | None = None,
                 secret_lookup: Callable[[str], str | None] | None = None,
                 on_stderr: Callable[[str], None] | None = None,
                 audit_file: str | Path | None = None,
                 max_output_chars: int = DEFAULT_OUTPUT_CHARS,
                 server_request_handler: Callable[[str, Mapping[str, Any]], Any] | None = None,
                 client_capabilities: Mapping[str, Any] | None = None):
        self.registry = registry
        self._sandbox = sandbox
        self._gate: ConcurrencyGate = gate if gate is not None else LocalConcurrencyGate(1)
        self._environ = environ
        self._secret_lookup = secret_lookup
        self._on_stderr = on_stderr
        self._audit_file = (Path(audit_file) if audit_file is not None
                            else Path(registry.data_dir) / "mcp-audit.log")
        self._max_output_chars = max(1, int(max_output_chars))
        self._clients: dict[str, tuple[str, Any]] = {}
        self._clients_lock = threading.RLock()
        self._server_request_handler = server_request_handler
        self._client_capabilities = dict(client_capabilities or {})

    # ---- 配置/状态入口 --------------------------------------------------
    def add(self, raw: Mapping[str, Any]) -> dict:
        return self.registry.add(raw)

    def update(self, server_id: str, patch: Mapping[str, Any]) -> dict:
        config = self.registry.update(server_id, patch)
        self._drop_client(server_id)
        return config

    def set_enabled(self, server_id: str, enabled: bool) -> dict:
        config = self.registry.set_enabled(server_id, enabled)
        if not enabled:
            self._drop_client(server_id)
        return config

    def remove(self, server_id: str) -> dict:
        item = self.registry.remove(server_id)
        self._drop_client(server_id)
        return item

    def profile_status(self, server_id: str) -> dict:
        config = self.registry.require(server_id)
        return profile_support(config["transport"], config["profile"], self._sandbox)

    def close(self, server_id: str | None = None) -> None:
        if server_id is None:
            with self._clients_lock:
                ids = list(self._clients)
            for key in ids:
                self._drop_client(key)
            return
        self._drop_client(server_id)

    close_all = close

    # ---- 工具缓存导出 ---------------------------------------------------
    def catalog_records(self, *, include_disabled: bool = False) -> list[dict]:
        """把缓存工具导出为目录/工具面记录；不连接 server，不注入卡片。"""
        out: list[dict] = []
        for config in self.registry.list_servers():
            if not config.get("enabled") and not include_disabled:
                continue
            for tool in config.get("tools") or []:
                out.append(self.surface_record(tool))
        return out

    @staticmethod
    def surface_record(tool: Mapping[str, Any]) -> dict:
        """归一化工具 → 工具面记录（name 用模型可用的限定名，level 用所需权限）。"""
        schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), Mapping) else {}
        level = str(tool.get("required_level") or "off")
        return {
            "name": str(tool.get("model_name") or tool.get("name") or ""),
            "description": str(tool.get("description") or ""),
            "inputSchema": schema,
            "parameters": schema,
            "annotations": dict(tool.get("annotations") or {}),
            "source": "mcp",
            "level": level,
            "required_level": level,
            "profile": str(tool.get("profile") or ""),
            "server": str(tool.get("server") or ""),
            "local_remote": str(tool.get("local_remote") or ""),
            "is_remote": bool(tool.get("is_remote")),
            "tool_id": str(tool.get("tool_id") or ""),
            "mcp_name": str(tool.get("name") or ""),
            "model_name": str(tool.get("model_name") or ""),
            "exclusive_group": str(tool.get("exclusive_group") or ""),
            "overlaps": [dict(item) for item in (tool.get("overlaps") or [])
                         if isinstance(item, Mapping)],
            "relation_errors": list(tool.get("relation_errors") or []),
            "parallel": "serial",
            "meta": False,
            "untrusted": True,
        }

    # ---- 发现 -----------------------------------------------------------
    def discover(self, server_id: str, *, timeout: float | None = None,
                 cancel: threading.Event | None = None) -> dict:
        config = self.registry.require(server_id)
        if not config.get("enabled"):
            self._drop_client(server_id)
            raise McpDisabled(f"MCP server 已停用：{server_id}")
        try:
            support = require_profile(config["transport"], config["profile"], self._sandbox)
        except McpError:
            self._drop_client(server_id)
            raise
        limit = self._timeout(config, timeout)
        lease = self._gate.acquire(server_id, timeout=limit, cancel=cancel)
        try:
            client = self._get_client(config)
            client.initialize(timeout=limit, cancel=cancel)
            raw_tools = client.list_tools(timeout=limit, cancel=cancel)
            records, rejected = normalize_tools(
                raw_tools, server=config["id"], transport=config["transport"],
                profile=config["profile"], overrides=config.get("tool_overrides"))
            change = self.registry.set_tools(server_id, records)
            return {
                "server": config["id"],
                "profile": config["profile"],
                "local_remote": local_remote(config["transport"]),
                "is_remote": is_remote_transport(config["transport"]),
                "profile_mode": support["mode"],
                "tools": records,
                "rejected": rejected,
                "relation_errors": [error for record in records
                                    for error in (record.get("relation_errors") or [])],
                "change": change,
            }
        except Exception:
            self._drop_client(server_id)
            raise
        finally:
            lease.release()

    def rediscover_tools(self, server_id: str, *, timeout: float | None = None,
                         cancel: threading.Event | None = None) -> dict:
        return self.discover(server_id, timeout=timeout, cancel=cancel)

    # ---- 调用 -----------------------------------------------------------
    def call_tool(self, server_id: str, tool: str, arguments: Mapping[str, Any] | None = None,
                  *, timeout: float | None = None, cancel: threading.Event | None = None,
                  permission: str | None = None, approval: str | None = None) -> dict:
        """调用 MCP 工具并返回统一结果 dict；可预期失败也返回 ``ok=False``。"""
        started = time.monotonic()
        config: dict | None = None
        record: dict | None = None
        secrets: tuple[str, ...] = ()
        arg_count = 0
        arg_bytes = -1
        try:
            config = self.registry.require(server_id)
            if not config.get("enabled"):
                self._drop_client(server_id)
                raise McpDisabled(f"MCP server 已停用：{server_id}")
            if arguments is not None and not isinstance(arguments, Mapping):
                raise McpProtocolError("MCP 工具参数必须是对象")
            args = dict(arguments or {})
            arg_count = len(args)
            try:
                arg_bytes = len(json.dumps(args, ensure_ascii=False, default=str)
                                .encode("utf-8"))
            except Exception:  # noqa: BLE001 - 只记录大小，不影响调用
                arg_bytes = -1
            try:
                require_profile(config["transport"], config["profile"], self._sandbox)
            except McpError:
                self._drop_client(server_id)
                raise
            record = self._find_tool(config, tool)
            if record is None:
                raise McpToolNotListed(
                    f"工具不在已发现的缓存清单里：{tool}（server={server_id}）")
            required = str(record.get("required_level") or "off")
            if required not in TOOL_LEVELS:
                raise McpProfileError(
                    f"工具 {tool} 的所需权限为 off（档案/标注非法或无法满足），已拒绝调用")
            if permission is not None:
                granted = normalize_permission(permission, "off")
                if granted not in PERM_RANK or PERM_RANK[granted] < PERM_RANK[required]:
                    raise McpPermissionError(
                        f"权限不足：{tool} 需要 {required}，当前有效权限 {granted}")
            limit = self._timeout(config, timeout)
            lease = self._gate.acquire(server_id, timeout=limit, cancel=cancel)
            try:
                client = self._get_client(config)
                secrets = tuple(getattr(client, "secret_values", ()) or ())
                client.initialize(timeout=limit, cancel=cancel)
                raw = client.call_tool(record["name"], args, timeout=limit, cancel=cancel)
            finally:
                lease.release()
            result = normalize_call_result(
                raw, server=server_id, tool=record["name"],
                transport=config["transport"], profile=config["profile"],
                required=required, tool_id=str(record.get("tool_id") or ""),
                max_output_chars=self._max_output_chars, secrets=secrets)
            result["tool"] = str(record.get("model_name") or record.get("name") or tool)
            result["meta"].update({
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "arg_count": arg_count,
                "arg_bytes": arg_bytes,
            })
            result["meta"]["audit"] = self._audit_call(
                config=config, tool_name=record["name"], ok=bool(result.get("ok")),
                error_kind="" if result.get("ok") else "mcp_tool_error",
                elapsed_ms=result["meta"]["elapsed_ms"],
                output_chars=len(str(result.get("output") or "")),
                images=len(result["meta"].get("images") or []),
                truncated=bool(result["meta"].get("truncated")),
                arg_count=arg_count, arg_bytes=arg_bytes, approval=approval,
                secrets=secrets)
            return result
        except Exception as exc:  # noqa: BLE001 - 工具面必须得到 ok=False 的稳定结果
            elapsed_ms = int((time.monotonic() - started) * 1000)
            if config is not None:
                secrets = secrets or self._cached_secrets(server_id)
                error_kind = exc.code if isinstance(exc, McpError) else "mcp_internal_error"
                message = redact_text(f"{type(exc).__name__}: {exc}"
                                      if not isinstance(exc, McpError) else str(exc),
                                      secrets)
                message = message[:4000]
                hint = self._hint_for(exc)
                audit = self._audit_call(
                    config=config, tool_name=str(tool), ok=False, error_kind=error_kind,
                    elapsed_ms=elapsed_ms, output_chars=0, images=0, truncated=False,
                    arg_count=arg_count, arg_bytes=arg_bytes, approval=approval,
                    secrets=secrets)
                profile = str(config.get("profile") or "")
                remote = is_remote_transport(config.get("transport"))
                local_remote_label = local_remote(config.get("transport"))
            else:
                error_kind = exc.code if isinstance(exc, McpError) else "mcp_internal_error"
                message = redact_text(
                    f"{type(exc).__name__}: {exc}"
                    if not isinstance(exc, McpError) else str(exc), secrets)[:4000]
                hint = self._hint_for(exc)
                audit = None
                profile = ""
                remote = False
                local_remote_label = ""
            meta = {
                "source": "mcp", "role": "tool", "untrusted": True,
                "server": str(server_id), "tool": str(tool),
                "tool_id": str((record or {}).get("tool_id") or ""),
                "profile": profile,
                "required_level": str((record or {}).get("required_level") or ""),
                "local_remote": local_remote_label, "is_remote": bool(remote),
                "error_kind": error_kind, "elapsed_ms": elapsed_ms,
                "truncated": False, "images": [], "arg_count": arg_count,
                "arg_bytes": arg_bytes,
            }
            if audit is not None:
                meta["audit"] = audit
            return {
                "ok": False, "tool": str((record or {}).get("model_name") or tool),
                "output": "", "error": message, "hint": hint, "meta": meta,
            }

    # ---- 内部 -----------------------------------------------------------
    @staticmethod
    def _find_tool(config: Mapping[str, Any], name: Any) -> dict | None:
        wanted = str(name or "")
        for record in config.get("tools") or []:
            if not isinstance(record, Mapping):
                continue
            if wanted in {str(record.get("name") or ""),
                          str(record.get("model_name") or ""),
                          str(record.get("tool_id") or "")}:
                return dict(record)
        return None

    @staticmethod
    def _timeout(config: Mapping[str, Any], override: float | None) -> float:
        raw = config.get("timeout") if override is None else override
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = 30.0
        return max(0.001, value)

    def _make_client(self, config: Mapping[str, Any]) -> Any:
        transport = str(config.get("transport") or "")
        if transport == "stdio":
            return StdioMcpClient(
                config, sandbox=self._sandbox, environ=self._environ,
                secret_lookup=self._secret_lookup, on_stderr=self._on_stderr)
        if transport in ("http", "sse"):
            return HttpMcpClient(config, environ=self._environ,
                                 secret_lookup=self._secret_lookup,
                                 server_request_handler=self._server_request_handler,
                                 client_capabilities=self._client_capabilities)
        raise McpTransportUnavailable(f"不支持的 MCP 传输：{transport or '空'}")

    def _get_client(self, config: Mapping[str, Any]) -> Any:
        server_id = str(config["id"])
        fingerprint = _connection_fingerprint(config)
        with self._clients_lock:
            entry = self._clients.get(server_id)
            if entry is not None and entry[0] == fingerprint:
                return entry[1]
            old = entry[1] if entry is not None else None
            self._clients.pop(server_id, None)
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        client = self._make_client(config)
        with self._clients_lock:
            existing = self._clients.get(server_id)
            if existing is not None and existing[0] == fingerprint:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
                return existing[1]
            self._clients[server_id] = (fingerprint, client)
        return client

    def _drop_client(self, server_id: str) -> None:
        with self._clients_lock:
            entry = self._clients.pop(str(server_id), None)
        if entry is not None:
            try:
                entry[1].close()
            except Exception:  # noqa: BLE001
                pass

    def _cached_secrets(self, server_id: str) -> tuple[str, ...]:
        with self._clients_lock:
            entry = self._clients.get(str(server_id))
        if entry is None:
            return ()
        return tuple(getattr(entry[1], "secret_values", ()) or ())

    @staticmethod
    def _hint_for(exc: BaseException) -> str:
        if isinstance(exc, McpNotFound):
            return "该 server 未配置；不会自动拉起未配置的 MCP server。"
        if isinstance(exc, McpDisabled):
            return "在设置里启用该 MCP server 后再调用；不会在后台自动启动。"
        if isinstance(exc, McpProfileError):
            return ("不会回落到宿主；如确认信任该 server，可由操作者显式把本地档案改为 "
                    "full（宿主侧），或接入真实沙箱适配器。")
        if isinstance(exc, McpTransportUnavailable):
            return "该传输或响应形态不受支持；检查 server 配置中的 transport/url，未自动重试。"
        if isinstance(exc, McpTimeoutError):
            return "已终止进程树/中止读取；未自动重试。可调大 timeout 或拆分调用。"
        if isinstance(exc, McpCancelled):
            return "已取消并清理；未自动重试。"
        if isinstance(exc, McpConcurrencyError):
            return "同一 server 并发上限默认 1；等待前一个调用结束后再试。"
        if isinstance(exc, McpToolNotListed):
            return "先重新发现该 server 的工具；新工具不会自动注入当前卡片。"
        if isinstance(exc, McpPermissionError):
            return "提高卡片/会话有效权限，或改选更低档案的 server。"
        if isinstance(exc, McpVersionError):
            return "server 自报版本与 pinned_version 不一致；按操作者确认更新配置。"
        if isinstance(exc, (McpProcessError, McpNetworkError)):
            return "检查 server 启动命令/URL、运行环境与 stderr；未自动重试。"
        if isinstance(exc, McpProtocolError):
            return "确认 server 兼容 MCP JSON-RPC；未自动重试。"
        if isinstance(exc, McpRequestError):
            return "MCP server 返回错误；按错误文本处理，未自动重试。"
        if isinstance(exc, McpConfigError):
            return "检查 MCP 注册表配置与引用；配置不会被静默修正。"
        return "检查 MCP server 配置与运行状态。"

    def _audit_call(self, *, config: Mapping[str, Any], tool_name: str, ok: bool,
                    error_kind: str, elapsed_ms: int, output_chars: int, images: int,
                    truncated: bool, arg_count: int, arg_bytes: int,
                    approval: str | None, secrets: tuple[str, ...]) -> dict:
        event: dict[str, Any] = {
            "event": "mcp-call",
            "server": str(config.get("id") or ""),
            "tool": str(tool_name),
            "profile": str(config.get("profile") or ""),
            "local_remote": local_remote(config.get("transport")),
            "is_remote": is_remote_transport(config.get("transport")),
            "ok": bool(ok),
            "error_kind": str(error_kind or ""),
            "elapsed_ms": int(elapsed_ms),
            "output_chars": int(output_chars),
            "images": int(images),
            "truncated": bool(truncated),
            "arg_count": int(arg_count),
            "arg_bytes": int(arg_bytes),
        }
        if approval is not None:
            event["approval"] = redact_text(str(approval), secrets)[:64]
        try:
            result = auditlog.write(self._audit_file, event)
        except Exception as exc:  # noqa: BLE001 - 审计失败不能把工具调用搞崩
            return {"ok": False, "error": f"{type(exc).__name__}"}
        return {"ok": bool(result.get("ok")), "path": str(result.get("path") or ""),
                "error": str(result.get("error") or "")}
