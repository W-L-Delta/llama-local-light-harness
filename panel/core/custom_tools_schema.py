# -*- coding: utf-8 -*-
"""自定义工具契约（设计 §7.1 / §8.4 / §14.2 第 8 条）：manifest 校验、表单生成与 schema 估算。

这里只放纯函数：不读写磁盘、不执行代码、不启动沙箱。数据目录、原子保存与执行分别在
``core.custom_tools`` 与 ``core.custom_tools_exec``。编写工具的一方称“作者”或“操作者”，
调用工具的一方称“调用方”。

manifest（tool.json）v1 字段：

- ``schema``: 固定整数 1；
- ``name``: ``custom_<slug>``（强命名空间；slug 只允许小写字母、数字、下划线）；
- ``display_name`` / ``description`` / ``description_en``；
- ``params``: 顶层 ``type=object`` 的 JSON Schema；
- ``permission``: 只允许 ``full``（仍按任意代码与逐次确认；工作区只读由 ``sandbox_profile`` 决定）；
- ``suggested``: ``{modes: [standard|office|code], min_tier: 1..3}``；
- ``timeout_ms`` / ``output_chars`` / ``enabled``；
- ``writes``: ``{params: [参数名], snapshot: bool}``（写入路径参数声明；``snapshot`` 为真时
  真实调用前自动快照已存在目标，路径按声明解析且只在工作区内）；
- ``sandbox_profile``: 执行档案 ``readonly``（工作区只读、私有临时目录可写、禁网）或
  ``workspace``（工作区可写）；缺省时声明了写入的工具为 ``workspace``，否则为 ``readonly``；
- ``memory_mb``: 子进程内存配额（MiB，128..4096，缺省 512）；
- ``version`` / ``created_at`` / ``updated_at``（引擎维护；作者填写会在保存时被覆盖）。
- ``exclusive_group``: 可选互斥组标签（同组成员声明必须成对出现）；
- ``overlaps``: 可选重叠提醒；字符串列表或 ``{with, reason}`` 列表。
"""
from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from core.tool_surface import BUILTIN_MODES
from core.custom_tools_policy import DEFAULT_MEMORY_MB, default_sandbox_profile

SCHEMA_VERSION = 1
NAME_PREFIX = "custom_"
SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
NAME_RE = re.compile(r"^custom_[a-z][a-z0-9_]{0,47}$")
PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")

ALLOWED_MODES = tuple(BUILTIN_MODES)  # standard / office / code
MIN_TIER, MAX_TIER = 1, 3
PERMISSION = "full"
DEFAULT_TIMEOUT_MS, MIN_TIMEOUT_MS, MAX_TIMEOUT_MS = 30000, 100, 60000
DEFAULT_OUTPUT_CHARS, MIN_OUTPUT_CHARS, MAX_OUTPUT_CHARS = 8000, 200, 50000
# 设计 §7.1：四档免询问均为 0（每次调用都询问）；顺序与 panel/trust.py 的
# TOOL_TRUST_COUNTS 一致，接入信任/免询问逻辑时直接登记即可。
TRUST_COUNTS = (0, 0, 0, 0)

MAX_DISPLAY_NAME_CHARS = 60
MAX_DESCRIPTION_CHARS = 4000
MAX_MANIFEST_BYTES = 128 * 1024
MAX_CODE_BYTES = 512 * 1024
MAX_SCHEMA_CHARS = 20000
MAX_ARGS_BYTES = 256 * 1024
MAX_SCHEMA_DEPTH = 8
MAX_PROPERTIES = 64

MANIFEST_FIELDS = frozenset({
    "schema", "name", "display_name", "description", "description_en", "params",
    "permission", "suggested", "timeout_ms", "output_chars", "enabled", "writes",
    "sandbox_profile", "memory_mb",
    "exclusive_group", "overlaps", "version", "created_at", "updated_at",
})
TOP_SCHEMA_FIELDS = frozenset({
    "type", "properties", "required", "additionalProperties", "description", "title",
    "$schema", "$id", "definitions", "$defs",
})
JSON_TYPES = ("string", "number", "integer", "boolean", "object", "array", "null")
FORM_TYPES = {
    "text": "string", "string": "string", "textarea": "string",
    "number": "number", "float": "number",
    "integer": "integer", "int": "integer",
    "boolean": "boolean", "bool": "boolean", "truefalse": "boolean", "checkbox": "boolean",
}


class CustomToolError(ValueError):
    """自定义工具契约错误；``code`` 供 HTTP/CLI 映射，``errors`` 是可读字段级清单。"""

    def __init__(self, message: str, *, field: str = "", code: str = "invalid",
                 errors: Sequence[Mapping[str, Any]] | None = None):
        super().__init__(message)
        self.field = field
        self.code = code
        self.errors = (
            [dict(item) for item in errors] if errors
            else [{"field": field or "tool.json", "message": message}]
        )


def _join_errors(errors: Sequence[Mapping[str, Any]]) -> str:
    parts = []
    for item in errors:
        field = str(item.get("field") or "")
        message = str(item.get("message") or "")
        parts.append(f"{field}：{message}" if field else message)
    return "；".join(parts)


# ---------------------------------------------------------------------------
# 名称与 slug
# ---------------------------------------------------------------------------
def validate_slug(raw: Any) -> str:
    if not isinstance(raw, str):
        raise CustomToolError("slug 必须是字符串", field="slug", code="invalid_name")
    slug = raw.strip()
    if not SLUG_RE.match(slug):
        raise CustomToolError(
            "slug 只能是小写字母、数字、下划线，以字母开头，最长 48 字符（例如 wordcount）",
            field="slug", code="invalid_name")
    if slug.startswith(NAME_PREFIX):
        raise CustomToolError("slug 不能以 custom_ 开头（会与完整工具名前缀混淆）",
                              field="slug", code="invalid_name")
    return slug


def tool_name_for_slug(slug: Any) -> str:
    return NAME_PREFIX + validate_slug(slug)


def slug_for_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name.strip()):
        raise CustomToolError(
            "工具名必须是 custom_<slug>：前缀 custom_ 后接小写字母、数字、下划线，slug 最长 48 字符",
            field="name", code="invalid_name")
    return name.strip()[len(NAME_PREFIX):]


def normalize_name_input(raw: Any) -> str:
    """作者入口：接受 ``foo`` 或 ``custom_foo``，统一成 ``custom_foo``。"""
    if not isinstance(raw, str) or not raw.strip():
        raise CustomToolError("工具名不能为空", field="name", code="invalid_name")
    text = raw.strip()
    if text.startswith(NAME_PREFIX):
        return NAME_PREFIX + slug_for_name(text)
    return NAME_PREFIX + validate_slug(text)


# ---------------------------------------------------------------------------
# 参数 JSON Schema 校验
# ---------------------------------------------------------------------------
def _type_names(raw: Any) -> list[str] | None:
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list) and raw and all(isinstance(item, str) for item in raw):
        return list(raw)
    return None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_json_value(value: Any) -> bool:
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
        return True
    except (TypeError, ValueError):
        return False


def _check_schema_node(node: Any, path: str, errors: list[str], depth: int) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        errors.append(f"{path}: 嵌套超过 {MAX_SCHEMA_DEPTH} 层")
        return
    if not isinstance(node, Mapping):
        errors.append(f"{path}: 必须是 JSON Schema 对象")
        return
    raw_type = node.get("type")
    if raw_type is not None:
        names = _type_names(raw_type)
        if names is None:
            errors.append(f"{path}.type: 必须是 JSON Schema 类型字符串或非空列表")
        else:
            for name in names:
                if name not in JSON_TYPES:
                    errors.append(f"{path}.type: 未知类型 {name!r}（可用 {'/'.join(JSON_TYPES)}）")
    for key in ("description", "title"):
        if key in node and not isinstance(node[key], str):
            errors.append(f"{path}.{key}: 必须是字符串")
    if "enum" in node:
        enum = node["enum"]
        if not isinstance(enum, list) or not enum:
            errors.append(f"{path}.enum: 必须是非空列表")
        elif not all(_is_json_value(item) for item in enum):
            errors.append(f"{path}.enum: 只能包含合法 JSON 值")
    if "default" in node and not _is_json_value(node["default"]):
        errors.append(f"{path}.default: 只能是合法 JSON 值")
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if key in node and not _is_number(node[key]):
            errors.append(f"{path}.{key}: 必须是有限数字")
    for key in ("minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"):
        if key in node and not _is_nonneg_int(node[key]):
            errors.append(f"{path}.{key}: 必须是非负整数")
    props = node.get("properties")
    if props is not None:
        if not isinstance(props, Mapping):
            errors.append(f"{path}.properties: 必须是对象")
            props = None
        else:
            if len(props) > MAX_PROPERTIES:
                errors.append(f"{path}.properties: 属性太多（上限 {MAX_PROPERTIES}）")
            for pname, pnode in props.items():
                if not isinstance(pname, str) or not PARAM_NAME_RE.match(pname):
                    errors.append(
                        f"{path}.properties: 属性名不合法：{pname!r}"
                        "（字母/数字/下划线/连字符，字母或下划线开头）")
                _check_schema_node(pnode, f"{path}.properties.{pname}", errors, depth + 1)
    required = node.get("required")
    if required is not None:
        if not isinstance(required, list) or not all(isinstance(item, str) for item in required):
            errors.append(f"{path}.required: 必须是字符串列表")
        else:
            if len(set(required)) != len(required):
                errors.append(f"{path}.required: 不能有重复项")
            if isinstance(props, Mapping):
                for name in required:
                    if name not in props:
                        errors.append(f"{path}.required: 引用了不存在的属性 {name!r}")
    if "items" in node:
        _check_schema_node(node["items"], f"{path}.items", errors, depth + 1)
    extra = node.get("additionalProperties")
    if extra is not None and not isinstance(extra, bool):
        _check_schema_node(extra, f"{path}.additionalProperties", errors, depth + 1)
    for defs_key in ("definitions", "$defs"):
        defs = node.get(defs_key)
        if defs is not None:
            if not isinstance(defs, Mapping):
                errors.append(f"{path}.{defs_key}: 必须是对象")
            else:
                for dname, dnode in defs.items():
                    _check_schema_node(dnode, f"{path}.{defs_key}.{dname}", errors, depth + 1)


def params_schema_errors(schema: Any) -> list[str]:
    """检查参数 schema 的结构与常见关键字；返回可读错误列表（空 = 通过）。"""
    errors: list[str] = []
    if not isinstance(schema, Mapping):
        return ["params 必须是 JSON 对象（顶层 type=object 的 JSON Schema）"]
    if schema.get("type") != "object":
        errors.append('params 顶层 type 必须是 "object"')
    for key in schema:
        if key not in TOP_SCHEMA_FIELDS:
            errors.append(f"params 顶层不支持字段 {key!r}（只接受 {'/'.join(sorted(TOP_SCHEMA_FIELDS))}）")
    if "$schema" in schema and not isinstance(schema["$schema"], str):
        errors.append("params.$schema: 必须是字符串")
    if "$id" in schema and not isinstance(schema["$id"], str):
        errors.append("params.$id: 必须是字符串")
    _check_schema_node(schema, "params", errors, 0)
    if not _is_json_value(schema):
        errors.append("params 必须是纯 JSON（不能包含 NaN/Infinity 或自定义对象）")
    try:
        size = len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")))
    except (TypeError, ValueError):
        size = 0
    if size > MAX_SCHEMA_CHARS:
        errors.append(f"params 过大（{size} 字符，上限 {MAX_SCHEMA_CHARS} 字符）")
    return errors


def validate_params_schema(schema: Any) -> dict[str, Any]:
    """校验并返回一份与入参脱钩的纯 JSON schema 副本。"""
    errors = params_schema_errors(schema)
    if errors:
        raise CustomToolError(
            "；".join(errors[:4]) + ("…" if len(errors) > 4 else ""),
            field="params", code="invalid_schema",
            errors=[{"field": "params", "message": item} for item in errors])
    return json.loads(json.dumps(schema, ensure_ascii=False, allow_nan=False))


# ---------------------------------------------------------------------------
# 简单表单 → JSON Schema（以及反向辅助）
# ---------------------------------------------------------------------------
def form_to_params_schema(items: Any) -> dict[str, Any]:
    """把简单输入项生成参数 JSON Schema。

    每项：``{name, type, required, description, default}``；type 取 text/string、number、
    integer、boolean（也接受 textarea/bool/truefalse 等别名）。必填项按出现顺序进 required。
    """
    if isinstance(items, Mapping):
        items = items.get("items")
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise CustomToolError("参数输入项必须是列表", field="form", code="invalid_form")
    properties: dict[str, dict[str, Any]] = {}
    required: list[str] = []
    for index, item in enumerate(items):
        label = f"第 {index + 1} 项"
        if not isinstance(item, Mapping):
            raise CustomToolError(f"{label}必须是对象", field="form", code="invalid_form")
        name = item.get("name")
        if not isinstance(name, str) or not PARAM_NAME_RE.match(name.strip()):
            raise CustomToolError(
                f"{label}的名称不合法：{name!r}（字母/数字/下划线/连字符，字母或下划线开头）",
                field="form", code="invalid_form")
        name = name.strip()
        if name in properties:
            raise CustomToolError(f"{label}重复使用参数名：{name}", field="form", code="invalid_form")
        raw_type = item.get("type", "text")
        if not isinstance(raw_type, str) or raw_type.strip().lower() not in FORM_TYPES:
            raise CustomToolError(
                f"{label}的类型只能是 text/number/integer/boolean（也接受别名）",
                field="form", code="invalid_form")
        json_type = FORM_TYPES[raw_type.strip().lower()]
        raw_desc = item.get("description", item.get("desc", ""))
        if raw_desc is None:
            raw_desc = ""
        if not isinstance(raw_desc, str):
            raise CustomToolError(f"{label}的说明必须是字符串", field="form", code="invalid_form")
        prop: dict[str, Any] = {"type": json_type}
        if raw_desc.strip():
            prop["description"] = raw_desc.strip()
        if "default" in item and item["default"] is not None:
            default = item["default"]
            if not _type_ok(default, json_type):
                raise CustomToolError(
                    f"{label}的默认值与类型 {json_type} 不匹配", field="form", code="invalid_form")
            prop["default"] = default
        properties[name] = prop
        raw_required = item.get("required", False)
        if not isinstance(raw_required, bool):
            raise CustomToolError(f"{label}的 required 必须是 true/false", field="form", code="invalid_form")
        if raw_required:
            required.append(name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return validate_params_schema(schema)


def params_schema_to_form_items(schema: Any) -> list[dict[str, Any]]:
    """把简单顶层属性还原为表单输入项；嵌套/数组属性跳过（高级模式编辑原始 schema）。"""
    schema = validate_params_schema(schema)
    required = set(schema.get("required") or [])
    reverse = {"string": "text", "number": "number", "integer": "integer", "boolean": "boolean"}
    items: list[dict[str, Any]] = []
    for name, prop in (schema.get("properties") or {}).items():
        kind = prop.get("type")
        if kind not in reverse:
            continue
        item: dict[str, Any] = {
            "name": name, "type": reverse[kind], "required": name in required,
            "description": str(prop.get("description") or ""),
        }
        if "default" in prop:
            item["default"] = copy.deepcopy(prop["default"])
        items.append(item)
    return items


# ---------------------------------------------------------------------------
# 参数值校验（执行前）
# ---------------------------------------------------------------------------
def _type_ok(value: Any, name: str) -> bool:
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return _is_number(value)
    if name == "object":
        return isinstance(value, Mapping)
    if name == "array":
        return isinstance(value, (list, tuple))
    if name == "null":
        return value is None
    return True


def _value_kind(value: Any) -> str:
    for name in ("null", "boolean", "integer", "number", "string", "array", "object"):
        if _type_ok(value, name):
            return name
    return type(value).__name__


def _enum_equal(value: Any, expected: Any) -> bool:
    if isinstance(value, bool) != isinstance(expected, bool):
        return False
    return value == expected


def _validate_value(value: Any, node: Mapping[str, Any], path: str,
                    errors: list[str], depth: int) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        errors.append(f"{path}: 嵌套超过 {MAX_SCHEMA_DEPTH} 层")
        return
    raw_type = node.get("type")
    if raw_type is not None:
        names = _type_names(raw_type) or []
        if names and not any(_type_ok(value, name) for name in names):
            errors.append(f"{path}: 类型应为 {'/'.join(names)}，实际是 {_value_kind(value)}")
            return
    enum = node.get("enum")
    if isinstance(enum, list) and enum and not any(_enum_equal(value, item) for item in enum):
        errors.append(f"{path}: 不在允许的枚举值内")
    if isinstance(value, str):
        min_len = node.get("minLength")
        max_len = node.get("maxLength")
        if _is_nonneg_int(min_len) and len(value) < min_len:
            errors.append(f"{path}: 长度不能小于 {min_len}")
        if _is_nonneg_int(max_len) and len(value) > max_len:
            errors.append(f"{path}: 长度不能大于 {max_len}")
    if _is_number(value):
        minimum, maximum = node.get("minimum"), node.get("maximum")
        if _is_number(minimum) and value < minimum:
            errors.append(f"{path}: 不能小于 {minimum}")
        if _is_number(maximum) and value > maximum:
            errors.append(f"{path}: 不能大于 {maximum}")
    if isinstance(value, Mapping):
        props = node.get("properties") if isinstance(node.get("properties"), Mapping) else {}
        required = node.get("required") if isinstance(node.get("required"), list) else []
        for name in required:
            if isinstance(name, str) and name not in value:
                errors.append(f"{path}.{name}: 缺少必填参数")
        for name, item_value in value.items():
            if name in props:
                _validate_value(item_value, props[name], f"{path}.{name}", errors, depth + 1)
            else:
                extra = node.get("additionalProperties")
                if extra is False:
                    errors.append(f"{path}.{name}: 不接受这个参数（additionalProperties=false）")
                elif isinstance(extra, Mapping):
                    _validate_value(item_value, extra, f"{path}.{name}", errors, depth + 1)
    if isinstance(value, (list, tuple)):
        items = node.get("items")
        if isinstance(items, Mapping):
            for i, item_value in enumerate(value):
                _validate_value(item_value, items, f"{path}[{i}]", errors, depth + 1)
        min_items, max_items = node.get("minItems"), node.get("maxItems")
        if _is_nonneg_int(min_items) and len(value) < min_items:
            errors.append(f"{path}: 元素不能少于 {min_items} 个")
        if _is_nonneg_int(max_items) and len(value) > max_items:
            errors.append(f"{path}: 元素不能多于 {max_items} 个")


def validate_args(schema: Any, args: Any) -> list[str]:
    """按参数 schema 校验实参；返回可读错误列表（空 = 通过）。"""
    if not isinstance(args, Mapping):
        return ["参数必须是 JSON 对象（以 stdin 传入）"]
    if not isinstance(schema, Mapping):
        return ["工具参数 schema 无效"]
    errors: list[str] = []
    _validate_value(args, schema, "参数", errors, 0)
    return errors


# ---------------------------------------------------------------------------
# schema 大小估算
# ---------------------------------------------------------------------------
def schema_stats(schema: Any) -> dict[str, int]:
    """确定性估算：紧凑 JSON 的字符/字节数，token 按字符数 / 4 向上取整（启发式）。"""
    text = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    chars = len(text)
    props = schema.get("properties") if isinstance(schema, Mapping) else None
    required = schema.get("required") if isinstance(schema, Mapping) else None
    return {
        "chars": chars,
        "bytes": len(text.encode("utf-8")),
        "estimated_tokens": max(1, math.ceil(chars / 4)),
        "properties": len(props) if isinstance(props, Mapping) else 0,
        "required": len(required) if isinstance(required, list) else 0,
    }


def suggested_tags(manifest: Mapping[str, Any]) -> dict[str, int]:
    """suggested → 工具目录用的 ``{mode: min_tier}``；无标签时为空字典。"""
    suggested = manifest.get("suggested")
    if not isinstance(suggested, Mapping):
        return {}
    tier = suggested.get("min_tier", MIN_TIER)
    if isinstance(tier, bool) or tier not in (1, 2, 3):
        tier = MIN_TIER
    modes = suggested.get("modes") if isinstance(suggested.get("modes"), (list, tuple)) else []
    return {str(mode): int(tier) for mode in modes if mode in ALLOWED_MODES}


def public_record(manifest: Mapping[str, Any], *, path: str = "") -> dict[str, Any]:
    """归一化 manifest → 目录/管理页/工具面共用的公开记录（纯函数，无 IO）。"""
    tags = suggested_tags(manifest)
    enabled = bool(manifest.get("enabled", True))
    params = copy.deepcopy(manifest.get("params") or {"type": "object", "properties": {}})
    writes = manifest.get("writes") if isinstance(manifest.get("writes"), Mapping) else {}
    write_params = list(writes.get("params") or []) if isinstance(writes, Mapping) else []
    suggested = manifest.get("suggested") if isinstance(manifest.get("suggested"), Mapping) else {}
    return {
        "ok": True,
        "name": manifest["name"],
        "slug": slug_for_name(manifest["name"]),
        "display_name": manifest.get("display_name") or manifest["name"],
        "description": manifest.get("description", ""),
        "description_en": manifest.get("description_en") or manifest.get("description", ""),
        # 兼容 tools_catalog 的字段名（desc / desc_en / parameters）
        "desc": manifest.get("description", ""),
        "desc_en": manifest.get("description_en") or manifest.get("description", ""),
        "params": params,
        "parameters": copy.deepcopy(params),
        "schema_stats": schema_stats(params),
        "permission": PERMISSION,
        "level": PERMISSION,
        "source": "tlh",
        # 设计 §7.1 规定的来源徽标固定值（机器契约字段）
        "origin": "user",
        "tags": tags,
        "suggested": {
            "modes": list(suggested.get("modes") or []),
            "min_tier": suggested.get("min_tier", MIN_TIER),
        },
        "timeout_ms": manifest.get("timeout_ms", DEFAULT_TIMEOUT_MS),
        "output_chars": manifest.get("output_chars", DEFAULT_OUTPUT_CHARS),
        "enabled": enabled,
        "status": "ready" if enabled else "disabled",
        "schema": SCHEMA_VERSION,
        "version": manifest.get("version", 1),
        "created_at": manifest.get("created_at", ""),
        "updated_at": manifest.get("updated_at", ""),
        "writes": {"params": write_params, "snapshot": bool(writes.get("snapshot"))},
        "write_params": write_params,
        "wants_snapshot": bool(writes.get("snapshot")),
        "sandbox_profile": str(manifest.get("sandbox_profile") or default_sandbox_profile(
            write_params, bool(writes.get("snapshot")))),
        "memory_mb": int(manifest.get("memory_mb") or DEFAULT_MEMORY_MB),
        "exclusive_group": str(manifest.get("exclusive_group") or ""),
        "overlaps": copy.deepcopy(list(manifest.get("overlaps") or [])),
        # 每次调用都必须询问：四档免询问次数固定为 0
        "approval": True,
        "trust_counts": {
            "t1": TRUST_COUNTS[0], "t2": TRUST_COUNTS[1],
            "t3": TRUST_COUNTS[2], "t4": TRUST_COUNTS[3],
        },
        # 自定义代码是任意代码，按现有目录分类归为 exec（命令执行），风险标签不会显示成“只读”
        "kind": "exec",
        "meta": False,
        "parallel": False,
        "path": str(path or ""),
        "errors": [],
    }


def openai_tool(record: Mapping[str, Any], lang: str = "zh") -> dict[str, Any]:
    """公开记录 → OpenAI tools 格式的一条 function 定义。"""
    use_en = str(lang or "").strip().lower().startswith("en")
    description = record.get("description_en") if use_en else record.get("description")
    if not description:
        description = record.get("description") or record.get("description_en") or ""
    return {
        "type": "function",
        "function": {
            "name": record["name"],
            "description": description,
            "parameters": copy.deepcopy(record.get("params") or {"type": "object", "properties": {}}),
        },
    }


def validate_manifest(data: Any, *, dir_slug: str | None = None,
                      reserved: Sequence[str] = (),
                      known_names: Sequence[str] | None = None) -> dict[str, Any]:
    """兼容入口：manifest 校验实现在 ``core.custom_tools_manifest``（避免循环导入）。"""
    from core.custom_tools_manifest import validate_manifest as _validate
    return _validate(data, dir_slug=dir_slug, reserved=reserved, known_names=known_names)


__all__ = [
    "ALLOWED_MODES", "CustomToolError", "DEFAULT_OUTPUT_CHARS", "DEFAULT_TIMEOUT_MS",
    "FORM_TYPES", "MANIFEST_FIELDS", "MAX_ARGS_BYTES", "MAX_CODE_BYTES", "MAX_DESCRIPTION_CHARS",
    "MAX_DISPLAY_NAME_CHARS", "MAX_MANIFEST_BYTES", "MAX_OUTPUT_CHARS", "MAX_SCHEMA_CHARS",
    "MAX_TIMEOUT_MS", "MAX_TIER", "MIN_OUTPUT_CHARS", "MIN_TIMEOUT_MS", "MIN_TIER",
    "NAME_PREFIX", "NAME_RE", "PARAM_NAME_RE", "PERMISSION", "SCHEMA_VERSION", "SLUG_RE",
    "TRUST_COUNTS",
    "form_to_params_schema", "normalize_name_input", "openai_tool", "params_schema_errors",
    "params_schema_to_form_items", "public_record", "schema_stats", "slug_for_name",
    "suggested_tags", "tool_name_for_slug", "validate_args",
    "validate_manifest",
    "validate_params_schema", "validate_slug",
]
