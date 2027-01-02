# -*- coding: utf-8 -*-
"""动态来源（我的工具 / MCP）的进程级单例与目录/执行门面。

目录解析用 surface_records；模型 schema 用 openai_tools；执行只在 ctl 入口调用。
MCP 没有配置或缓存为空时不会连接任何 server，也不会影响 TLH 工具面。
"""
from __future__ import annotations

import threading
import hashlib
import json
from typing import Any, Mapping

from core import resource_runtime
from core.tool_relations import format_relation_detail, sanitize_relations, validate_relations

_LOCK = threading.Lock()
_CUSTOM = None
_REGISTRY = None
_RUNTIME = None


def custom_store():
    global _CUSTOM
    with _LOCK:
        if _CUSTOM is None:
            from core.custom_tools import CustomToolStore
            _CUSTOM = CustomToolStore()
        return _CUSTOM


def set_custom_store(store) -> None:
    global _CUSTOM
    with _LOCK:
        _CUSTOM = store


def mcp_registry():
    global _REGISTRY
    with _LOCK:
        if _REGISTRY is None:
            from core.mcp_registry import McpRegistry
            _REGISTRY = McpRegistry()
        return _REGISTRY


def mcp_sandbox():
    """构造 MCP 专用平台沙箱适配器；失败返回 None，由策略层 fail-closed。"""
    try:
        from core.sandbox.mcp import create_mcp_sandbox
        return create_mcp_sandbox()
    except Exception:  # noqa: BLE001 - 适配器构造失败不能影响 full/远端路径
        return None


def mcp_runtime():
    global _RUNTIME, _REGISTRY
    with _LOCK:
        if _RUNTIME is None:
            from core import panelpaths
            from core.mcp_registry import McpRegistry
            from core.mcp_runtime import McpRuntime, ResourceGovernorGate
            from core.secrets_store import SecretStore
            if _REGISTRY is None:
                _REGISTRY = McpRegistry()
            _secrets = SecretStore(panelpaths.DATA_DIR / "secrets.json")
            _sandbox = mcp_sandbox()
            _RUNTIME = McpRuntime(
                _REGISTRY, gate=ResourceGovernorGate(resource_runtime.governor()),
                secret_lookup=_secrets.get, sandbox=_sandbox)
        return _RUNTIME


def set_mcp_runtime(registry=None, runtime=None) -> None:
    global _REGISTRY, _RUNTIME
    with _LOCK:
        if registry is not None:
            _REGISTRY = registry
        if runtime is not None:
            _RUNTIME = runtime


def reset() -> None:
    global _CUSTOM, _REGISTRY, _RUNTIME
    old_runtime = _RUNTIME
    with _LOCK:
        _CUSTOM = None
        _REGISTRY = None
        _RUNTIME = None
    if old_runtime is not None:
        try:
            old_runtime.close_all()
        except Exception:  # noqa: BLE001 - 清理失败不影响重载/测试
            pass


def _custom_surface(record: Mapping[str, Any]) -> dict:
    parameters = record.get("parameters") or record.get("params") or {
        "type": "object", "properties": {}}
    desc = str(record.get("desc") or record.get("description") or
               record.get("display_name") or record.get("name") or "")
    return {
        "name": str(record.get("name") or ""),
        "source": "tlh", "level": "full", "meta": False, "parallel": False,
        "tags": dict(record.get("tags") or {}),
        "kind": str(record.get("kind") or "exec"), "approval": True,
        "desc": desc, "desc_en": str(record.get("desc_en") or
                                      record.get("description_en") or desc),
        "parameters": parameters, "origin": "user",
        "exclusive_group": str(record.get("exclusive_group") or ""),
        "overlaps": list(record.get("overlaps") or []),
        "relation_errors": list(record.get("relation_errors") or []),
        "display_name": str(record.get("display_name") or record.get("name") or ""),
        "enabled": bool(record.get("enabled", True)),
        "custom": True,
    }


def custom_records(*, include_disabled: bool = False) -> list[dict]:
    try:
        store = custom_store()
        rows = store.catalog_entries(include_disabled=include_disabled)
        return [_custom_surface(row) for row in rows
                if include_disabled or row.get("enabled", True)]
    except Exception:  # noqa: BLE001 - 坏工具不拖垮主目录
        return []


def mcp_records(*, include_disabled: bool = False) -> list[dict]:
    try:
        rows = list(mcp_runtime().catalog_records(include_disabled=include_disabled))
        out = []
        for record in rows:
            item = dict(record)
            desc = str(item.get("description") or "")
            item.setdefault("desc", desc)
            item.setdefault("desc_en", desc)
            item.setdefault("kind", "mcp")
            item.setdefault("approval", True)
            item.setdefault("parameters", item.get("inputSchema") or {
                "type": "object", "properties": {}})
            item.setdefault("exclusive_group", str(item.get("exclusive_group") or ""))
            item.setdefault("overlaps", list(item.get("overlaps") or []))
            item.setdefault("enabled", True)
            out.append(item)
        return out
    except Exception:  # noqa: BLE001 - 配置损坏时按无 MCP 工具处理
        return []


def external_records() -> list[dict]:
    """模型卡目录需要看到的动态工具记录（不含内置 TLH）。"""
    out = list(custom_records())
    out.extend(mcp_records())
    return _clean_external_relations(out)


def validate_external_relations(records: list[Mapping[str, Any]]) -> list[str]:
    """校验动态来源合并记录的互斥组/重叠引用；返回可读错误列表。"""
    try:
        return validate_relations(records)
    except Exception as exc:  # noqa: BLE001 - 关系校验不能拖垮目录
        return [f"关系校验失败：{type(exc).__name__}: {exc}"]


def _clean_external_relations(records: list[dict]) -> list[dict]:
    """过滤无效关系但保留工具可见；逐条记录暴露过滤原因。"""
    try:
        cleaned, details = sanitize_relations(records)
    except Exception:  # noqa: BLE001 - 校验失败时保留原记录，不让页面崩
        return records
    by_name: dict[str, list[dict[str, str]]] = {}
    for item in details:
        by_name.setdefault(str(item.get("name") or ""), []).append(item)
    for record in cleaned:
        items = by_name.get(str(record.get("name") or ""), [])
        existing = [str(item) for item in (record.get("relation_errors") or [])]
        added = [format_relation_detail(item) for item in items]
        merged = existing + [item for item in added if item not in existing]
        if merged:
            record["relation_errors"] = merged
    return cleaned


def _mcp_openai(record: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": str(record.get("name") or ""),
            "description": str(record.get("description") or ""),
            "parameters": dict(record.get("parameters") or {"type": "object", "properties": {}}),
        },
    }


_LEVEL_RANK = {"off": 0, "read": 1, "write": 2, "full": 3}


def openai_tools(*, lang: str = "zh", include_disabled: bool = False,
                 level: str = "") -> list[dict]:
    cap = _LEVEL_RANK.get(str(level or "").strip().lower())
    allowed: set[str] | None = None
    if cap is not None:
        allowed = {
            str(record.get("name") or "")
            for record in external_records()
            if _LEVEL_RANK.get(str(record.get("level") or "off"),
                              0) <= cap
        }
    out: list[dict] = []
    try:
        for item in custom_store().openai_tools(
                lang=lang, include_disabled=include_disabled):
            name = str(((item.get("function") or {}).get("name")) or "")
            if allowed is None or name in allowed:
                out.append(item)
    except Exception:  # noqa: BLE001
        pass
    for record in mcp_records(include_disabled=include_disabled):
        if record.get("name") and (allowed is None or record["name"] in allowed):
            out.append(_mcp_openai(record))
    return out


def find_mcp_tool(model_name: str) -> tuple[str, str, dict] | None:
    """模型函数名 → (server_id, 原始工具名, 缓存记录)。只查缓存，不发起连接。"""
    want = str(model_name or "")
    if not want:
        return None
    try:
        for config in mcp_registry().list_servers():
            for record in config.get("tools") or []:
                if str(record.get("model_name") or "") == want:
                    return str(config.get("id") or ""), str(record.get("name") or ""), dict(record)
    except Exception:  # noqa: BLE001 - 目录损坏时执行面按未知工具拒绝
        return None
    return None


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def source_versions() -> dict[str, str]:
    """工具目录/MCP 清单的稳定版本摘要；用于 toolsSig 使前缀缓存失效。"""
    custom_rows = []
    mcp_rows = []
    try:
        custom_rows = source_runtime_custom_rows()
    except Exception:  # noqa: BLE001
        custom_rows = []
    try:
        for config in mcp_registry().list_servers():
            tools = []
            for tool in config.get("tools") or []:
                tools.append({
                    "model_name": tool.get("model_name"), "name": tool.get("name"),
                    "required_level": tool.get("required_level"),
                    "profile": tool.get("profile"),
                    "description": tool.get("description"),
                    "exclusive_group": tool.get("exclusive_group"),
                    "overlaps": tool.get("overlaps"),
                    "relation_errors": tool.get("relation_errors"),
                })
            mcp_rows.append({
                "id": config.get("id"), "enabled": bool(config.get("enabled")),
                "profile": config.get("profile"), "transport": config.get("transport"),
                "tools_version": config.get("tools_version"), "tools": tools,
            })
    except Exception:  # noqa: BLE001
        mcp_rows = []
    return {"catalogCustom": _digest(custom_rows), "catalogMcp": _digest(mcp_rows)}


def source_runtime_custom_rows() -> list[dict]:
    rows = []
    for record in custom_store().catalog_entries(include_disabled=True):
        rows.append({
            "name": record.get("name"), "enabled": bool(record.get("enabled", True)),
            "version": record.get("version"), "tags": record.get("tags") or {},
            "updated_at": record.get("updated_at"),
            "exclusive_group": record.get("exclusive_group"),
            "overlaps": record.get("overlaps"),
            "relation_errors": record.get("relation_errors"),
        })
    return rows
