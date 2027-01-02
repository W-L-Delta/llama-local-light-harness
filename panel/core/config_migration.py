# -*- coding: utf-8 -*-
"""配置迁移预检、差异展示与迁移后完整性核验。

只读配置快照，不写配置、不解析任何凭据值；apply 的备份/写入由路由层注入。
迁移 API 的旧字段（plan/notes/sections/…）由 ``core.config_schema`` 保持兼容，
本模块只产出供控制台展示的 cards/tools/warnings 与 verification。
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Iterable

from core.config_migration_plan import (
    _parse_tokens,
    card_migration_detail,
    migration_notes,
    plan_card_migrations,
)
from core.config_schema import (
    CARD_SCHEMA_VERSION,
    card_schema_probe,
    card_schema_version,
    snapshot_values,
)

_TIERS = ("tier1", "tier2", "tier3")
_MODES = ("standard", "office", "code", "custom")
_SOURCES = ("tlh", "mcp")
_LEVELS = ("off", "read", "write", "full")


class MigrationError(ValueError):
    """迁移失败（备份核验/写入/结构），消息可直接展示，不含凭据值。"""

    def __init__(self, message: str, code: str = "migration_failed") -> None:
        super().__init__(message)
        self.code = code


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _display(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set, frozenset)):
        return ",".join(str(item) for item in value)
    if isinstance(value, dict):
        try:
            import json
            return json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def default_records(extra_records: Iterable[dict] | None = None
                    ) -> tuple[list[dict], bool, str]:
    """内置目录 + 自定义/MCP 来源记录；返回 (records, 外部来源是否可核验, 错误)。

    只读目录/缓存，不连接 MCP server、不执行自定义工具代码。
    """
    records: list[dict] = []
    try:
        from tools_catalog import surface_records
        records = list(surface_records())
    except Exception:  # noqa: BLE001
        records = []
    if extra_records is not None:
        try:
            records.extend(list(extra_records))
            return records, True, ""
        except Exception as exc:  # noqa: BLE001
            return records, False, "%s: %s" % (type(exc).__name__, exc)
    try:
        from core import source_runtime
        records.extend(list(source_runtime.external_records()))
        return records, True, ""
    except Exception as exc:  # noqa: BLE001 - 来源坏了仍要能预览内置工具面
        return records, False, "%s: %s" % (type(exc).__name__, exc)


def _legacy_tier(values: dict, section: str, section_values: dict,
                 suggested_tier: str | None) -> str | None:
    raw_tier = str(section_values.get("tools_tier") or "").strip().lower()
    if raw_tier in _TIERS or raw_tier == "custom":
        return raw_tier
    if suggested_tier in _TIERS or suggested_tier == "custom":
        return str(suggested_tier)
    return None


def _effective_permission(values: dict, section_values: dict) -> str:
    card = str(section_values.get("tools_level") or "").strip().lower()
    if card in _LEVELS:
        return card
    tools = values.get("tools") if isinstance(values, dict) else None
    if isinstance(tools, dict):
        glob = str(tools.get("level") or "").strip().lower()
        if glob in _LEVELS:
            return glob
    return "off"


def _surface_trust(section_values: dict) -> str:
    try:
        from core.tool_card import legacy_trust_id
        return legacy_trust_id(section_values.get("trust"))
    except Exception:  # noqa: BLE001
        return "t2"


def _effective_dims(values: dict, section_values: dict,
                    suggested_tier: str | None) -> dict[str, Any] | None:
    """把卡段配置还原成五维解析输入（与 modelcards_fields/view 读侧同口径）。"""
    section_has_new = bool(str(section_values.get("tools_source") or "").strip()
                           or str(section_values.get("tools_mode") or "").strip())
    if section_has_new:
        raw_source = str(section_values.get("tools_source") or "").strip().lower()
        source = raw_source if raw_source in _SOURCES else "tlh"
        raw_mode = str(section_values.get("tools_mode") or "").strip().lower()
        raw_tier = str(section_values.get("tools_tier") or "").strip().lower()
        if raw_mode in _MODES:
            mode = raw_mode
        else:
            mode = "custom" if raw_tier == "custom" else "standard"
        if raw_tier in _TIERS:
            tier = raw_tier
        elif suggested_tier in _TIERS:
            tier = str(suggested_tier)
        else:
            tier = "tier2"
        try:
            from tools_catalog import normalize_custom_tools
            from core.tool_card import parse_names
            custom = list(normalize_custom_tools(section_values.get("tools_custom")))
            extra_custom = [name for name in normalize_custom_tools(
                section_values.get("tools_custom_extra"))
                if name.startswith("custom_")]
            mcp = parse_names(section_values.get("tools_mcp"))
        except Exception:  # noqa: BLE001
            custom, extra_custom, mcp = [], [], []
        return {
            "source": source, "mode": mode, "tier": tier,
            "trust": _surface_trust(section_values),
            "permission": _effective_permission(values, section_values),
            "custom_tools": custom, "extra_custom_tools": extra_custom,
            "mcp_tools": mcp,
        }
    tier = _legacy_tier(values, section_values.get("_section") or "", section_values,
                        suggested_tier)
    if tier is None:
        return None
    try:
        from tools_catalog import tier_tool_names
        allowed = list(tier_tool_names(tier, section_values.get("tools_custom") or ""))
    except Exception:  # noqa: BLE001
        return None
    return {
        "source": "tlh", "mode": "custom",
        "tier": tier if tier in _TIERS else "",
        "trust": _surface_trust(section_values),
        "permission": _effective_permission(values, section_values),
        "custom_tools": allowed, "mcp_tools": [],
    }


def _surface_names(values: dict, section_values: dict, suggested_tier: str | None,
                   records: list[dict]) -> tuple[list[str] | None, str]:
    if not isinstance(section_values, dict):
        return None, "卡段不是映射"
    data = dict(section_values)
    data["_section"] = ""
    dims = _effective_dims(values, data, suggested_tier)
    if dims is None:
        return None, "缺少有效 tools_tier 且没有推荐档位"
    try:
        from core.tool_surface import resolve_tool_surface
        surface = resolve_tool_surface(dims, dims.get("permission") or "off", records)
        return list(surface.tool_names), ""
    except Exception as exc:  # noqa: BLE001 - 预览不能因坏卡段崩
        return None, "%s: %s" % (type(exc).__name__, exc)


def _override_keys(raw: Any) -> list[str]:
    import json
    parsed: Any = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return []
    if not isinstance(parsed, dict):
        return []
    return [str(key) for key in parsed]


def _ids_in_section(section_values: dict) -> tuple[set[str], set[str]]:
    custom: set[str] = set()
    mcp: set[str] = set()
    if not isinstance(section_values, dict):
        return custom, mcp
    tokens: list[str] = []
    for field in ("tools_custom", "tools_allowed", "tools_mcp"):
        parsed = _parse_tokens(section_values.get(field))
        if parsed:
            tokens.extend(parsed)
    tokens.extend(_override_keys(section_values.get("trust_overrides")))
    for token in tokens:
        if token.startswith("custom_"):
            custom.add(token)
        elif token.startswith("mcp__"):
            mcp.add(token)
    return custom, mcp


def _external_available(records: list[dict]) -> tuple[set[str], set[str]]:
    custom: set[str] = set()
    mcp: set[str] = set()
    for record in records or ():
        if not isinstance(record, dict):
            continue
        name = str(record.get("name") or "")
        source = str(record.get("source") or "tlh")
        if name.startswith("custom_") and source == "tlh":
            custom.add(name)
        elif name.startswith("mcp__") and source == "mcp":
            mcp.add(name)
    return custom, mcp


def _stable_groups(before_ids: set[str], after_ids: set[str], avail: set[str],
                   external_known: bool) -> dict[str, Any]:
    return {
        "ids": sorted(after_ids),
        "preserved": sorted(before_ids & after_ids),
        "removed": sorted(before_ids - after_ids),
        "added": sorted(after_ids - before_ids),
        "missing": sorted(name for name in after_ids
                          if external_known and name not in avail),
    }


def _tools_report(role: str, section: str, old_section: dict, after_section: dict,
                  detail: dict, values: dict, suggested: str | None,
                  records: list[dict], external_known: bool,
                  external_error: str) -> dict[str, Any]:
    references: list[dict] = []
    extras: list[str] = []
    custom_avail, mcp_avail = _external_available(records)
    missing_seen: set[str] = set()
    for raw in detail.get("refs") or ():
        ref = dict(raw)
        ref["role"] = role
        ref["section"] = section
        kind = str(ref.get("kind") or "")
        name = str(ref.get("new") or "")
        if kind == "custom" and external_known and name not in custom_avail:
            ref["status"] = "unresolved"
            if name not in missing_seen:
                missing_seen.add(name)
                extras.append("自定义工具引用 %s 当前不在可用来源目录（稳定 ID 保留）" % name)
        elif kind == "mcp" and external_known and name not in mcp_avail:
            ref["status"] = "unresolved"
            if name not in missing_seen:
                missing_seen.add(name)
                extras.append("MCP 工具引用 %s 当前不在可用来源目录（稳定 ID 保留）" % name)
        references.append(ref)

    before_custom, before_mcp = _ids_in_section(old_section)
    after_custom, after_mcp = _ids_in_section(after_section)
    tool_custom = {"before": sorted(before_custom), "after": sorted(after_custom)}
    tool_mcp = {"before": sorted(before_mcp), "after": sorted(after_mcp)}
    custom = _stable_groups(before_custom, after_custom, custom_avail, external_known)
    mcp = _stable_groups(before_mcp, after_mcp, mcp_avail, external_known)
    if custom["removed"]:
        extras.append("迁移会丢失自定义工具稳定 ID：%s" % ",".join(custom["removed"]))
    if mcp["removed"]:
        extras.append("迁移会丢失 MCP 工具稳定 ID：%s" % ",".join(mcp["removed"]))
    if not external_known and (before_custom or before_mcp or after_custom or after_mcp):
        extras.append("无法读取自定义/MCP 来源目录，稳定 ID 可用性未核验（引用按原样保留）%s"
                      % (("：" + external_error) if external_error else ""))

    before_names, before_err = _surface_names(
        values, old_section, suggested, records)
    after_names, after_err = _surface_names(
        values, after_section, suggested, records)
    known = before_names is not None and after_names is not None
    if known:
        added = sorted(set(after_names) - set(before_names))
        removed = sorted(set(before_names) - set(after_names))
        changed = added != [] or removed != []
        if changed:
            extras.append("有效工具面将变化：新增 [%s]；移除 [%s]"
                          % (",".join(added), ",".join(removed)))
        surface = {
            "before": before_names, "after": after_names,
            "changed": changed, "added": added, "removed": removed,
            "known": True,
            "message": ("工具面将变化：新增 %s；移除 %s" % (added, removed)) if changed
            else "工具面不变",
        }
    else:
        surface = {
            "before": None, "after": None, "changed": None,
            "added": [], "removed": [], "known": False,
            "message": "无法确定有效工具面：%s；%s"
                       % (before_err or "未知", after_err or "未知"),
        }

    injected: list[str] = []
    after_dims = _effective_dims(values, dict(after_section, _section=""), suggested)
    if known and after_dims is not None:
        external_ids = after_custom | after_mcp
        face = (after_dims.get("source") == "mcp"
                or after_dims.get("mode") == "custom")
        if not face:
            injected = sorted(external_ids & set(after_names or []))
            if injected:
                extras.append("迁移会把自定义/MCP 工具静默注入标准/办公/代码工具面：%s"
                              % ",".join(injected))

    aliases = [ref for ref in references if ref.get("kind") == "alias"]
    invalid = [ref for ref in references if ref.get("kind") == "invalid"]
    unresolved = [ref for ref in references if ref.get("status") == "unresolved"]
    warnings = list(dict.fromkeys(list(detail.get("warnings") or []) + extras))
    return {
        "cardKind": "five-dim" if detail.get("hasNewSchema") else "legacy",
        "converted": bool(detail.get("converted")),
        "references": references,
        "aliases": aliases,
        "renamed": [ref for ref in references if ref.get("old") != ref.get("new")],
        "deleted": invalid,
        "invalid": invalid,
        "unresolved": unresolved,
        "custom": custom,
        "mcp": mcp,
        "stableIds": {"custom": tool_custom, "mcp": tool_mcp},
        "surface": surface,
        "injectedExternal": injected,
        "warnings": warnings,
    }


def _aggregate_tools(card_tools: list[dict]) -> dict[str, Any]:
    references: list[dict] = []
    warnings: list[str] = []
    injected: list[str] = []
    stable = {
        "custom": {"ids": [], "preserved": [], "removed": [], "added": [], "missing": []},
        "mcp": {"ids": [], "preserved": [], "removed": [], "added": [], "missing": []},
    }
    for tools in card_tools:
        references.extend(tools.get("references") or [])
        warnings.extend(tools.get("warnings") or [])
        injected.extend(tools.get("injectedExternal") or [])
        for kind in ("custom", "mcp"):
            for key in ("ids", "preserved", "removed", "added", "missing"):
                stable[kind][key].extend((tools.get(kind) or {}).get(key) or [])
    for kind in ("custom", "mcp"):
        for key in ("ids", "preserved", "removed", "added", "missing"):
            stable[kind][key] = sorted(set(stable[kind][key]))
    return {
        "references": references,
        "aliases": [ref for ref in references if ref.get("kind") == "alias"],
        "renamed": [ref for ref in references if ref.get("old") != ref.get("new")],
        "deleted": [ref for ref in references if ref.get("kind") == "invalid"],
        "invalid": [ref for ref in references if ref.get("kind") == "invalid"],
        "unresolved": [ref for ref in references
                       if ref.get("status") == "unresolved"],
        "custom": stable["custom"],
        "mcp": stable["mcp"],
        "injectedExternal": sorted(set(injected)),
        "warnings": list(dict.fromkeys(warnings)),
    }


def preflight(values: dict, roles: Iterable[str], *,
              suggested_tiers: dict | None = None,
              records: list[dict] | None = None,
              external_known: bool | None = None,
              external_error: str = "") -> dict[str, Any]:
    """只读预检：返回 plan/notes/cards/tools/warnings（不写配置）。"""
    values = values if isinstance(values, dict) else {}
    tier_map = suggested_tiers if isinstance(suggested_tiers, dict) else {}
    role_list = list(dict.fromkeys(str(role) for role in roles))
    if records is None:
        records, known, error = default_records()
        if external_known is None:
            external_known = known
        if not external_error:
            external_error = error
    else:
        records = [item for item in records if isinstance(item, dict)]
        if external_known is None:
            external_known = True
    plan = plan_card_migrations(values, role_list, suggested_tiers=tier_map)
    notes = migration_notes(values, role_list, suggested_tiers=tier_map)
    cards: list[dict[str, Any]] = []
    all_tools: list[dict] = []
    top_warnings: list[str] = []
    for role in role_list:
        suggested = str(tier_map.get(role) or "").strip().lower() or None
        detail = card_migration_detail(values, role, suggested_tier=suggested)
        section = detail["section"]
        old_section = values.get(section) if isinstance(values.get(section), dict) else {}
        updates = detail.get("updates") or {}
        after_section = copy.deepcopy(old_section)
        after_section.update({str(key): str(value) for key, value in updates.items()})
        fields = [
            {"key": str(key), "old": _display(old_section.get(key, "")),
             "new": _display(updates[key])}
            for key in sorted(updates)
        ]
        tools = _tools_report(
            role, section, old_section, after_section, detail, values, suggested,
            records, bool(external_known), external_error)
        card_warnings = list(dict.fromkeys(
            list(detail.get("warnings") or []) + list(tools.get("warnings") or [])))
        probe = detail.get("probe") or {}
        card = {
            "role": role, "section": section,
            "oldSchemaVersion": detail["schema"]["old"],
            "newSchemaVersion": detail["schema"]["new"],
            "schemaChanged": bool(detail["schema"]["changed"]),
            "schemaVersionRaw": str(probe.get("raw") or ""),
            "schemaVersionPresent": bool(probe.get("present")),
            "schemaVersionValid": bool(probe.get("valid")),
            "schemaSupportedVersion": CARD_SCHEMA_VERSION,
            "schemaCompatible": bool(probe.get("compatible")),
            "fields": fields,
            "warnings": card_warnings,
            "tools": tools,
        }
        cards.append(card)
        all_tools.append(tools)
        top_warnings.extend("%s: %s" % (role, item) for item in card_warnings)
    aggregate = _aggregate_tools(all_tools)
    aggregate["byRole"] = {card["role"]: card["tools"] for card in cards}
    return {
        "plan": plan,
        "notes": notes,
        "cards": cards,
        "tools": aggregate,
        "warnings": list(dict.fromkeys(top_warnings)),
    }


def _has_secret_ref(value: Any) -> bool:
    text = str(value or "")
    return "secret://" in text or "secret:" in text


def verify_after(before_values: dict, after_values: dict,
                 plan: dict[str, dict[str, str]], roles: Iterable[str], *,
                 suggested_tiers: dict | None = None) -> dict[str, Any]:
    """迁移后核验：字段落盘、schema 达标、幂等、未计划字段与密钥引用不变。"""
    errors: list[str] = []
    before = snapshot_values(before_values)
    after = after_values if isinstance(after_values, dict) else {}
    plan = plan if isinstance(plan, dict) else {}
    role_list = list(dict.fromkeys(str(role) for role in roles))

    applied_ok = True
    for section, items in plan.items():
        target = after.get(section)
        if not isinstance(target, dict):
            applied_ok = False
            errors.append("迁移后缺少卡段 [%s]" % section)
            continue
        for key, want in (items or {}).items():
            got = target.get(key, "")
            if str(got) != str(want):
                applied_ok = False
                errors.append("字段未按计划写入：%s.%s" % (section, key))

    schema_ok = True
    for role in role_list:
        probe = card_schema_probe(before, role)
        section = probe.get("section") or ""
        if not probe.get("sectionValid"):
            continue
        if probe.get("future"):
            got = card_schema_version(after, role)
            if got != probe["version"]:
                schema_ok = False
                errors.append("未来版本卡段的 schemaVersion 被改动：%s" % section)
            continue
        got = card_schema_version(after, role)
        if got != CARD_SCHEMA_VERSION:
            schema_ok = False
            errors.append("schemaVersion 未达到 %d：%s（当前 %d）"
                          % (CARD_SCHEMA_VERSION, section, got))

    remaining = plan_card_migrations(after, role_list,
                                     suggested_tiers=suggested_tiers)
    idempotent = not remaining
    if remaining:
        errors.append("迁移后仍有待迁移字段：%s" % ",".join(sorted(remaining)))

    planned = {(section, key) for section, items in plan.items()
               for key in (items or {})}
    untouched_ok = True
    for section in set(before) | set(after):
        before_section = before.get(section)
        after_section = after.get(section)
        b = before_section if isinstance(before_section, dict) else {}
        a = after_section if isinstance(after_section, dict) else {}
        for key in set(b) | set(a):
            if (section, key) in planned:
                continue
            if b.get(key) != a.get(key):
                untouched_ok = False
                errors.append("迁移改动了未计划字段：%s.%s" % (section, key))

    secrets_ok = True
    secret_fields = 0
    for section in set(before) | set(after):
        before_section = before.get(section)
        after_section = after.get(section)
        b = before_section if isinstance(before_section, dict) else {}
        a = after_section if isinstance(after_section, dict) else {}
        for key in set(b) | set(a):
            if not _has_secret_ref(b.get(key)):
                continue
            secret_fields += 1
            if (section, key) in planned:
                if str(b.get(key)) != str(a.get(key)):
                    secrets_ok = False
                    errors.append("迁移修改了密钥引用字段：%s.%s" % (section, key))
            elif b.get(key) != a.get(key):
                secrets_ok = False
                errors.append("迁移改变了密钥引用字段：%s.%s" % (section, key))

    checks = {
        "fieldsApplied": applied_ok, "schemaVersion": schema_ok,
        "idempotent": idempotent, "untouchedFieldsPreserved": untouched_ok,
        "secretReferencesPreserved": secrets_ok,
    }
    return {
        "performed": True, "ok": not errors, "errors": errors,
        "checks": checks, "secretRefFields": secret_fields,
    }


def verify_backup_file(path: Any, original_bytes: bytes | None) -> tuple[bool, str]:
    """备份文件可核验：存在、可读，且（有迁移前字节时）内容逐字节一致。"""
    target = Path(str(path or ""))
    if not str(path or "").strip():
        return False, "备份函数未返回备份文件路径，无法核验"
    if not target.is_file():
        return False, "备份文件不存在：%s" % target
    try:
        data = target.read_bytes()
    except OSError as exc:
        return False, "备份文件无法读取：%s" % exc
    if original_bytes is not None and data != original_bytes:
        return False, "备份内容与迁移前配置不一致：%s" % target
    return True, ""
