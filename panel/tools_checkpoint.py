# -*- coding: utf-8 -*-
"""checkpoint / undo 的模型工具 handler：list_checkpoints、undo。

自动快照不在模型调用路径里：lead 在 ``ctl.exec_tool`` 批准后、执行前调用
``core.checkpoints.snapshot_before(tool, args, workspace, level, conv)``。
本模块只负责：

- ``_tool_list_checkpoints``：列出本会话、本工作区的最近快照（只读）；
- ``_tool_undo``：按快照 id（或 latest / 空 → 最新）恢复快照里的文件内容。

约定：``_conv`` 由 ctl 从服务端 payload 注入（模型不能伪造），缺失时按错误返回；
handler 返回 str（成功输出，由 tools.run 包装/裁剪）或 ``_err(...)`` dict。
"""
from __future__ import annotations

import time

from core import checkpoints
from tools_common import _err

__all__ = ["_tool_list_checkpoints", "_tool_undo"]

DEFAULT_LIST_LIMIT = 10
MAX_LIST_LIMIT = 20


def _conv_of(args) -> str:
    if not isinstance(args, dict):
        return ""
    return str(args.get("_conv") or "").strip()


def _fmt_time(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (OSError, OverflowError, TypeError, ValueError):
        return "?"


def _fmt_size(value) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "?"
    if number < 0:
        return "?"
    if number < 1024:
        return f"{number} B"
    if number < 1024 * 1024:
        return f"{number / 1024:.1f} KB"
    return f"{number / (1024 * 1024):.2f} MB"


def _tool_list_checkpoints(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """列出本会话在此工作区的检查点；``limit`` 默认 10（夹 1..20）。"""
    args = args if isinstance(args, dict) else {}
    conv = _conv_of(args)
    if not conv:
        return _err("list_checkpoints", "缺少会话标识（_conv），无法列出检查点",
                    "该工具只能通过面板会话调用：请让操作者在聊天里重试")
    raw_limit = args.get("limit")
    try:
        limit = int(DEFAULT_LIST_LIMIT if raw_limit is None else raw_limit)
    except (TypeError, ValueError):
        limit = DEFAULT_LIST_LIMIT
    limit = max(1, min(MAX_LIST_LIMIT, limit))
    try:
        items = checkpoints.list_checkpoints(workspace, conv, limit=None)
    except Exception as exc:  # noqa: BLE001 - handler 兜底，给模型可读错误
        return _err("list_checkpoints", f"读取检查点失败：{type(exc).__name__}: {exc}",
                    "重试一次；仍失败请重启面板，或先直接修改文件后用 undo 试试")
    if not items:
        return ("（本会话在这个工作区还没有检查点。修改或删除已有文件前会自动保存快照；"
                "新建文件不会产生快照。undo 只恢复快照里原有的文件，不删除后来新建的文件。）")
    total = len(items)
    shown = items[:limit]
    lines = [f"本会话在这个工作区共有 {total} 个检查点（按时间从新到旧，显示前 {len(shown)} 个）："]
    for index, item in enumerate(shown, 1):
        tool = item.get("tool") or "?"
        files = item.get("files") or []
        lines.append(f"{index}. {item['id']}  {_fmt_time(item.get('created_at'))}  "
                     f"工具：{tool}  {len(files)} 个文件 / {_fmt_size(item.get('bytes', 0))}")
        for entry in files[:20]:
            lines.append(f"   - {entry.get('path')}（{_fmt_size(entry.get('size', 0))}）")
        if len(files) > 20:
            lines.append(f"   … 还有 {len(files) - 20} 个文件")
    if total > len(shown):
        lines.append(f"（还有 {total - len(shown)} 个更早的检查点未显示；可用 limit 调大，最多 {MAX_LIST_LIMIT}）")
    lines.append("恢复用 undo checkpoint_id=<id>；不填或填 latest 表示最新一份。"
                 "undo 只还原快照里原有的文件内容，不删除快照之后新建的文件。")
    return "\n".join(lines)


def _tool_undo(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """按快照恢复文件；只恢复 manifest 里记录的文件，不删除新建文件。"""
    args = args if isinstance(args, dict) else {}
    conv = _conv_of(args)
    if not conv:
        return _err("undo", "缺少会话标识（_conv），无法恢复检查点",
                    "该工具只能通过面板会话调用：请让操作者在聊天里重试")
    checkpoint_id = str(args.get("checkpoint_id") or "").strip() or "latest"
    try:
        result = checkpoints.undo(workspace, conv, checkpoint_id)
    except Exception as exc:  # noqa: BLE001 - 异常转可读错误，不穿透到 tools.run
        return _err("undo", f"恢复失败：{type(exc).__name__}: {exc}",
                    "工作区文件没有变化；先用 list_checkpoints 看看可用的快照，再重试")
    if not isinstance(result, dict):
        return _err("undo", "恢复失败：内部返回了非法结果", "先用 list_checkpoints 查看快照，再重试")
    warnings = [str(item).strip() for item in (result.get("warnings") or []) if str(item).strip()]
    if not result.get("ok"):
        error = str(result.get("error") or "恢复失败")
        hint = str(result.get("hint") or "先用 list_checkpoints 查看当前会话/工作区可用的检查点 id")
        if warnings:
            error += "\n" + "\n".join(f"- {item}" for item in warnings[:20])
        return _err("undo", error, hint)
    restored = result.get("restored") or []
    lines = [f"已从检查点 {result.get('id')} 恢复 {len(restored)} 个文件"
             f"（原操作：{result.get('tool') or '?'}，快照时间：{_fmt_time(result.get('created_at'))}）："]
    for item in restored:
        lines.append(f"  - {item.get('path')}（{_fmt_size(item.get('size', 0))}）")
    lines.append("未删除快照之后新建的文件；未被快照记录的文件保持原样。")
    if warnings:
        lines.append(f"警告（{len(warnings)} 项；其余文件已恢复）：")
        for item in warnings[:20]:
            lines.append(f"  - {item}")
        if len(warnings) > 20:
            lines.append(f"  … 还有 {len(warnings) - 20} 条警告未显示")
    return "\n".join(lines)
