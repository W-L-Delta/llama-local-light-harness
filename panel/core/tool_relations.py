# -*- coding: utf-8 -*-
"""工具关系元数据：重叠提醒与互斥组（设计 §3.3/§8.5/§8.6）。

内置目录当前没有强制互斥对；只提供重叠提示。互斥组用于自定义工具/MCP 的
同角色替代入口，必须对称、每工具最多一组、引用的工具存在。重叠只做提醒，
不阻止同时选择或调用。
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

# (a, b, 给操作者/模型选择看的建议)
_OVERLAP_PAIRS = (
    ("edit_file", "apply_patch", "单点唯一替换用 edit_file；多处原子改动用 apply_patch"),
    ("write_file", "edit_file", "write_file 新建/整体覆盖；局部修改用 edit_file"),
    ("write_file", "apply_patch", "write_file 新建/整体覆盖；多处原子补丁用 apply_patch"),
    ("read_file", "read_document", "纯文本优先 read_file；PDF/DOCX/XLSX/PPTX 用 read_document"),
    ("create_docx", "edit_docx", "新建/整体重建用 create_docx；修改已有文件并保留格式用 edit_docx"),
    ("create_xlsx", "edit_xlsx", "新建/整体重建用 create_xlsx；修改已有工作表用 edit_xlsx"),
    ("create_pptx", "edit_pptx", "新建/整体重建用 create_pptx；修改已有幻灯片用 edit_pptx"),
    ("run_command", "run_python", "Python 片段用 run_python；简单 shell 用 run_command"),
    ("run_command", "run_tests", "测试用结构化 run_tests；简单 shell 用 run_command"),
    ("run_command", "git_inspect", "结构化 git 工具更稳；无需移除通用 shell"),
    ("run_command", "git_commit", "提交用 git_commit；无需要移除通用 shell"),
    ("run_command", "git_branch", "分支管理用 git_branch；无需移除通用 shell"),
    ("run_command", "git_clone", "克隆用 git_clone（仅公网）；无需移除通用 shell"),
    ("git_inspect", "diff_view", "git 历史/工作区差异用 git_inspect；补丁/文件预演用 diff_view"),
    ("diff_document", "diff_view", "办公文档抽取文本差异用 diff_document；补丁/纯文本用 diff_view"),
    ("web_fetch", "http_request", "正文提取用 web_fetch；原始请求/方法用 http_request"),
    ("web_fetch", "download_file", "正文提取用 web_fetch；落地文件用 download_file"),
    ("http_request", "download_file", "下载文件用 download_file；原始请求用 http_request"),
    ("screenshot", "capture_window", "渲染本地文件用 screenshot；真实窗口裁剪用 capture_window"),
    ("screenshot", "capture_desktop", "渲染本地文件用 screenshot；整个桌面用 capture_desktop"),
    ("http_local", "http_request", "本机服务走 http_local；http_request 只允许公网"),
)

_OVERLAPS: dict[str, list[dict[str, str]]] = {}
for _a, _b, _why in _OVERLAP_PAIRS:
    _OVERLAPS.setdefault(_a, []).append({"with": _b, "reason": _why})
    _OVERLAPS.setdefault(_b, []).append({"with": _a, "reason": _why})

# 内置目录当前没有强制互斥组；保留数据结构给自定义/MCP 清单。
_EXCLUSIVE_GROUPS: dict[str, str] = {}

MAX_GROUP_CHARS = 64
MAX_OVERLAP_ENTRIES = 32
MAX_REF_CHARS = 128
MAX_OVERLAP_REASON_CHARS = 500
TOOL_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# 字符串简写的重叠声明统一补上非空原因，调用方展示时无需再判空。
DEFAULT_OVERLAP_REASON = "功能可能重叠，请按场景选择更合适的工具"


def overlaps_for(name: str) -> list[dict[str, str]]:
    return [dict(x) for x in _OVERLAPS.get(str(name or ""), ())]


def exclusive_group_of(name: str) -> str:
    return str(_EXCLUSIVE_GROUPS.get(str(name or ""), "") or "")


def all_overlaps() -> dict[str, list[dict[str, str]]]:
    return {k: [dict(x) for x in v] for k, v in _OVERLAPS.items()}


def builtin_tool_names() -> frozenset[str]:
    """内置工具名（含内部工具）；目录导入失败时仍保留内部名，不阻断动态来源。"""
    names: set[str] = {"run_command_bg"}
    try:
        from tools_catalog import BY_NAME, TOOL_TAGS
        names.update(str(name) for name in BY_NAME)
        names.update(str(name) for name in TOOL_TAGS)
    except Exception:  # noqa: BLE001 - 目录不可用时只按动态记录校验
        pass
    return frozenset(names)


def normalize_exclusive_group(raw: Any) -> tuple[str, list[str]]:
    """互斥组标签归一化；返回 (值, 错误列表)。空值表示未声明。"""
    if raw is None:
        return "", []
    if not isinstance(raw, str):
        return "", ["exclusive_group 必须是字符串（每工具最多一个互斥组）"]
    text = raw.strip()
    if not text:
        return "", []
    if len(text) > MAX_GROUP_CHARS:
        return "", [f"exclusive_group 过长（上限 {MAX_GROUP_CHARS} 字符）"]
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return "", ["exclusive_group 不能包含控制字符"]
    return text, []


def _normalize_overlap_entry(item: Any, index: int, self_name: str
                             ) -> tuple[dict[str, str], list[str]]:
    errors: list[str] = []
    target = ""
    reason = DEFAULT_OVERLAP_REASON
    if isinstance(item, str):
        target = item.strip()
    elif isinstance(item, Mapping):
        for key in item:
            if key not in ("with", "reason"):
                errors.append(f"overlaps[{index}] 不支持字段 {key!r}（只接受 with/reason）")
        raw_target = item.get("with")
        if not isinstance(raw_target, str):
            errors.append(f"overlaps[{index}] 的 with 必须是工具名字符串")
        else:
            target = raw_target.strip()
        raw_reason = item.get("reason")
        if not isinstance(raw_reason, str):
            errors.append(f"overlaps[{index}] 的 reason 必须是非空字符串")
        else:
            reason = raw_reason.strip()
            if not reason:
                errors.append(f"overlaps[{index}] 的 reason 不能为空")
    else:
        errors.append(f"overlaps[{index}] 必须是工具名字符串或 {{with, reason}} 对象")
        return {"with": "", "reason": reason}, errors
    if not target:
        errors.append(f"overlaps[{index}] 的 with 不能为空")
    elif len(target) > MAX_REF_CHARS or not TOOL_REF_RE.match(target):
        errors.append(f"overlaps[{index}] 的工具名不合法：{target!r}")
    if target and self_name and target == self_name:
        errors.append(f"overlaps[{index}] 不能引用工具自身 {target}")
    if len(reason) > MAX_OVERLAP_REASON_CHARS:
        errors.append(f"overlaps[{index}] 的 reason 过长（上限 {MAX_OVERLAP_REASON_CHARS} 字符）")
    return {"with": target, "reason": reason}, errors


def normalize_overlaps(raw: Any, *, self_name: str = ""
                       ) -> tuple[list[dict[str, str]], list[str]]:
    """重叠声明归一化为 [{with, reason}]；字符串简写补默认原因。"""
    if raw is None:
        return [], []
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, (list, tuple)):
        return [], ["overlaps 必须是列表（字符串或 {with, reason} 对象）"]
    if len(raw) > MAX_OVERLAP_ENTRIES:
        return [], [f"overlaps 条目超过上限 {MAX_OVERLAP_ENTRIES}"]
    out: list[dict[str, str]] = []
    errors: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        entry, item_errors = _normalize_overlap_entry(item, index, self_name)
        if item_errors:
            errors.extend(item_errors)
            continue
        target = entry["with"]
        if target in seen:
            errors.append(f"overlaps[{index}] 重复引用工具 {target}")
            continue
        seen.add(target)
        out.append(entry)
    return out, errors


def format_relation_detail(detail: Mapping[str, Any]) -> str:
    """把字段级关系错误渲染为可读文本。"""
    name = str(detail.get("name") or "")
    message = str(detail.get("message") or "")
    return f"{name}: {message}" if name else message


def sanitize_relations(records: Iterable[Mapping[str, Any]], *,
                       known_names: Iterable[str] | None = None,
                       scope_label: str = ""
                       ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """过滤无效关系并返回 (清洗后的记录, 字段级错误)。

    引用必须指向内置工具、外部已知工具或本次记录集合里的工具。互斥组按
    来源 scope 分组（MCP 再按 server），同组成员声明必须成对出现，否则移除
    该组并报告错误。工具本身始终保留，不会被坏关系隐藏。
    """
    rows: list[dict[str, Any]] = []
    names: set[str] = set(str(x) for x in (known_names or ()) if str(x))
    names.update(builtin_tool_names())
    for record in records:
        if not isinstance(record, Mapping):
            continue
        row = dict(record)
        rows.append(row)
        name = str(row.get("name") or "")
        identity = str(row.get("model_name") or name)
        if identity:
            names.add(identity)
    details: list[dict[str, str]] = []
    group_members: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        name = str(row.get("name") or "")
        identity = str(row.get("model_name") or name)
        group, group_errors = normalize_exclusive_group(row.get("exclusive_group"))
        for message in group_errors:
            details.append({"name": identity, "field": "exclusive_group", "message": message})
        overlaps, overlap_errors = normalize_overlaps(
            row.get("overlaps"), self_name=identity)
        for message in overlap_errors:
            details.append({"name": identity, "field": "overlaps", "message": message})
        kept: list[dict[str, str]] = []
        for entry in overlaps:
            target = entry["with"]
            if target not in names:
                suffix = f"（解析范围：{scope_label}）" if scope_label else ""
                details.append({
                    "name": identity, "field": "overlaps",
                    "message": f"overlaps 引用了不存在的工具 {target}{suffix}",
                })
                continue
            kept.append(entry)
        row["exclusive_group"] = group
        row["overlaps"] = kept
        if group:
            scope = (str(row.get("source") or ""), str(row.get("server") or ""), group)
            group_members.setdefault(scope, []).append(row)
    for (_source, _server, group), members in group_members.items():
        if len({str(member.get("model_name") or member.get("name") or "")
                for member in members}) >= 2:
            continue
        for member in members:
            suffix = f"；解析范围：{scope_label}" if scope_label else ""
            details.append({
                "name": str(member.get("model_name") or member.get("name") or ""),
                "field": "exclusive_group",
                "message": (f"exclusive_group {group} 至少需要两个工具（同组声明必须对称）"
                            f"{suffix}"),
            })
            member["exclusive_group"] = ""
    return rows, details


def relation_details(records: Iterable[Mapping[str, Any]], *,
                     known_names: Iterable[str] | None = None,
                     scope_label: str = ""
                     ) -> list[dict[str, str]]:
    """返回关系校验的字段级错误（空 = 通过）；不修改入参。"""
    return sanitize_relations(
        records, known_names=known_names, scope_label=scope_label)[1]


def validate_relations(records: Iterable[Mapping[str, Any]], *,
                       known_names: Iterable[str] | None = None,
                       scope_label: str = "") -> list[str]:
    """校验关系元数据；返回稳定可读错误列表（空 = 通过）。"""
    errors: list[str] = []
    seen: set[str] = set()
    for detail in relation_details(
            records, known_names=known_names, scope_label=scope_label):
        text = format_relation_detail(detail)
        if text and text not in seen:
            seen.add(text)
            errors.append(text)
    return errors
