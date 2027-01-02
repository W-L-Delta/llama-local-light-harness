# -*- coding: utf-8 -*-
"""模型卡配置 schema 版本与一次性迁移入口（设计 §15.4）。

只做显式迁移：调用方提供备份/写入回调，不自动改运行中的配置文件。
旧三档信任、limit_*、旧工具别名与五维工具字段的细节在
``core.config_migration_plan``；预检/核验在 ``core.config_migration``。
本模块保留 P0 的公开函数与常量，供读侧和既有调用方兼容。
"""
from __future__ import annotations

import copy
from typing import Any, Callable, Iterable

CARD_SCHEMA_VERSION = 2


def _section(role: str) -> str:
    return "gpu" if str(role) == "base" else str(role)


def _number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def card_schema_probe(values: dict, role: str) -> dict[str, Any]:
    """读侧/迁移共用的 schema 探测：不抛异常，坏类型按旧格式 1 处理。"""
    section = _section(role)
    raw_section = values.get(section) if isinstance(values, dict) else None
    if not isinstance(raw_section, dict):
        return {
            "section": section, "sectionValid": False, "present": False,
            "raw": "", "valid": True, "version": 1,
            "future": False, "compatible": True, "reason": "section-not-mapping",
        }
    present = "schema_version" in raw_section
    raw = raw_section.get("schema_version")
    text = str(raw).strip() if raw is not None else ""
    if not present or text == "":
        return {
            "section": section, "sectionValid": True, "present": False,
            "raw": "", "valid": True, "version": 1,
            "future": False, "compatible": True, "reason": "",
        }
    number = _number(raw)
    if number is None or number <= 0:
        return {
            "section": section, "sectionValid": True, "present": True,
            "raw": text, "valid": False, "version": 1,
            "future": False, "compatible": True,
            "reason": "invalid-version",
        }
    return {
        "section": section, "sectionValid": True, "present": True,
        "raw": text, "valid": True, "version": number,
        "future": number > CARD_SCHEMA_VERSION,
        "compatible": number <= CARD_SCHEMA_VERSION,
        "reason": "future-version" if number > CARD_SCHEMA_VERSION else "",
    }


def card_schema_version(values: dict, role: str) -> int:
    """读卡段 schema_version；缺省/非法/非正数按 1，未来版本原样返回。"""
    return int(card_schema_probe(values, role)["version"])


def card_migration_detail(values: dict, role: str, *,
                          suggested_tier: str | None = None) -> dict[str, Any]:
    """单张卡的迁移细节（委托迁移计划模块，保持旧导入路径可用）。"""
    from core import config_migration_plan

    return config_migration_plan.card_migration_detail(
        values, role, suggested_tier=suggested_tier)


def plan_card_migrations(values: dict, roles: Iterable[str], *,
                         suggested_tiers: dict | None = None
                         ) -> dict[str, dict[str, str]]:
    """返回需要写入卡段的更新；没有变化返回空 dict。"""
    from core import config_migration_plan

    return config_migration_plan.plan_card_migrations(
        values, roles, suggested_tiers=suggested_tiers)


def migration_notes(values: dict, roles: Iterable[str], *,
                    suggested_tiers: dict | None = None) -> list[str]:
    from core import config_migration_plan

    return config_migration_plan.migration_notes(
        values, roles, suggested_tiers=suggested_tiers)


def migrate_cards(values: dict, roles: Iterable[str], *,
                  update_fn: Callable[[dict[str, dict[str, str]]], None],
                  backup_fn: Callable[[], Any] | None = None,
                  backup_check_fn: Callable[[Any], None] | None = None,
                  verify_fn: Callable[[dict[str, dict[str, str]]], Any] | None = None,
                  suggested_tiers: dict | None = None) -> dict[str, Any]:
    """应用迁移；先备份并核验再写。失败不吞异常，保持旧配置可回滚。"""
    from core import config_migration_plan

    return config_migration_plan.migrate_cards(
        values, roles, update_fn=update_fn, backup_fn=backup_fn,
        backup_check_fn=backup_check_fn, verify_fn=verify_fn,
        suggested_tiers=suggested_tiers)


def card_schema_record(values: dict, role: str) -> dict[str, Any]:
    """给状态/API 的最小 schema 描述，不复制完整卡片字段。"""
    section = _section(role)
    raw = values.get(section) if isinstance(values, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    version = card_schema_version(values, role)
    return {
        "schemaVersion": version,
        "supportedVersion": CARD_SCHEMA_VERSION,
        "needsMigration": version < CARD_SCHEMA_VERSION,
        "compatible": version <= CARD_SCHEMA_VERSION,
        "source": str(raw.get("tools_source") or "tlh"),
        "fields": sorted(k for k in raw if isinstance(k, str)),
    }


def snapshot_values(values: dict) -> dict:
    """配置快照（深拷贝），供迁移前后完整性核验。"""
    return copy.deepcopy(values) if isinstance(values, dict) else {}
