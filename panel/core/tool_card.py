# -*- coding: utf-8 -*-
"""模型卡 → 五维工具面的兼容适配层。

旧卡（没有 ``tool_dims``）走保真迁移：source=tlh、mode=custom、勾选名单取
``tools_allowed``（缺字段时取当前目录全部名字），权限沿用旧卡上限，信任档按旧
``trust`` 值映射；解析结果与旧视图的 ``_allowed_tools`` 逐名等价，保证已有会话
与配置不改行为。

新卡由读侧给出 ``tool_dims``（source/mode/tier/trust/permission/custom_tools/
mcp_tools），直接交给 ``core.tool_surface.resolve_tool_surface``。传入的
``permission``（视图已夹过的卡片上限）始终覆盖维度里的权限，避免两份数据漂移。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from core.tool_surface import (MODE_CUSTOM, SOURCE_TLH, TIER_RANK, ToolSurface,
                               resolve_tool_surface)

LEGACY_TRUST = {
    "conservative": "t1",
    "standard": "t2",
    "lenient": "t3",
    "custom": "custom",
}
DEFAULT_TRUST = "t2"


def legacy_trust_id(raw: Any) -> str:
    """旧信任等级或新 T 档 → 五维稳定 ID；未知/缺失按 T2。"""
    text = str(raw or "").strip().lower() or "standard"
    if text in ("t1", "t2", "t3", "t4"):
        return text
    return LEGACY_TRUST.get(text, DEFAULT_TRUST)


def parse_names(raw: Any) -> list[str]:
    """序列或逗号分隔字符串 → 去重、去空白的名字列表（保持输入顺序）。"""
    if isinstance(raw, str):
        parts: Iterable[Any] = raw.split(",")
    elif isinstance(raw, (list, tuple, set, frozenset)):
        parts = raw
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        name = str(part or "").strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _catalog_names(catalog: Iterable[Mapping[str, Any]]) -> list[str]:
    names: list[str] = []
    for record in catalog or ():
        if not isinstance(record, Mapping):
            continue
        name = str(record.get("name") or "").strip()
        if name:
            names.append(name)
    return names


def card_dimensions(card: Mapping[str, Any], catalog: Iterable[Mapping[str, Any]],
                    *, permission: str | None = None) -> dict[str, Any]:
    """把 build_models 卡片（或测试夹具）归一成 resolve_tool_surface 的卡片映射。"""
    if not isinstance(card, Mapping):
        card = {}
    records = list(catalog or ())
    dims = card.get("tool_dims")
    if isinstance(dims, Mapping):
        out = dict(dims)
        out.setdefault("trust", legacy_trust_id(card.get("trust")))
        if permission is not None:
            out["permission"] = permission
        else:
            out.setdefault("permission", card.get("tools_level") or "off")
        return out

    old_tier = str(card.get("tools_tier") or "").strip().lower()
    ref_tier = old_tier if old_tier in TIER_RANK else ""
    if not ref_tier:
        suggested = str(card.get("tools_tier_suggested") or "").strip().lower()
        ref_tier = suggested if suggested in TIER_RANK else ""
    if "tools_allowed" in card:
        selected = parse_names(card.get("tools_allowed"))
    else:
        selected = _catalog_names(records)
    perm = permission if permission is not None else (card.get("tools_level") or "off")
    return {
        "source": SOURCE_TLH,
        "mode": MODE_CUSTOM,
        "tier": ref_tier,
        "trust": legacy_trust_id(card.get("trust")),
        "permission": perm,
        "custom_tools": selected,
        "extra_custom_tools": [],
    }


def resolve_card_surface(card: Mapping[str, Any],
                         catalog: Iterable[Mapping[str, Any]],
                         session_permission: Any, *,
                         permission: str | None = None) -> ToolSurface:
    """卡片 + 目录 + 会话权限 → 有效工具面；维度不合法时抛 SurfaceError。"""
    dims = card_dimensions(card, catalog, permission=permission)
    return resolve_tool_surface(dims, session_permission, catalog)
