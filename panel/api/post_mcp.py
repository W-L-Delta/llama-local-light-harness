# -*- coding: utf-8 -*-
"""MCP 管理接口：server 配置 CRUD、启停、工具发现与档案支持查询。

薄 HTTP 适配层：

- 默认复用 ``core.source_runtime`` 的进程级 ``mcp_registry()/mcp_runtime()`` 单例；
  测试可注入模块级 ``MCP_RUNTIME``（需带 ``registry`` 与运行时方法），不启动真实 server；
- 配置只保存 ``env:NAME`` / ``${NAME}`` / ``secret:NAME`` 引用，响应只回显引用名
  （``env_refs`` / ``header_refs``），不解析、不返回任何凭据值；
- 本模块不自动启动 server、不把 MCP 工具加入任何卡片、不改卡片权限/信任；
- 错误统一为 ``{"ok": false, "error", "code", ...}``，HTTP 状态由 ``McpError.code`` 映射；
- 工具缓存只由 ``discover/rediscover`` 显式触发更新，变更摘要交给前端由操作者确认。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from core import source_runtime
from core.mcp_errors import McpConfigError, McpError
from core.mcp_profile import is_remote_transport, local_remote, profile_support
from core.mcp_refs import parse_reference

# 测试注入点：None = source_runtime 进程级单例。
MCP_RUNTIME: Any = None

# McpError.code -> HTTP 状态；未列出的（配置/协议/进程/网络等）一律 400。
_STATUS_BY_CODE = {
    "mcp_not_found": 404,
    "mcp_disabled": 409,
    "mcp_profile_unavailable": 409,
    "mcp_transport_unavailable": 409,
    "mcp_busy": 409,
    "mcp_cancelled": 409,
    "mcp_tool_not_listed": 409,
    "mcp_version_mismatch": 409,
}

# 允许从请求写入配置的字段（工具缓存只能由 discover 写入）。
_EDITABLE = frozenset({
    "id", "name", "transport", "command", "args", "env", "headers", "url",
    "profile", "enabled", "workspace_roots", "pinned_version", "timeout",
    "idle_timeout_s", "tool_overrides",
})
_ALIASES = {"env_refs": "env", "header_refs": "headers"}
_SAFE_DETAIL_KEYS = ("profile", "configured_profile", "transport", "mode", "allowed",
                     "reason", "is_remote", "data_leaves_host", "local_remote",
                     "host_side", "sandboxed")


def _runtime():
    if MCP_RUNTIME is not None:
        return MCP_RUNTIME
    return source_runtime.mcp_runtime()


def _dict(payload: Any) -> dict[str, Any]:
    return dict(payload) if isinstance(payload, Mapping) else {}


def _editable(data: Mapping[str, Any]) -> dict[str, Any]:
    """只取可写字段；接受 env_refs/header_refs 别名，便于编辑表单原样回传。"""
    source = dict(data)
    for alias, canonical in _ALIASES.items():
        if alias in source and canonical not in source:
            source[canonical] = source[alias]
    return {key: value for key, value in source.items() if key in _EDITABLE}


def _server_id(data: Mapping[str, Any]) -> str:
    return str(data.get("id") or data.get("server_id") or "").strip()


def _error(h, exc: McpError, *, status: int | None = None):
    code = str(getattr(exc, "code", "") or "mcp_error")
    http_status = status if status is not None else _STATUS_BY_CODE.get(code, 400)
    body: dict[str, Any] = {"ok": False, "error": str(exc), "code": code}
    raw = getattr(exc, "details", None)
    if isinstance(raw, Mapping):
        safe = {key: raw[key] for key in _SAFE_DETAIL_KEYS if key in raw}
        if safe:
            body["details"] = safe
    return h._json(body, http_status)


def _refs_public(raw: Any) -> dict[str, str]:
    """引用映射：只回显变量名/请求头名与引用文本，不解析值。"""
    if not isinstance(raw, Mapping):
        return {}
    return {str(key): str(value) for key, value in raw.items()}


def _ref_names(refs: list[Mapping[str, str]]) -> tuple[list[str], list[str]]:
    env_names: set[str] = set()
    secret_names: set[str] = set()
    for mapping in refs:
        for ref in mapping.values():
            try:
                kind, name = parse_reference(ref)
            except McpConfigError:
                continue
            if kind == "secret":
                secret_names.add(name)
            else:
                env_names.add(name)
    return sorted(env_names), sorted(secret_names)


def _tool_public(tool: Mapping[str, Any], *, description_limit: int = 240) -> dict[str, Any]:
    description = str(tool.get("description") or "")
    if len(description) > description_limit:
        description = description[:description_limit] + "…"
    model_name = str(tool.get("model_name") or tool.get("name") or "")
    return {
        "name": model_name,
        "model_name": model_name,
        "raw_name": str(tool.get("name") or ""),
        "description": description,
        "required_level": str(tool.get("required_level") or "off"),
        "local_remote": str(tool.get("local_remote") or ""),
        "is_remote": bool(tool.get("is_remote")),
        "server": str(tool.get("server") or ""),
        "tool_id": str(tool.get("tool_id") or ""),
    }


def _profile_for(runtime: Any, config: Mapping[str, Any]) -> dict[str, Any]:
    """尝试走运行时注入的沙箱判断；运行时缺少方法时退回无沙箱策略。"""
    getter = getattr(runtime, "profile_status", None)
    if callable(getter):
        try:
            return dict(getter(str(config["id"])))
        except Exception as exc:  # noqa: BLE001 - 展示用，不因状态查询失败拖垮列表
            if isinstance(exc, McpError) and exc.code == "mcp_not_found":
                raise
    sandbox = getattr(runtime, "_sandbox", None)
    return profile_support(config.get("transport"), config.get("profile"), sandbox)


def _server_public(runtime: Any, config: Mapping[str, Any]) -> dict[str, Any]:
    transport = str(config.get("transport") or "")
    env_refs = _refs_public(config.get("env"))
    header_refs = _refs_public(config.get("headers"))
    env_names, secret_names = _ref_names([env_refs, header_refs])
    tools = config.get("tools") or []
    status = _profile_for(runtime, config)
    return {
        "id": str(config.get("id") or ""),
        "name": str(config.get("name") or ""),
        "transport": transport,
        "command": str(config.get("command") or ""),
        "args": [str(item) for item in (config.get("args") or [])],
        "url": str(config.get("url") or ""),
        "profile": str(config.get("profile") or ""),
        "enabled": bool(config.get("enabled")),
        "workspace_roots": [str(item) for item in (config.get("workspace_roots") or [])],
        "pinned_version": str(config.get("pinned_version") or ""),
        "timeout": config.get("timeout"),
        "idle_timeout_s": config.get("idle_timeout_s"),
        "tool_overrides": dict(config.get("tool_overrides") or {}),
        "env_refs": env_refs,
        "header_refs": header_refs,
        "has_credentials": bool(env_refs or header_refs),
        "env_names": env_names,
        "secret_names": secret_names,
        "local_remote": local_remote(transport),
        "is_remote": is_remote_transport(transport),
        "data_leaves_host": bool(status.get("data_leaves_host")),
        "profile_status": status,
        "tools": [_tool_public(tool) for tool in tools if isinstance(tool, Mapping)],
        "tool_count": len(tools),
        "tools_version": str(config.get("tools_version") or ""),
        "tools_updated_at": float(config.get("tools_updated_at") or 0.0),
    }


def post_mcp_list(h, path, payload, A):
    del path, payload, A
    try:
        runtime = _runtime()
        servers = [_server_public(runtime, config)
                   for config in runtime.registry.list_servers()]
    except McpError as exc:
        return _error(h, exc)
    return h._json({
        "ok": True,
        "servers": servers,
        "counts": {
            "configured": len(servers),
            "enabled": sum(1 for item in servers if item["enabled"]),
            "tools": sum(int(item["tool_count"]) for item in servers),
        },
        "secretsHint": "/api/secrets/list",
    })


def post_mcp_get(h, path, payload, A):
    del path, A
    sid = _server_id(_dict(payload))
    if not sid:
        return _error(h, McpConfigError("缺少 server id"))
    try:
        runtime = _runtime()
        config = runtime.registry.require(sid)
        server = _server_public(runtime, config)
    except McpError as exc:
        return _error(h, exc)
    return h._json({"ok": True, "server": server})


def post_mcp_add(h, path, payload, A):
    del path, A
    data = _editable(_dict(payload))
    sid = str(data.get("id") or "").strip()
    try:
        runtime = _runtime()
        if sid and runtime.registry.get(sid) is not None:
            raise McpConfigError(f"已存在同 ID 的 MCP server：{sid}")
        saved = runtime.add(data)
        server = _server_public(runtime, saved)
    except McpError as exc:
        duplicate = isinstance(exc, McpConfigError) and "已存在同 ID" in str(exc)
        return _error(h, exc, status=409 if duplicate else None)
    return h._json({"ok": True, "server": server}, 201)


def post_mcp_update(h, path, payload, A):
    del path, A
    data = _dict(payload)
    sid = _server_id(data)
    if not sid:
        return _error(h, McpConfigError("缺少 server id"))
    patch = _editable(data)
    try:
        runtime = _runtime()
        saved = runtime.update(sid, patch)
        server = _server_public(runtime, saved)
    except McpError as exc:
        return _error(h, exc)
    return h._json({"ok": True, "server": server})


def post_mcp_set_enabled(h, path, payload, A):
    del path, A
    data = _dict(payload)
    sid = _server_id(data)
    if not sid:
        return _error(h, McpConfigError("缺少 server id"))
    if "enabled" not in data:
        return _error(h, McpConfigError("缺少 enabled（true/false）"))
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        return _error(h, McpConfigError("enabled 必须是布尔值"))
    try:
        runtime = _runtime()
        saved = runtime.set_enabled(sid, enabled)
        server = _server_public(runtime, saved)
    except McpError as exc:
        return _error(h, exc)
    return h._json({"ok": True, "server": server})


def post_mcp_remove(h, path, payload, A):
    del path, A
    sid = _server_id(_dict(payload))
    if not sid:
        return _error(h, McpConfigError("缺少 server id"))
    try:
        runtime = _runtime()
        removed = runtime.remove(sid)
    except McpError as exc:
        return _error(h, exc)
    return h._json({
        "ok": True,
        "removed": str(removed.get("id") or sid),
        "tool_count": len(removed.get("tools") or []),
    })


def _discover(h, payload: Any, *, rediscover: bool):
    data = _dict(payload)
    sid = _server_id(data)
    if not sid:
        return _error(h, McpConfigError("缺少 server id"))
    try:
        runtime = _runtime()
        if rediscover:
            result = runtime.rediscover_tools(sid)
        else:
            result = runtime.discover(sid)
        status = _profile_for(runtime, runtime.registry.require(sid))
    except McpError as exc:
        return _error(h, exc)
    change = dict(result.get("change") or {})
    summary = {
        "changed": bool(change.get("changed")),
        "added": list(change.get("added") or []),
        "removed": list(change.get("removed") or []),
        "modified": list(change.get("modified") or []),
        "previous_version": str(change.get("previous_version") or ""),
        "version": str(change.get("version") or ""),
    }
    tools = [_tool_public(tool) for tool in (result.get("tools") or [])
             if isinstance(tool, Mapping)]
    return h._json({
        "ok": True,
        "server": sid,
        "profile": str(result.get("profile") or ""),
        "profile_mode": str(result.get("profile_mode") or status.get("mode") or ""),
        "local_remote": str(result.get("local_remote") or local_remote(
            runtime.registry.require(sid).get("transport"))),
        "is_remote": bool(result.get("is_remote")),
        "tools": tools,
        "rejected": [dict(item) for item in (result.get("rejected") or [])
                     if isinstance(item, Mapping)],
        "change": summary,
        "profile_status": status,
    })


def post_mcp_discover(h, path, payload, A):
    del path, A
    return _discover(h, payload, rediscover=False)


def post_mcp_rediscover(h, path, payload, A):
    del path, A
    return _discover(h, payload, rediscover=True)


def post_mcp_profile_status(h, path, payload, A):
    del path, A
    sid = _server_id(_dict(payload))
    if not sid:
        return _error(h, McpConfigError("缺少 server id"))
    try:
        runtime = _runtime()
        status = runtime.profile_status(sid) if callable(
            getattr(runtime, "profile_status", None)) else None
        if status is None:
            config = runtime.registry.require(sid)
            status = profile_support(config.get("transport"), config.get("profile"),
                                     getattr(runtime, "_sandbox", None))
    except McpError as exc:
        return _error(h, exc)
    return h._json({"ok": True, "server": sid, "profile_status": dict(status)})


def post_mcp_profile_support(h, path, payload, A):
    """未保存表单也能查询 transport/profile 是否能由当前平台承载（不启动 server）。"""
    del path, A
    data = _dict(payload)
    transport = str(data.get("transport") or "stdio").strip().lower()
    profile = str(data.get("profile") or "read").strip().lower()
    try:
        sandbox = getattr(_runtime(), "_sandbox", None)
    except McpError as exc:
        return _error(h, exc)
    support = profile_support(transport, profile, sandbox)
    return h._json({"ok": True, "profile_status": support})


ROUTES = {
    "/api/mcp/list": post_mcp_list,
    "/api/mcp/get": post_mcp_get,
    "/api/mcp/add": post_mcp_add,
    "/api/mcp/update": post_mcp_update,
    "/api/mcp/set-enabled": post_mcp_set_enabled,
    "/api/mcp/remove": post_mcp_remove,
    "/api/mcp/discover": post_mcp_discover,
    "/api/mcp/rediscover": post_mcp_rediscover,
    "/api/mcp/profile-status": post_mcp_profile_status,
    "/api/mcp/profile-support": post_mcp_profile_support,
}
