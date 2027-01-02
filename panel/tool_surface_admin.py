# -*- coding: utf-8 -*-
"""五维工具面的保存校验与预览（控制台工具和信任面板的后端）。

* ``apply_surface_fields(payload, update)``：校验 ``tools_source`` / ``tools_mode`` /
  ``tools_mcp`` 并写入配置 update；``ctl.set_trust`` 调用。
* ``preview_tool_surface(payload)``：读取当前卡与目录，把 payload 里的候选值合并后
  走 ``core.tool_surface``，返回解析出的工具名（不写配置）。

预览按卡片权限上限计算；实际会话权限可能进一步收紧。旧卡（无 ``tool_dims``）先经
``core.tool_card`` 保真映射成 ``source=tlh / mode=custom / custom_tools=tools_allowed``，
再叠加 payload 的候选值。
"""
from __future__ import annotations

from typing import Any, Mapping

import tools_catalog
from agent.orchestration_state import STRATEGIES
from config import parse_conf
from core.tool_card import card_dimensions, legacy_trust_id, parse_names
from core.tool_surface import (MODES, SOURCES, TIER_IDS, SurfaceError,
                               normalize_permission, resolve_tool_surface)
from models import all_roles, build_models
from tools_catalog import normalize_custom_tools

MAX_MCP_TOOLS = 200
MAX_NAME_CHARS = 128


def _extra_custom_names(raw: Any) -> list[str]:
    """标准/办公/代码模式显式启用的自定义工具名；只接受 custom_ 命名空间。"""
    names = parse_names(raw)
    if len(names) > MAX_MCP_TOOLS:
        raise ValueError(f"tools_custom_extra 最多 {MAX_MCP_TOOLS} 个")
    for name in names:
        if len(name) > MAX_NAME_CHARS:
            raise ValueError(f"tools_custom_extra 工具名过长（最多 {MAX_NAME_CHARS} 字符）")
        if not name.startswith("custom_"):
            raise ValueError("tools_custom_extra 只接受 custom_ 开头的自定义工具名，"
                             "不能覆盖内置工具")
    return names


def apply_surface_fields(payload: Mapping[str, Any], update: dict) -> bool:
    """校验并写入五维新字段与编排策略；返回是否有字段被接受。"""
    raw_source = str(payload.get("tools_source") or "").strip().lower()
    if raw_source and raw_source not in SOURCES:
        raise ValueError("工具来源只能是 tlh / mcp")
    raw_mode = str(payload.get("tools_mode") or "").strip().lower()
    if raw_mode and raw_mode not in MODES:
        raise ValueError("用途包只能是 standard / office / code / custom")
    if raw_mode and raw_mode != "custom":
        raw_tier = str(payload.get("tools_tier") or "").strip().lower()
        if raw_tier == "custom":
            raise ValueError("用途包不是自定义时，工具档位只能是 tier1 / tier2 / tier3")
    raw_orchestration = str(payload.get("orchestration") or "").strip().lower()
    if raw_orchestration and raw_orchestration not in STRATEGIES:
        raise ValueError("编排策略只能是 linear / plan_execute / manager_worker")
    mcp_names = None
    if "tools_mcp" in payload:
        names = parse_names(payload.get("tools_mcp"))
        if len(names) > MAX_MCP_TOOLS:
            raise ValueError(f"MCP 工具名最多 {MAX_MCP_TOOLS} 个")
        for name in names:
            if len(name) > MAX_NAME_CHARS:
                raise ValueError(f"MCP 工具名过长（最多 {MAX_NAME_CHARS} 字符）")
        mcp_names = names
    extra_names = None
    if "tools_custom_extra" in payload:
        extra_names = _extra_custom_names(payload.get("tools_custom_extra"))
    budget_updates = {}
    for key, upper in (("max_active_ms", 86_400_000), ("max_total_tokens", 1_000_000_000)):
        if key not in payload or str(payload.get(key) or "").strip() == "":
            continue
        raw = payload.get(key)
        if isinstance(raw, bool):
            raise ValueError(f"{key} 必须是非负整数")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是非负整数") from None
        if value < 0 or value > upper:
            raise ValueError(f"{key} 必须在 0..{upper} 之间")
        budget_updates[key] = str(value)
    touched = False
    if raw_source:
        update["tools_source"] = raw_source
        touched = True
    if raw_mode:
        update["tools_mode"] = raw_mode
        touched = True
    if mcp_names is not None:
        update["tools_mcp"] = ",".join(mcp_names)
        touched = True
    if extra_names is not None:
        update["tools_custom_extra"] = ",".join(extra_names)
        touched = True
    if budget_updates:
        update.update(budget_updates)
        touched = True
    if raw_orchestration:
        update["orchestration"] = raw_orchestration
        touched = True
    return touched


def _candidate_dimensions(card: Mapping[str, Any], payload: Mapping[str, Any]) -> dict:
    catalog = tools_catalog.surface_records()
    if isinstance(card.get("tool_dims"), Mapping):
        dims = dict(card["tool_dims"])
    else:
        dims = card_dimensions(card, catalog,
                               permission=card.get("tools_level") or "off")
    raw_source = str(payload.get("tools_source") or "").strip().lower()
    if raw_source:
        dims["source"] = raw_source
    raw_mode = str(payload.get("tools_mode") or "").strip().lower()
    if raw_mode:
        dims["mode"] = raw_mode
    raw_tier = str(payload.get("tools_tier") or "").strip().lower()
    if raw_tier:
        if raw_tier in TIER_IDS:
            dims["tier"] = raw_tier
        elif raw_tier == "custom":
            dims["mode"] = "custom"
    raw_level = str(payload.get("tools_level") or "").strip().lower()
    if raw_level:
        dims["permission"] = normalize_permission(raw_level, "off")
    if "tools_custom" in payload:
        dims["custom_tools"] = list(normalize_custom_tools(payload.get("tools_custom")))
    if "tools_custom_extra" in payload:
        dims["extra_custom_tools"] = _extra_custom_names(payload.get("tools_custom_extra"))
    if "tools_mcp" in payload:
        dims["mcp_tools"] = parse_names(payload.get("tools_mcp"))
    raw_trust = str(payload.get("trust") or "").strip().lower()
    if raw_trust:
        dims["trust"] = legacy_trust_id(raw_trust)
    return dims


def preview_tool_surface(payload: Mapping[str, Any]) -> dict:
    """按当前卡 + 候选字段预览工具面（不写配置）。"""
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower()
    if role not in all_roles(values):
        raise ValueError(f"未知模型：{role}")
    card = build_models(values).get(role) or {}
    dims = _candidate_dimensions(card, payload)
    records = tools_catalog.surface_records()
    if (dims.get("source") == "mcp" or dims.get("custom_tools")
            or dims.get("extra_custom_tools") or dims.get("mcp_tools")):
        try:
            from core import source_runtime
            records = list(records) + source_runtime.external_records()
        except Exception:  # noqa: BLE001 - 动态来源不可用时内置面仍可预览
            pass
    try:
        surface = resolve_tool_surface(dims, dims.get("permission") or "off",
                                       records)
    except SurfaceError as exc:
        raise ValueError(f"工具面配置不合法：{exc}") from exc
    return {
        "ok": True,
        "role": role,
        "legacy": not isinstance(card.get("tool_dims"), Mapping),
        "tool_dims": dims,
        "tool_names": list(surface.tool_names),
        "meta_names": list(surface.meta_names),
        "effective_perm": surface.effective_perm,
    }
