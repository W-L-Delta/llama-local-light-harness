# -*- coding: utf-8 -*-
"""模型卡配置迁移计划：信任、limit_*、工具引用别名与五维字段（纯函数）。

由 ``core.config_schema`` 的兼容入口调用；只读输入，不写配置、不读取凭据值。
旧卡转五维时固定 source=tlh / mode=custom，并把旧档位的有效清单显式写入
tools_custom，保证自定义/MCP 工具不会静默进入标准/办公/代码工具面。
"""
from __future__ import annotations

import json
from typing import Any, Callable, Iterable

from core.config_schema import CARD_SCHEMA_VERSION, _section, card_schema_probe
from core.config_schema import _number as _schema_number

_LEGACY_TRUST = {"conservative": "t1", "standard": "t2", "lenient": "t3"}
_TIER_IDS = ("tier1", "tier2", "tier3")
_TIER_LEGACY = _TIER_IDS + ("custom",)
_TOOL_LEVELS = ("off", "read", "write", "full")


def _canonical_tool(name: Any) -> str:
    """旧工具名 → 当前稳定名；目录不可用时退回已知别名表。"""
    text = str(name or "").strip()
    if not text:
        return ""
    try:
        from tools_catalog import canonical_tool_name
        return canonical_tool_name(text)
    except Exception:  # noqa: BLE001 - 迁移计划不应因可选目录导入失败而崩
        return {"grep": "search_text", "search_codebase": "search_text"}.get(text, text)


def _catalog_sets() -> tuple[set[str], set[str]]:
    try:
        from tools_catalog import BY_NAME, META_TOOLS
        return set(BY_NAME), set(META_TOOLS)
    except Exception:  # noqa: BLE001
        return set(), set()


def _tool_kind(name: str, *, context: str = "tlh") -> str:
    """工具引用的来源分类：alias/builtin/meta/custom/mcp/invalid。"""
    text = str(name or "").strip()
    if not text:
        return "invalid"
    if _canonical_tool(text) != text and context != "mcp":
        return "alias"
    if context == "mcp":
        return "mcp" if text.startswith("mcp__") else "invalid"
    if text.startswith("custom_"):
        return "custom"
    if text.startswith("mcp__"):
        return "mcp"
    builtin, meta = _catalog_sets()
    if text in meta:
        return "meta"
    if text in builtin:
        return "builtin"
    return "invalid"


def _number(value: Any) -> int | None:
    return _schema_number(value)


# ---------------------------------------------------------------------------
# 信任字段
# ---------------------------------------------------------------------------
def _override_alias(raw: Any) -> tuple[str | None, list[str], list[str], list[dict]]:
    """把已有 trust_overrides 里的旧工具名改成稳定名。

    返回 (new_text_or_None, notes, warnings, refs)。非 JSON/非对象不改写。
    """
    notes: list[str] = []
    warnings: list[str] = []
    refs: list[dict] = []
    parsed: Any = raw
    if not isinstance(raw, dict):
        text = str(raw or "").strip()
        if not text:
            return None, notes, warnings, refs
        try:
            parsed = json.loads(text)
        except ValueError:
            warnings.append("trust_overrides 不是合法 JSON，未改写（读侧按空覆盖处理）")
            return None, notes, warnings, refs
    if not isinstance(parsed, dict):
        warnings.append("trust_overrides 不是 JSON 对象，未改写（读侧按空覆盖处理）")
        return None, notes, warnings, refs

    out: dict[str, Any] = {}
    source: dict[str, str] = {}
    canonical_keys: set[str] = set()
    changed = False
    for key, value in parsed.items():
        name = str(key)
        canon = _canonical_tool(name)
        kind = _tool_kind(name)
        ref = {"field": "trust_overrides", "old": name, "new": canon, "kind": kind}
        if canon == name:
            if canon in out and out[canon] != value:
                warnings.append(
                    "trust_overrides 新旧工具名冲突：%s 与 %s，保留新名 %s"
                    % (source.get(canon), name, canon))
                changed = True
            out[canon] = value
            source[canon] = name
            canonical_keys.add(canon)
            ref["status"] = "kept"
            refs.append(ref)
            continue
        if canon in out:
            changed = True
            existing = out[canon]
            if existing != value:
                if canon in canonical_keys:
                    warnings.append(
                        "trust_overrides 新旧工具名冲突：%s 与 %s，保留新名 %s"
                        % (source.get(canon), name, canon))
                else:
                    old_num, new_num = _number(existing), _number(value)
                    if old_num is not None and new_num is not None:
                        out[canon] = min(old_num, new_num)
                        warnings.append(
                            "trust_overrides 旧别名值冲突：%s，%s 取较小值 %d"
                            % (name, canon, out[canon]))
                    else:
                        warnings.append(
                            "trust_overrides 旧别名值冲突：%s，%s 保留原值"
                            % (name, canon))
            ref["status"] = "deduplicated"
            refs.append(ref)
            continue
        out[canon] = value
        source[canon] = name
        changed = True
        notes.append("trust_overrides: %s→%s" % (name, canon))
        ref["status"] = "renamed"
        refs.append(ref)
    if not changed:
        return None, notes, warnings, refs
    text = json.dumps(out, ensure_ascii=False, sort_keys=True)
    return text, notes, warnings, refs


def _limit_updates(old: dict, notes: list[str], warnings: list[str],
                   refs: list[dict]) -> dict[str, int]:
    """旧 custom 卡的 limit_* → trust_overrides；别名合并时取较小值。"""
    overrides: dict[str, int] = {}
    canonical_keys: set[str] = set()
    for key, value in old.items():
        if not str(key).startswith("limit_") or value in (None, ""):
            continue
        raw_name = str(key)[len("limit_"):]
        if not raw_name:
            continue
        name = _canonical_tool(raw_name)
        kind = _tool_kind(raw_name)
        count = _number(value)
        ref = {"field": str(key), "old": raw_name, "new": name, "kind": kind}
        if count is None:
            warnings.append("旧 %s 值不是整数，未迁移" % key)
            ref["status"] = "unresolved"
            refs.append(ref)
            continue
        count = max(0, min(999, count))
        if name == raw_name:
            if name in overrides and overrides[name] != count:
                warnings.append(
                    "旧 %s 与新名字 %s 冲突：保留新名 %s 的值 %d"
                    % (key, name, name, count))
            overrides[name] = count
            canonical_keys.add(name)
            ref["status"] = "kept"
            refs.append(ref)
            continue
        if name in overrides:
            if overrides[name] != count:
                if name in canonical_keys:
                    warnings.append(
                        "旧 %s 与新名字 %s 冲突：保留新名 %s 的值 %d"
                        % (key, name, name, overrides[name]))
                else:
                    overrides[name] = min(overrides[name], count)
                    warnings.append(
                        "旧 %s 与新名字 %s 冲突：取较小值 %d"
                        % (key, name, overrides[name]))
            ref["status"] = "deduplicated"
        else:
            overrides[name] = count
            ref["status"] = "renamed"
        refs.append(ref)
    return overrides


def _orphan_limit_refs(old: dict, warnings: list[str], refs: list[dict]) -> None:
    """未被消费的旧 limit_* 别名键：读侧不用，update_conf 也不能删除，只提示。"""
    for key, value in old.items():
        key = str(key)
        if not key.startswith("limit_") or value in (None, ""):
            continue
        raw_name = key[len("limit_"):]
        name = _canonical_tool(raw_name)
        if name == raw_name:
            continue
        refs.append({"field": key, "old": raw_name, "new": name,
                     "kind": "alias", "status": "unresolved"})
        warnings.append(
            "旧 %s 仍保留在配置中（无法自动删除；已有 trust_overrides 或 trust 非 custom 时不生效）" % key)


def _trust_detail(values: dict, section: str) -> dict[str, Any]:
    old = values.get(section) if isinstance(values, dict) else None
    old = old if isinstance(old, dict) else {}
    updates: dict[str, str] = {}
    notes: list[str] = []
    warnings: list[str] = []
    refs: list[dict] = []
    raw = str(old.get("trust") or "").strip().lower()
    if raw and raw not in _LEGACY_TRUST and raw not in ("t1", "t2", "t3", "t4", "custom"):
        warnings.append("trust 值无效（%s），未自动改写（读侧按推荐档/T2 兜底）" % raw)
    if raw in _LEGACY_TRUST:
        updates["trust"] = _LEGACY_TRUST[raw]
        notes.append("trust:%s→%s" % (raw, updates["trust"]))
    if raw == "custom":
        base = str(old.get("trust_base") or "").strip().lower()
        if base in _LEGACY_TRUST:
            updates["trust_base"] = _LEGACY_TRUST[base]
        elif base not in ("t1", "t2", "t3", "t4"):
            updates["trust_base"] = "t2"
        existing_raw = old.get("trust_overrides")
        has_existing = bool(str(existing_raw or "").strip()) or isinstance(existing_raw, dict)
        if not has_existing:
            overrides = _limit_updates(old, notes, warnings, refs)
            if overrides:
                updates["trust_overrides"] = json.dumps(
                    overrides, ensure_ascii=False, sort_keys=True)
                notes.append("limit_*→trust_overrides")
        else:
            _orphan_limit_refs(old, warnings, refs)
    # 已有 trust_overrides 无论当前 trust 档位都迁移工具别名（不改变其它键）
    text, alias_notes, alias_warnings, alias_refs = _override_alias(
        old.get("trust_overrides"))
    if text is not None:
        updates["trust_overrides"] = text
    notes.extend(alias_notes)
    warnings.extend(alias_warnings)
    refs.extend(alias_refs)
    if raw != "custom":
        _orphan_limit_refs(old, warnings, refs)
    if str(old.get("trust_ask") or "").strip():
        updates["trust_ask"] = ""
        notes.append("trust_ask 清空（不再参与判定）")
    return {"updates": updates, "notes": notes, "warnings": warnings, "refs": refs}


# ---------------------------------------------------------------------------
# 工具字段
# ---------------------------------------------------------------------------
def _parse_tokens(raw: Any) -> list[str] | None:
    if isinstance(raw, str):
        parts = raw.split(",")
    elif isinstance(raw, (list, tuple, set, frozenset)):
        parts = list(raw)
    else:
        return None
    out: list[str] = []
    for part in parts:
        text = str(part or "").strip()
        if text:
            out.append(text)
    return out


def _migrate_tool_tokens(raw: Any, *, field: str, context: str = "tlh",
                         aliases: bool = True) -> dict[str, Any]:
    """解析并迁移一个工具名单字段（不修改输入）。"""
    tokens = _parse_tokens(raw)
    if tokens is None:
        return {"tokens": None, "changed": False, "refs": [], "warnings": [],
                "badType": raw is not None}
    refs: list[dict] = []
    warnings: list[str] = []
    out: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        new = _canonical_tool(token) if aliases and context != "mcp" else token
        kind = _tool_kind(token, context=context)
        status = "renamed" if new != token else "kept"
        ref = {"field": field, "old": token, "new": new, "kind": kind,
               "status": status}
        if kind == "invalid":
            ref["status"] = "unresolved"
            warnings.append(
                "%s 引用了不在当前目录的%s：%s（无法自动处理，原值保留）"
                % (field, " MCP 工具" if context == "mcp" else "工具", token))
        elif kind == "meta":
            warnings.append("%s 中的 meta 工具 %s 不参与勾选（读侧自动附带，原值保留）"
                            % (field, token))
            ref["status"] = "ignored"
        if new in seen:
            ref["status"] = "deduplicated"
            warnings.append("%s 中 %s 重复（按稳定名 %s 去重）" % (field, token, new))
            refs.append(ref)
            continue
        seen.add(new)
        out.append(new)
        refs.append(ref)
    return {"tokens": out, "changed": out != tokens, "refs": refs,
            "warnings": warnings, "badType": False}


def _tier_names(tier: str) -> tuple[str, ...]:
    try:
        from tools_catalog import tier_tool_names
        return tuple(tier_tool_names(tier))
    except Exception:  # noqa: BLE001
        return ()


def _tool_detail(values: dict, section: str, *, suggested_tier: str | None = None
                 ) -> dict[str, Any]:
    old = values.get(section) if isinstance(values, dict) else None
    old = old if isinstance(old, dict) else {}
    updates: dict[str, str] = {}
    notes: list[str] = []
    warnings: list[str] = []
    references: list[dict] = []
    has_new = bool(str(old.get("tools_source") or "").strip()
                   or str(old.get("tools_mode") or "").strip())

    # 1) tools_custom：别名、去重；MCP 稳定 ID 移到 tools_mcp
    tc = _migrate_tool_tokens(old.get("tools_custom"), field="tools_custom")
    references.extend(tc["refs"])
    warnings.extend(tc["warnings"])
    tc_tokens = tc["tokens"] if tc["tokens"] is not None else []
    tc_bad = bool(tc["badType"])
    if tc_bad:
        warnings.append("tools_custom 类型不是字符串或列表，跳过该字段的自动迁移")
    for ref in tc["refs"]:
        if ref["old"] != ref["new"]:
            notes.append("tools_custom: %s→%s" % (ref["old"], ref["new"]))

    # 2) tools_mcp：只识别 MCP 稳定 ID，不改名
    tm = _migrate_tool_tokens(old.get("tools_mcp"), field="tools_mcp",
                              context="mcp", aliases=False)
    references.extend(tm["refs"])
    warnings.extend(tm["warnings"])
    tm_tokens = tm["tokens"] if tm["tokens"] is not None else []
    tm_bad = bool(tm["badType"])
    if not tm_bad and tm["changed"]:
        updates["tools_mcp"] = ",".join(tm_tokens)

    # 3) 把 tools_custom 里的 mcp__ 引用搬到 tools_mcp（不丢 ID）
    mcp_tokens = [t for t in tc_tokens if t.startswith("mcp__")]
    if mcp_tokens and not tm_bad:
        merged_mcp = list(tm_tokens)
        for token in mcp_tokens:
            if token not in merged_mcp:
                merged_mcp.append(token)
        tc_keep = [t for t in tc_tokens if not t.startswith("mcp__")]
        if merged_mcp != tm_tokens:
            updates["tools_mcp"] = ",".join(merged_mcp)
        if tc_keep != tc_tokens:
            updates["tools_custom"] = ",".join(tc_keep)
        for ref in references:
            if ref["field"] == "tools_custom" and ref["kind"] == "mcp" \
                    and ref["old"] in mcp_tokens and ref["status"] == "kept":
                ref["note"] = "tools_custom→tools_mcp"
        notes.append("tools_custom 的 MCP 引用→tools_mcp: %s" % ",".join(mcp_tokens))
    else:
        tc_keep = list(tc_tokens)
        if mcp_tokens and tm_bad:
            warnings.append("tools_mcp 类型不合法，tools_custom 中的 MCP 引用保留原字段")
    if not tc_bad and (tc["changed"] or tc_keep != tc_tokens):
        updates["tools_custom"] = ",".join(tc_keep)

    # 4) tools_allowed：旧展示字段也做别名迁移（读侧不使用，但保留引用）
    ta = _migrate_tool_tokens(old.get("tools_allowed"), field="tools_allowed")
    references.extend(ta["refs"])
    warnings.extend(ta["warnings"])
    if ta["badType"]:
        warnings.append("tools_allowed 类型不是字符串或列表，跳过该字段的自动迁移")
    if ta["tokens"] is not None and ta["changed"]:
        updates["tools_allowed"] = ",".join(ta["tokens"])
    for ref in ta["refs"]:
        if ref["old"] != ref["new"]:
            notes.append("tools_allowed: %s→%s" % (ref["old"], ref["new"]))

    # 5) 旧卡（没有 tools_source/tools_mode）尝试写五维字段，保持有效面不变
    raw_tier = str(old.get("tools_tier") or "").strip().lower()
    raw_source = str(old.get("tools_source") or "").strip().lower()
    raw_mode = str(old.get("tools_mode") or "").strip().lower()
    if has_new:
        if raw_source and raw_source not in ("tlh", "mcp"):
            warnings.append("tools_source 值无效（%s），未自动改写（读侧按 tlh 兜底）" % raw_source)
        if raw_mode and raw_mode not in ("standard", "office", "code", "custom"):
            warnings.append("tools_mode 值无效（%s），未自动改写（读侧按默认用途包兜底）" % raw_mode)
    if raw_tier and raw_tier not in _TIER_LEGACY:
        warnings.append("tools_tier 值无效（%s），未自动改写（读侧按推荐档兜底）" % raw_tier)
    tier = raw_tier if raw_tier in _TIER_LEGACY else None
    if tier is None and suggested_tier in _TIER_LEGACY:
        tier = str(suggested_tier)
    converted = False
    has_tool_refs = any(key in old for key in
                        ("tools_tier", "tools_custom", "tools_allowed", "tools_mcp"))
    if not has_new and has_tool_refs:
        if tier is None:
            warnings.append(
                "缺少有效 tools_tier 且没有推荐档位：保留旧工具字段（读侧继续按推荐档计算），未转为五维")
        else:
            blocked = False
            if tc_bad:
                blocked = True
                warnings.append("tools_custom 类型不合法，保留旧工具字段，未转为五维")
            if tier != "custom" and not blocked:
                allowed = set(_tier_names(tier))
                extras = [t for t in tc_keep if t not in allowed]
                if extras:
                    blocked = True
                    warnings.append(
                        "tools_custom 含 %d 个不在旧档位有效面内的引用（%s）：转为五维会改变工具面或丢失引用，已保留旧字段并仅迁移别名"
                        % (len(extras), ",".join(extras[:5])))
            if not blocked:
                if tier == "custom":
                    desired = list(tc_keep)
                else:
                    desired = list(_tier_names(tier))
                if desired != tc_keep or "tools_custom" in updates:
                    updates["tools_custom"] = ",".join(desired)
                updates["tools_source"] = "tlh"
                updates["tools_mode"] = "custom"
                if tier in _TIER_IDS:
                    if raw_tier != tier:
                        updates["tools_tier"] = tier
                else:
                    want = suggested_tier if suggested_tier in _TIER_IDS else "tier2"
                    if raw_tier != want:
                        updates["tools_tier"] = want
                # 旧卡 tools_level 缺省时回落 [tools] level；五维卡缺省是 off，必须显式写出
                old_level = str(old.get("tools_level") or "").strip().lower()
                global_level = ""
                tools_section = values.get("tools") if isinstance(values, dict) else None
                if isinstance(tools_section, dict):
                    global_level = str(tools_section.get("level") or "").strip().lower()
                resolved = old_level if old_level in _TOOL_LEVELS else (
                    global_level if global_level in _TOOL_LEVELS else "off")
                if old_level not in _TOOL_LEVELS or old_level != resolved:
                    updates["tools_level"] = resolved
                converted = True
                notes.append("tools_*: 旧工具字段→五维（source=tlh, mode=custom, tools_custom=%d 项）"
                             % len(desired))

    return {
        "updates": updates, "notes": notes, "warnings": warnings,
        "refs": references, "converted": converted,
        "hasNewSchema": has_new, "tier": tier,
    }


# ---------------------------------------------------------------------------
# 合并计划
# ---------------------------------------------------------------------------
def card_migration_detail(values: dict, role: str, *,
                          suggested_tier: str | None = None) -> dict[str, Any]:
    """单张卡的完整迁移细节（计划、注释、警告、引用）。只读，不写配置。"""
    section = _section(role)
    probe = card_schema_probe(values, role)
    current = values.get(section) if isinstance(values, dict) else None
    updates: dict[str, str] = {}
    notes: list[str] = []
    warnings: list[str] = []
    refs: list[dict] = []
    if not isinstance(current, dict):
        warnings.append("卡段 [%s] 不是映射，跳过自动迁移" % section)
        return {
            "role": role, "section": section, "probe": probe, "updates": {},
            "notes": [], "warnings": warnings, "refs": [], "converted": False,
            "hasNewSchema": False,
            "schema": {"old": probe["version"], "new": probe["version"],
                       "changed": False},
        }
    version = int(probe["version"])
    if probe["future"]:
        warnings.append(
            "schemaVersion %s 高于支持的 %d，未自动迁移（compatible=false）"
            % (probe["raw"], CARD_SCHEMA_VERSION))
        return {
            "role": role, "section": section, "probe": probe, "updates": {},
            "notes": [], "warnings": warnings, "refs": [], "converted": False,
            "hasNewSchema": bool(str(current.get("tools_source") or "").strip()
                                 or str(current.get("tools_mode") or "").strip()),
            "schema": {"old": version, "new": version, "changed": False},
        }
    if probe["present"] and not probe["valid"]:
        warnings.append(
            "schema_version 值无效（%s），按旧格式 1 处理并迁移" % (probe["raw"] or "空"))
    if version < CARD_SCHEMA_VERSION:
        updates["schema_version"] = str(CARD_SCHEMA_VERSION)
        notes.append("%s: schemaVersion %d→%d" % (section, version, CARD_SCHEMA_VERSION))
    trust = _trust_detail(values, section)
    tool = _tool_detail(values, section, suggested_tier=suggested_tier)
    updates.update(trust["updates"])
    updates.update(tool["updates"])
    if version < CARD_SCHEMA_VERSION:
        updates["schema_version"] = str(CARD_SCHEMA_VERSION)
    notes.extend(trust["notes"])
    notes.extend(tool["notes"])
    warnings.extend(trust["warnings"])
    warnings.extend(tool["warnings"])
    refs.extend(trust["refs"])
    refs.extend(tool["refs"])
    schema_changed = "schema_version" in updates
    return {
        "role": role, "section": section, "probe": probe, "updates": updates,
        "notes": notes, "warnings": warnings, "refs": refs,
        "converted": bool(tool["converted"]),
        "hasNewSchema": bool(tool["hasNewSchema"]),
        "schema": {
            "old": version,
            "new": CARD_SCHEMA_VERSION if schema_changed else version,
            "changed": schema_changed,
        },
    }


def _tier_hint(suggested_tiers: dict | None, role: str) -> str | None:
    if not isinstance(suggested_tiers, dict):
        return None
    value = str(suggested_tiers.get(role) or "").strip().lower()
    return value or None


def plan_card_migrations(values: dict, roles: Iterable[str], *,
                         suggested_tiers: dict | None = None
                         ) -> dict[str, dict[str, str]]:
    """返回需要写入卡段的更新；没有变化返回空 dict。"""
    plan: dict[str, dict[str, str]] = {}
    for role in roles:
        detail = card_migration_detail(
            values, str(role), suggested_tier=_tier_hint(suggested_tiers, str(role)))
        if detail["updates"]:
            plan[detail["section"]] = dict(detail["updates"])
    return plan


def migration_notes(values: dict, roles: Iterable[str], *,
                    suggested_tiers: dict | None = None) -> list[str]:
    out: list[str] = []
    for role in roles:
        detail = card_migration_detail(
            values, str(role), suggested_tier=_tier_hint(suggested_tiers, str(role)))
        out.extend(detail["notes"])
    return out


def migrate_cards(values: dict, roles: Iterable[str], *,
                  update_fn: Callable[[dict[str, dict[str, str]]], None],
                  backup_fn: Callable[[], Any] | None = None,
                  backup_check_fn: Callable[[Any], None] | None = None,
                  verify_fn: Callable[[dict[str, dict[str, str]]], Any] | None = None,
                  suggested_tiers: dict | None = None) -> dict[str, Any]:
    """应用迁移；先备份并核验再写。失败不吞异常，保持旧配置可回滚。"""
    plan = plan_card_migrations(values, roles, suggested_tiers=suggested_tiers)
    if not plan:
        return {"changed": False, "sections": [], "notes": []}
    notes = migration_notes(values, roles, suggested_tiers=suggested_tiers)
    backup_result = None
    if backup_fn is not None:
        backup_result = backup_fn()
        if backup_check_fn is not None:
            backup_check_fn(backup_result)
    update_fn(plan)
    out: dict[str, Any] = {
        "changed": True, "sections": sorted(plan), "notes": notes,
        "schemaVersion": CARD_SCHEMA_VERSION,
    }
    if verify_fn is not None:
        out["verification"] = verify_fn(plan)
    return out
