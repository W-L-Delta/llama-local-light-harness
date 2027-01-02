# -*- coding: utf-8 -*-
"""MCP 协议常量、工具清单归一化、调用结果映射与清单版本。

所有对端数据都按外部不可信数据处理：

- 工具描述/schema/annotations 只做归一化与大小限制，不升级为指令；
- ``readOnlyHint`` / ``destructiveHint`` 等自报注解只展示，不参与权限判定；
- 工具所需权限只由 ``max(server 档案, 更严格标注)`` 计算，标注只能抬高；
- 调用结果保持 tool 角色，文本/图片带 ``untrusted=True``，不自动注入任何卡片。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable, Mapping

from core.mcp_errors import McpProtocolError, McpVersionError
from core.mcp_profile import (effective_profile, is_remote_transport, local_remote,
                              required_level)
from core.mcp_refs import redact_text
from core.tool_surface import PERM_RANK, TOOL_LEVELS
from core.tool_relations import (
    format_relation_detail,
    normalize_exclusive_group,
    normalize_overlaps,
    sanitize_relations,
)

PROTOCOL_VERSION = "2024-11-05"
CLIENT_NAME = "tlh"
CLIENT_VERSION = "0.4.0"
CLIENT_INFO = {"name": CLIENT_NAME, "version": CLIENT_VERSION}

MIN_TIMEOUT = 0.05
MAX_TIMEOUT = 600.0
DEFAULT_TIMEOUT = 30.0
DEFAULT_OUTPUT_CHARS = 12000
MAX_STDERR_CHARS = 8000
MAX_MESSAGE_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 1_000_000
DEFAULT_IDLE_TIMEOUT_S = 300.0
MIN_IDLE_TIMEOUT_S = 5.0
MAX_IDLE_TIMEOUT_S = 86400.0
MAX_TOOLS = 500
MAX_LIST_PAGES = 20
MAX_TOOL_DESCRIPTION = 4000
MAX_TOOL_SCHEMA_CHARS = 65536
MAX_ANNOTATIONS_CHARS = 4000
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 1_500_000
MAX_STRUCTURED_CHARS = 8000
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def jsonrpc_request(request_id: Any, method: str, params: Mapping[str, Any] | None = None) -> dict:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        msg["params"] = dict(params)
    return msg


def jsonrpc_notification(method: str, params: Mapping[str, Any] | None = None) -> dict:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = dict(params)
    return msg


def jsonrpc_error(request_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": int(code), "message": str(message)}}


def jsonrpc_result(request_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _clip(text: str, limit: int, marker: str = "…（已截断）") -> tuple[str, bool]:
    if limit <= 0 or len(text) <= limit:
        return text[:limit] if limit > 0 else "", len(text) > limit
    return text[:limit] + marker, True


def _clone_json(value: Any, *, limit: int, what: str) -> Any:
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
        if len(encoded.encode("utf-8")) > limit:
            raise McpProtocolError(f"{what} 超过上限 {limit} 字节")
        return json.loads(encoded)
    except McpProtocolError:
        raise
    except (TypeError, ValueError) as exc:
        raise McpProtocolError(f"{what} 不是合法的 JSON 数据：{exc}") from exc


def _safe_annotations(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        return {}
    try:
        cloned = _clone_json(dict(raw), limit=MAX_ANNOTATIONS_CHARS, what="工具 annotations")
    except McpProtocolError:
        return {"_truncated": True}
    return cloned if isinstance(cloned, dict) else {}


def _declared_level(raw: Mapping[str, Any], annotations: Mapping[str, Any],
                    override: Any) -> tuple[str | None, bool]:
    """收集更严格标注；任一显式标注非法都 fail-closed（返回 invalid=True）。"""
    candidates: list[Any] = [
        raw.get("required_level"), raw.get("requiredLevel"),
        annotations.get("required_level"), annotations.get("requiredLevel"),
        override,
    ]
    picked: str | None = None
    invalid = False
    for candidate in candidates:
        if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
            continue
        text = str(candidate).strip().lower()
        if text not in TOOL_LEVELS:
            invalid = True
            continue
        if picked is None or PERM_RANK[text] > PERM_RANK[picked]:
            picked = text
    return (None if invalid else picked), invalid


def make_model_name(server: str, tool_name: str) -> str:
    """稳定、模型可用的函数名：``mcp__<server>__<tool>``，必要时带短摘要。"""
    safe_server = re.sub(r"[^A-Za-z0-9_-]", "_", str(server or "server"))
    safe_tool = re.sub(r"[^A-Za-z0-9_-]", "_", str(tool_name or "tool"))
    base = f"mcp__{safe_server}__{safe_tool}"
    if len(base) <= 64:
        return base
    digest = hashlib.sha1(f"{server}\0{tool_name}".encode("utf-8")).hexdigest()[:10]
    prefix = f"mcp__{safe_server}__"
    room = 64 - len(prefix) - 11
    if room > 0:
        return f"{prefix}{safe_tool[:room]}_{digest}"
    short_server = safe_server[:20]
    server_digest = hashlib.sha1(str(server).encode("utf-8")).hexdigest()[:8]
    return f"mcp__{short_server}_{server_digest}__{safe_tool[:12]}_{digest}"[:64]


def _override_relations(override: Any, *, model_name: str
                        ) -> tuple[Any, str, list[dict[str, str]]]:
    """解析 tool_overrides 的权限/关系字段；返回 (level 覆盖, 互斥组, 重叠)。"""
    if override is None:
        return None, "", []
    if not isinstance(override, Mapping):
        return override, "", []
    if not override:
        raise McpProtocolError("工具关系覆盖不能是空对象")
    allowed = {"level", "required_level", "exclusive_group", "overlaps"}
    unknown = sorted(str(field) for field in override if str(field) not in allowed)
    if unknown:
        raise McpProtocolError(
            "工具关系覆盖不支持字段 " + "/".join(unknown)
            + "（只接受 level/required_level/exclusive_group/overlaps）")
    levels: list[str] = []
    for field in ("level", "required_level"):
        if field not in override:
            continue
        raw = override.get(field)
        if not isinstance(raw, str) or not raw.strip():
            raise McpProtocolError(f"工具关系覆盖的 {field} 必须是非空字符串")
        levels.append(raw.strip().lower())
    if len(set(levels)) > 1:
        raise McpProtocolError("工具关系覆盖的 level 与 required_level 不一致")
    group, group_errors = normalize_exclusive_group(override.get("exclusive_group"))
    overlaps, overlap_errors = normalize_overlaps(
        override.get("overlaps"), self_name=model_name)
    errors = group_errors + overlap_errors
    if errors:
        raise McpProtocolError("工具关系覆盖非法：" + "；".join(errors[:3]))
    return (levels[0] if levels else None), group, overlaps


def normalize_tool(raw: Any, *, server: str, transport: str, profile: str,
                   override: Any = None) -> dict:
    """单条 MCP 工具 → 归一化记录；不合法时抛 ``McpProtocolError``。"""
    if not isinstance(raw, Mapping):
        raise McpProtocolError("工具记录不是对象")
    name = str(raw.get("name") or "").strip()
    if not name or not TOOL_NAME_RE.match(name):
        raise McpProtocolError("工具名非法或缺失")
    description = raw.get("description")
    description = str(description) if description is not None else ""
    description = _clip(description, MAX_TOOL_DESCRIPTION)[0]
    schema_raw = raw.get("inputSchema")
    if not isinstance(schema_raw, Mapping):
        raise McpProtocolError(f"工具 {name} 缺少对象类型的 inputSchema")
    schema = _clone_json(dict(schema_raw), limit=MAX_TOOL_SCHEMA_CHARS,
                         what=f"工具 {name} 的 inputSchema")
    annotations = _safe_annotations(raw.get("annotations"))
    model_name = make_model_name(server, name)
    level_override, group, overlaps = _override_relations(
        override, model_name=model_name)
    declared, invalid = _declared_level(raw, annotations, level_override)
    level = "off" if invalid else required_level(transport, profile, declared)
    eff = effective_profile(transport, profile)
    remote = is_remote_transport(transport)
    return {
        "name": name,
        "description": description,
        "inputSchema": schema,
        "annotations": annotations,
        "required_level": level,
        "profile": eff,
        "server": str(server),
        "local_remote": local_remote(transport),
        "is_remote": bool(remote),
        "source": "mcp",
        "tool_id": f"mcp:{server}:{name}",
        "model_name": model_name,
        "exclusive_group": group,
        "overlaps": overlaps,
        "declared_level": declared or "",
        "untrusted": True,
        "parallel": "serial",
    }


def normalize_tools(raw_tools: Any, *, server: str, transport: str, profile: str,
                    overrides: Mapping[str, Any] | None = None,
                    ) -> tuple[list[dict], list[dict]]:
    """tools/list 原始数组 → (归一化记录, 被拒绝记录)；单个坏工具不影响其余。"""
    if not isinstance(raw_tools, (list, tuple)):
        raise McpProtocolError("tools/list 的 tools 不是数组")
    if len(raw_tools) > MAX_TOOLS:
        raise McpProtocolError(f"工具数量超过上限 {MAX_TOOLS}")
    overrides = overrides if isinstance(overrides, Mapping) else {}
    records: list[dict] = []
    rejected: list[dict] = []
    seen_names: set[str] = set()
    used_models: set[str] = set()
    for index, raw in enumerate(raw_tools):
        label = str(raw.get("name") or f"#{index}") if isinstance(raw, Mapping) else f"#{index}"
        try:
            record = normalize_tool(raw, server=server, transport=transport,
                                    profile=profile, override=overrides.get(label))
        except McpProtocolError as exc:
            rejected.append({"name": label, "reason": str(exc)[:300]})
            continue
        if record["name"] in seen_names:
            rejected.append({"name": record["name"], "reason": "工具名重复，只保留第一条"})
            continue
        model_name = record["model_name"]
        if model_name in used_models:
            suffix = hashlib.sha1(record["name"].encode("utf-8")).hexdigest()[:6]
            model_name = f"{model_name[:54]}_{suffix}"
            record["model_name"] = model_name
        seen_names.add(record["name"])
        used_models.add(model_name)
        records.append(record)
    cleaned, relation_details = sanitize_relations(
        records, scope_label="内置工具与该 server 的 model_name")
    relation_errors: dict[str, list[str]] = {}
    for detail in relation_details:
        relation_errors.setdefault(str(detail.get("name") or ""), []).append(
            format_relation_detail(detail))
    for clean in cleaned:
        errors = relation_errors.get(str(clean.get("model_name") or clean.get("name") or ""), [])
        if errors:
            clean["relation_errors"] = errors
    records = cleaned
    return records, rejected


def tool_digest(tool: Mapping[str, Any]) -> str:
    """单条工具清单指纹：含影响模型可见面/权限的字段，不含排序与缓存时间。"""
    payload = {key: tool.get(key) for key in (
        "name", "description", "inputSchema", "annotations", "required_level",
        "profile", "server", "local_remote", "is_remote", "declared_level",
        "exclusive_group", "overlaps")}
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def manifest_version(tools: Iterable[Mapping[str, Any]]) -> str:
    """整个工具清单的版本摘要；按名字排序，顺序变化不算变更。"""
    rows = [{"name": str(t.get("name") or ""), "digest": tool_digest(t)}
            for t in tools if isinstance(t, Mapping)]
    rows.sort(key=lambda row: (row["name"], row["digest"]))
    return hashlib.sha256(_canonical(rows).encode("utf-8")).hexdigest()


def manifest_diff(old_tools: Iterable[Mapping[str, Any]],
                  new_tools: Iterable[Mapping[str, Any]]) -> dict:
    """工具清单变化检测：added / removed / modified（按原始工具名）。"""
    old = {str(t.get("name")): t for t in old_tools if isinstance(t, Mapping)}
    new = {str(t.get("name")): t for t in new_tools if isinstance(t, Mapping)}
    added = sorted(name for name in new if name not in old)
    removed = sorted(name for name in old if name not in new)
    modified = sorted(name for name in new
                      if name in old and tool_digest(old[name]) != tool_digest(new[name]))
    return {
        "changed": bool(added or removed or modified),
        "added": added,
        "removed": removed,
        "modified": modified,
        "previous_version": manifest_version(old.values()),
        "version": manifest_version(new.values()),
    }


def check_pinned_version(config: Mapping[str, Any], init_result: Any) -> str:
    """pinned_version 非空时要求 serverInfo.version 精确匹配；否则拒绝继续连接。"""
    pinned = str(config.get("pinned_version") or "").strip()
    if not pinned:
        return ""
    if not isinstance(init_result, Mapping):
        raise McpVersionError("initialize 结果非法，无法核对 pinned 版本")
    info = init_result.get("serverInfo")
    version = str(info.get("version") or "").strip() if isinstance(info, Mapping) else ""
    if not version:
        raise McpVersionError(f"server 未报告版本，无法满足 pinned_version={pinned}")
    if version != pinned:
        raise McpVersionError(
            f"server 版本不匹配：配置 pinned_version={pinned}，实际 {version}；已拒绝")
    return version


def _redact_structure(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, list):
        return [_redact_structure(item, secrets) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _redact_structure(item, secrets)
                for key, item in value.items()}
    return value


def normalize_call_result(raw: Any, *, server: str, tool: str, transport: str,
                          profile: str, required: str = "", tool_id: str = "",
                          max_output_chars: int = DEFAULT_OUTPUT_CHARS,
                          secrets: tuple[str, ...] = ()) -> dict:
    """tools/call 原始结果 → 执行器可消费的 ``ok/output/error/hint/meta``。"""
    if not isinstance(raw, Mapping):
        raise McpProtocolError("tools/call 的 result 不是对象")
    content = raw.get("content", [])
    if content is None:
        content = []
    if not isinstance(content, (list, tuple)):
        raise McpProtocolError("tools/call 的 content 不是数组")
    eff = effective_profile(transport, profile)
    remote = is_remote_transport(transport)
    texts: list[str] = []
    images: list[dict] = []
    notes: list[str] = []
    types: list[str] = []
    for item in content:
        if not isinstance(item, Mapping):
            notes.append("非对象内容项已忽略")
            continue
        kind = str(item.get("type") or "").strip().lower() or "unknown"
        if kind not in types:
            types.append(kind)
        if kind == "text":
            text = item.get("text")
            if isinstance(text, str):
                texts.append(text)
            else:
                notes.append("text 内容项缺少文本，已忽略")
        elif kind == "image":
            data = item.get("data")
            mime = str(item.get("mimeType") or item.get("mime_type")
                       or "application/octet-stream")
            try:
                approx_bytes = len(data) * 3 // 4 if isinstance(data, str) else 0
            except Exception:  # noqa: BLE001
                approx_bytes = 0
            if not isinstance(data, str) or not data:
                notes.append("image 内容项缺少 base64 数据，已忽略")
            elif len(images) >= MAX_IMAGES:
                notes.append("图片数量超过上限，已省略")
            elif approx_bytes > MAX_IMAGE_BYTES:
                notes.append(f"图片超过 {MAX_IMAGE_BYTES} 字节上限，已省略")
            else:
                images.append({"mime_type": mime, "data": data, "untrusted": True})
        elif kind == "resource":
            resource = item.get("resource")
            if isinstance(resource, Mapping) and isinstance(resource.get("text"), str):
                texts.append(resource["text"])
            else:
                notes.append("非文本 resource 内容项已省略")
        else:
            notes.append(f"未支持的 content 类型 {kind} 已省略")

    truncated = False
    joined = "\n".join(texts)
    joined = redact_text(joined, secrets)
    output, cut = _clip(joined, max_output_chars)
    truncated = truncated or cut
    structured_raw = raw.get("structuredContent")
    structured = None
    if structured_raw is not None:
        redacted = _redact_structure(structured_raw, secrets)
        try:
            structured_text = json.dumps(redacted, ensure_ascii=False,
                                         sort_keys=True, separators=(",", ":"))
        except Exception:  # noqa: BLE001
            structured_text = ""
            notes.append("structuredContent 无法序列化，已省略")
        if structured_text and len(structured_text) > MAX_STRUCTURED_CHARS:
            notes.append("structuredContent 超过上限，已省略")
            if not output:
                output, cut = _clip(redact_text(structured_text, secrets),
                                    max_output_chars)
                truncated = truncated or cut
        elif structured_text:
            structured = redacted
            if not output:
                output = redact_text(structured_text, secrets)

    is_error = bool(raw.get("isError", False))
    if is_error:
        error = output or "MCP 工具返回 isError=true（没有错误文本）"
        hint = "MCP 工具返回 isError=true；按错误文本处理，不自动重试。"
        result = {"ok": False, "output": "", "error": error, "hint": hint}
    else:
        result = {"ok": True, "output": output, "error": "", "hint": ""}
    meta: dict[str, Any] = {
        "source": "mcp",
        "role": "tool",
        "untrusted": True,
        "server": str(server),
        "tool": str(tool),
        "tool_id": tool_id or f"mcp:{server}:{tool}",
        "profile": eff,
        "required_level": required or eff,
        "local_remote": local_remote(transport),
        "is_remote": bool(remote),
        "content_types": types,
        "images": images,
        "truncated": bool(truncated),
        "omitted": notes[:20],
        "is_error": is_error,
        "max_output_chars": int(max_output_chars),
    }
    if structured is not None:
        meta["structured_content"] = structured
    result["meta"] = meta
    return result
