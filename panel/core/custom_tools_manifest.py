# -*- coding: utf-8 -*-
"""自定义工具 manifest（tool.json v1）校验：字段、范围、标签词表与写入声明。

纯函数，不读写磁盘、不执行代码。常量与 schema 校验在 ``core.custom_tools_schema``；
校验通过后返回归一化 manifest（引擎维护的 version/时间字段由调用方覆盖）。
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from core.custom_tools_schema import (
    ALLOWED_MODES,
    DEFAULT_OUTPUT_CHARS,
    DEFAULT_TIMEOUT_MS,
    MANIFEST_FIELDS,
    MAX_DESCRIPTION_CHARS,
    MAX_DISPLAY_NAME_CHARS,
    MAX_OUTPUT_CHARS,
    MAX_TIER,
    MAX_TIMEOUT_MS,
    MIN_OUTPUT_CHARS,
    MIN_TIER,
    MIN_TIMEOUT_MS,
    NAME_PREFIX,
    NAME_RE,
    PARAM_NAME_RE,
    PERMISSION,
    SCHEMA_VERSION,
    CustomToolError,
    _join_errors,
    params_schema_errors,
)
from core.tool_relations import (
    builtin_tool_names,
    normalize_exclusive_group,
    normalize_overlaps,
)
from core.custom_tools_policy import (
    DEFAULT_MEMORY_MB,
    MAX_MEMORY_MB,
    MIN_MEMORY_MB,
    SANDBOX_PROFILES,
    default_sandbox_profile,
)

__all__ = ["validate_manifest"]


# ---------------------------------------------------------------------------
# manifest 校验
# ---------------------------------------------------------------------------
def _text_errors(value: Any, field: str, *, max_chars: int, allow_newline: bool) -> tuple[str, str]:
    if not isinstance(value, str):
        return "", f"{field} 必须是字符串"
    text = value.strip()
    if len(text) > max_chars:
        return text, f"{field} 过长（上限 {max_chars} 字符）"
    for ch in text:
        if ch == "\x00" or (ord(ch) < 32 and not (allow_newline and ch in "\n\t")):
            return text, f"{field} 不能包含控制字符" + ("（仅允许换行/制表符）" if allow_newline else "")
    return text, ""


def validate_manifest(data: Any, *, dir_slug: str | None = None,
                      reserved: Sequence[str] = (),
                      known_names: Sequence[str] | None = None) -> dict[str, Any]:
    """校验 tool.json 内容并返回归一化 manifest；有错误时抛 ``CustomToolError``。"""
    errors: list[dict[str, str]] = []

    def add(field: str, message: str) -> None:
        errors.append({"field": field, "message": message})

    if not isinstance(data, Mapping):
        raise CustomToolError("tool.json 顶层必须是 JSON 对象", field="tool.json",
                              code="invalid_manifest")
    reserved_set = {str(name) for name in reserved}
    for key in sorted(str(item) for item in data):
        if key not in MANIFEST_FIELDS:
            add(key, f"不支持的字段 {key!r}（v1 只接受 {'/'.join(sorted(MANIFEST_FIELDS))}）")

    raw_schema = data.get("schema")
    if isinstance(raw_schema, bool) or raw_schema != SCHEMA_VERSION:
        add("schema", "schema 必须是整数 1（当前只支持 manifest v1）")

    name = ""
    slug: str | None = None
    raw_name = data.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        add("name", "name 不能为空")
    else:
        name = raw_name.strip()
        if not NAME_RE.match(name):
            add("name", "name 必须是 custom_<slug>（前缀 custom_ 后接小写字母、数字、下划线，"
                        "slug 最长 48 字符）")
        else:
            slug = name[len(NAME_PREFIX):]
            if dir_slug is not None and slug != dir_slug:
                add("name", f"name 必须与所在目录名一致（目录 {dir_slug} 对应 name 应为 custom_{dir_slug}）")
            if name in reserved_set:
                add("name", f"name 与内置工具冲突，不能覆盖内置工具：{name}")

    display_name = name
    raw_display = data.get("display_name")
    if raw_display is not None:
        display_text, err = _text_errors(raw_display, "display_name",
                                         max_chars=MAX_DISPLAY_NAME_CHARS, allow_newline=False)
        if err:
            add("display_name", err)
        elif not display_text:
            add("display_name", "display_name 不能为空")
        else:
            display_name = display_text

    description = ""
    raw_desc = data.get("description")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        add("description", "description（中文描述）不能为空，要写清何时用、何时不用")
    else:
        description, err = _text_errors(raw_desc, "description",
                                       max_chars=MAX_DESCRIPTION_CHARS, allow_newline=True)
        if err:
            add("description", err)
    description_en = ""
    raw_desc_en = data.get("description_en", "")
    if raw_desc_en is not None:
        description_en, err = _text_errors(raw_desc_en, "description_en",
                                           max_chars=MAX_DESCRIPTION_CHARS, allow_newline=True)
        if err:
            add("description_en", err)
    if not description_en and description:
        description_en = description

    params: dict[str, Any] = {"type": "object", "properties": {}}
    raw_params = data.get("params")
    if raw_params is not None:
        schema_errors = params_schema_errors(raw_params)
        if schema_errors:
            for item in schema_errors:
                add("params", item)
        else:
            params = json.loads(json.dumps(raw_params, ensure_ascii=False, allow_nan=False))

    exclusive_group = ""
    raw_group = data.get("exclusive_group")
    group, group_errors = normalize_exclusive_group(raw_group)
    if group_errors:
        for item in group_errors:
            add("exclusive_group", item)
    else:
        exclusive_group = group

    raw_overlaps = data.get("overlaps")
    overlaps, overlap_errors = normalize_overlaps(raw_overlaps, self_name=name)
    for item in overlap_errors:
        add("overlaps", item)
    reference_names = {str(item) for item in (known_names or ()) if str(item)}
    reference_names.update(str(item) for item in reserved)
    reference_names.update(builtin_tool_names())
    if name:
        reference_names.add(name)
    for entry in overlaps:
        if entry["with"] not in reference_names:
            add("overlaps", f"overlaps 引用了不存在的工具 {entry['with']}")

    raw_permission = data.get("permission", PERMISSION)
    if not isinstance(raw_permission, str) or raw_permission.strip().lower() != PERMISSION:
        add("permission", "permission 只能是 full：自定义代码需要 full 权限与逐次确认；"
                          "工作区只读由 sandbox_profile=readonly 控制，不能在 manifest 里自降权限")

    modes: list[str] = []
    min_tier = MIN_TIER
    raw_suggested = data.get("suggested", {})
    if raw_suggested is None:
        raw_suggested = {}
    if not isinstance(raw_suggested, Mapping):
        add("suggested", "suggested 必须是对象 {modes: [...], min_tier: 1..3}")
    else:
        for key in raw_suggested:
            if key not in ("modes", "min_tier"):
                add("suggested", f"suggested 不支持字段 {key!r}（只接受 modes/min_tier）")
        raw_modes = raw_suggested.get("modes", [])
        if raw_modes is None:
            raw_modes = []
        if not isinstance(raw_modes, (list, tuple)):
            add("suggested.modes", "suggested.modes 必须是用途标签列表")
        else:
            for mode in raw_modes:
                if not isinstance(mode, str) or mode not in ALLOWED_MODES:
                    add("suggested.modes",
                        f"未知用途标签 {mode!r}；只能引用已有词表 {' / '.join(ALLOWED_MODES)}")
                elif mode not in modes:
                    modes.append(mode)
        raw_tier = raw_suggested.get("min_tier", MIN_TIER)
        if (isinstance(raw_tier, bool) or not isinstance(raw_tier, int)
                or not (MIN_TIER <= raw_tier <= MAX_TIER)):
            add("suggested.min_tier", "suggested.min_tier 必须是 1..3 的整数")
        else:
            min_tier = raw_tier

    timeout_ms = DEFAULT_TIMEOUT_MS
    raw_timeout = data.get("timeout_ms", DEFAULT_TIMEOUT_MS)
    if (isinstance(raw_timeout, bool) or not isinstance(raw_timeout, int)
            or not (MIN_TIMEOUT_MS <= raw_timeout <= MAX_TIMEOUT_MS)):
        add("timeout_ms", f"timeout_ms 必须是 {MIN_TIMEOUT_MS}..{MAX_TIMEOUT_MS} 的整数")
    else:
        timeout_ms = raw_timeout

    output_chars = DEFAULT_OUTPUT_CHARS
    raw_output = data.get("output_chars", DEFAULT_OUTPUT_CHARS)
    if (isinstance(raw_output, bool) or not isinstance(raw_output, int)
            or not (MIN_OUTPUT_CHARS <= raw_output <= MAX_OUTPUT_CHARS)):
        add("output_chars", f"output_chars 必须是 {MIN_OUTPUT_CHARS}..{MAX_OUTPUT_CHARS} 的整数")
    else:
        output_chars = raw_output

    enabled = True
    raw_enabled = data.get("enabled", True)
    if not isinstance(raw_enabled, bool):
        add("enabled", "enabled 必须是 true/false")
    else:
        enabled = raw_enabled

    write_params: list[str] = []
    wants_snapshot = False
    raw_writes = data.get("writes", {})
    if raw_writes is None:
        raw_writes = {}
    if isinstance(raw_writes, (list, tuple)):
        raw_writes = {"params": list(raw_writes)}
    if not isinstance(raw_writes, Mapping):
        add("writes", "writes 必须是对象 {params: [...], snapshot: false}")
    else:
        for key in raw_writes:
            if key not in ("params", "snapshot"):
                add("writes", f"writes 不支持字段 {key!r}（只接受 params/snapshot）")
        raw_write_params = raw_writes.get("params", [])
        if raw_write_params is None:
            raw_write_params = []
        if not isinstance(raw_write_params, (list, tuple)):
            add("writes.params", "writes.params 必须是参数名列表")
        else:
            for pname in raw_write_params:
                if not isinstance(pname, str) or not PARAM_NAME_RE.match(pname):
                    add("writes.params", f"writes.params 里的参数名不合法：{pname!r}")
                elif pname not in write_params:
                    write_params.append(pname)
        raw_snap = raw_writes.get("snapshot", False)
        if not isinstance(raw_snap, bool):
            add("writes.snapshot", "writes.snapshot 必须是 true/false")
        else:
            wants_snapshot = raw_snap
        props = params.get("properties") if isinstance(params.get("properties"), Mapping) else {}
        for pname in write_params:
            if pname not in props:
                add("writes.params", f"writes.params 引用了不存在的顶层参数：{pname}")

    declared_profile = data.get("sandbox_profile")
    if declared_profile is None:
        sandbox_profile = default_sandbox_profile(write_params, wants_snapshot)
    elif (isinstance(declared_profile, str)
          and declared_profile.strip().lower() in SANDBOX_PROFILES):
        sandbox_profile = declared_profile.strip().lower()
    else:
        add("sandbox_profile",
            "sandbox_profile 只能是 readonly（工作区只读、私有临时目录可写、禁网）或 "
            "workspace（工作区可写）；缺省时声明了写入的工具为 workspace，否则为 readonly")
        sandbox_profile = default_sandbox_profile(write_params, wants_snapshot)
    if sandbox_profile == "readonly" and (write_params or wants_snapshot):
        add("sandbox_profile",
            "只读档案不能声明 writes.params 或 writes.snapshot；需要写工作区请显式设为 workspace")

    memory_mb = DEFAULT_MEMORY_MB
    raw_memory = data.get("memory_mb", DEFAULT_MEMORY_MB)
    if (isinstance(raw_memory, bool) or not isinstance(raw_memory, int)
            or not (MIN_MEMORY_MB <= raw_memory <= MAX_MEMORY_MB)):
        add("memory_mb", f"memory_mb 必须是 {MIN_MEMORY_MB}..{MAX_MEMORY_MB} 的整数（单位 MiB）")
    else:
        memory_mb = raw_memory

    version = 1
    raw_version = data.get("version", 1)
    if isinstance(raw_version, bool) or not isinstance(raw_version, int) or raw_version < 1:
        add("version", "version 必须是 >=1 的整数（由引擎维护）")
    else:
        version = raw_version
    timestamps: dict[str, str] = {}
    for key in ("created_at", "updated_at"):
        raw_ts = data.get(key, "")
        if raw_ts is None:
            raw_ts = ""
        if not isinstance(raw_ts, str) or len(raw_ts) > 64:
            add(key, f"{key} 必须是不超过 64 字符的时间字符串（由引擎维护）")
        else:
            timestamps[key] = raw_ts

    if errors:
        raise CustomToolError(
            _join_errors(errors),
            field=errors[0]["field"], code="invalid_manifest", errors=errors)
    return {
        "schema": SCHEMA_VERSION,
        "name": name,
        "display_name": display_name,
        "description": description,
        "description_en": description_en,
        "params": params,
        "permission": PERMISSION,
        "suggested": {"modes": modes, "min_tier": min_tier},
        "timeout_ms": timeout_ms,
        "output_chars": output_chars,
        "enabled": enabled,
        "writes": {"params": write_params, "snapshot": wants_snapshot},
        "sandbox_profile": sandbox_profile,
        "memory_mb": memory_mb,
        "exclusive_group": exclusive_group,
        "overlaps": overlaps,
        "version": version,
        "created_at": timestamps.get("created_at", ""),
        "updated_at": timestamps.get("updated_at", ""),
    }
