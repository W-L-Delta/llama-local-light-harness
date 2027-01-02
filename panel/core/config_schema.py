# -*- coding: utf-8 -*-
"""模型卡配置 schema 版本与一次性迁移计划（设计 §15.4）。

只做显式迁移：调用方提供备份/写入回调，不自动改运行中的配置文件。
旧三档信任映射到 T1/T2/T3，旧 custom 的 limit_* 汇总为 trust_overrides。
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable

CARD_SCHEMA_VERSION = 2
_LEGACY_TRUST = {"conservative": "t1", "standard": "t2", "lenient": "t3"}


def _section(role: str) -> str:
    return "gpu" if str(role) == "base" else str(role)


def card_schema_version(values: dict, role: str) -> int:
    """读卡段 schema_version；缺省视为 1（旧格式）。非法值也按 1 处理。"""
    raw = (values.get(_section(role)) or {}).get("schema_version")
    try:
        version = int(str(raw).strip())
    except (TypeError, ValueError):
        return 1
    return version if version > 0 else 1


def _trust_updates(values: dict, section: str) -> tuple[dict[str, str], list[str]]:
    old = values.get(section) or {}
    updates: dict[str, str] = {}
    notes: list[str] = []
    raw = str(old.get("trust") or "").strip().lower()
    if raw in _LEGACY_TRUST:
        updates["trust"] = _LEGACY_TRUST[raw]
        notes.append("trust:%s→%s" % (raw, updates["trust"]))
    if raw == "custom":
        base = str(old.get("trust_base") or "").strip().lower()
        if base in _LEGACY_TRUST:
            updates["trust_base"] = _LEGACY_TRUST[base]
        elif base not in ("t1", "t2", "t3", "t4"):
            updates["trust_base"] = "t2"
        overrides: dict[str, int] = {}
        if not str(old.get("trust_overrides") or "").strip():
            for key, value in old.items():
                if not key.startswith("limit_") or value in (None, ""):
                    continue
                name = key[len("limit_"):]
                try:
                    count = int(str(value).strip())
                except (TypeError, ValueError):
                    continue
                overrides[name] = max(0, min(999, count))
        if overrides:
            updates["trust_overrides"] = json.dumps(overrides, ensure_ascii=False, sort_keys=True)
            notes.append("limit_*→trust_overrides")
    if str(old.get("trust_ask") or "").strip():
        updates["trust_ask"] = ""
        notes.append("trust_ask 清空（不再参与判定）")
    return updates, notes


def plan_card_migrations(values: dict, roles: Iterable[str]) -> dict[str, dict[str, str]]:
    """返回需要写入卡段的更新；没有变化返回空 dict。"""
    plan: dict[str, dict[str, str]] = {}
    for role in roles:
        section = _section(role)
        current = values.get(section)
        if not isinstance(current, dict):
            continue
        updates, _ = _trust_updates(values, section)
        version = card_schema_version(values, role)
        if version < CARD_SCHEMA_VERSION:
            updates["schema_version"] = str(CARD_SCHEMA_VERSION)
        if updates:
            plan[section] = updates
    return plan


def migration_notes(values: dict, roles: Iterable[str]) -> list[str]:
    out = []
    for role in roles:
        section = _section(role)
        if not isinstance(values.get(section), dict):
            continue
        _, notes = _trust_updates(values, section)
        version = card_schema_version(values, role)
        if version < CARD_SCHEMA_VERSION:
            notes.append("%s: schemaVersion %d→%d" % (section, version, CARD_SCHEMA_VERSION))
        out.extend("%s: %s" % (section, note) for note in notes)
    return out


def migrate_cards(values: dict, roles: Iterable[str], *,
                  update_fn: Callable[[dict[str, dict[str, str]]], None],
                  backup_fn: Callable[[], None] | None = None) -> dict[str, Any]:
    """应用迁移；先备份再写。失败不吞异常，保持旧配置可回滚。"""
    plan = plan_card_migrations(values, roles)
    if not plan:
        return {"changed": False, "sections": [], "notes": []}
    notes = migration_notes(values, roles)
    if backup_fn is not None:
        backup_fn()
    update_fn(plan)
    return {"changed": True, "sections": sorted(plan), "notes": notes,
            "schemaVersion": CARD_SCHEMA_VERSION}


def card_schema_record(values: dict, role: str) -> dict[str, Any]:
    """给状态/API 的最小 schema 描述，不复制完整卡片字段。"""
    section = _section(role)
    raw = values.get(section) or {}
    version = card_schema_version(values, role)
    return {
        "schemaVersion": version,
        "supportedVersion": CARD_SCHEMA_VERSION,
        "needsMigration": version < CARD_SCHEMA_VERSION,
        "compatible": version <= CARD_SCHEMA_VERSION,
        "source": str(raw.get("tools_source") or "tlh"),
        "fields": sorted(k for k in raw if isinstance(k, str)),
    }
