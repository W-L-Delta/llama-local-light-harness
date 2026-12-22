# -*- coding: utf-8 -*-
"""回合消息形状、工具参数规整与上游请求 payload 构建（无 IO）。

从 `agent.loop` 拆出：这些辅助只做纯数据转换，不碰流、不碰执行面；`agent.loop`
继续 re-export 同名符号，调用方与测试的导入面不变。
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from agent.executor import ToolOutcome
from agent.loop_finalize import _int_or, _meta, _persist
from agent.view import SessionView

if TYPE_CHECKING:
    from agent.loop import _Timing

# write/edit 的参数正文超过这个长度才裁剪（旧 `tools-ui.js` 的 TRIM_KEEP）
TRIM_KEEP = 400


def _persist_round(session: Any, assistant_msg: Mapping[str, Any],
                   tool_msgs: Sequence[Mapping[str, Any]]) -> None:
    """把一整轮 assistant(tool_calls)+tool… 原子落库（一次 append_many / 一次 CAS）。

    旧实现逐条 append：assistant 写进去、某条 tool 落库失败就会在磁盘上留下
    「有 tool_calls 无回执」的非法历史。真实会话的 `_SessionSink` 提供 append_many；
    纯单测的假 session 只有 append 时保持逐条写（测试替身行为不变）。
    """
    messages = [assistant_msg, *tool_msgs]
    append_many = getattr(session, "append_many", None) if session is not None else None
    if callable(append_many):
        append_many(messages)
        return
    # 只有 append 的假 session / 内存 sink：没有事务可依赖，失败时尽量把已追加的
    # 那几条从 `.messages` 列表回滚掉，避免测试替身上残留半个工具轮。
    bucket = getattr(session, "messages", None)
    start = len(bucket) if isinstance(bucket, list) else None
    try:
        for message in messages:
            _persist(session, message)
    except Exception:
        if start is not None and isinstance(bucket, list) and len(bucket) > start:
            del bucket[start:]
        raise


def _tool_message(call_id: str, content: str) -> dict[str, Any]:
    """tool 回执消息形状：给取消占位与 `_cancel_calls` 复用。"""
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def _cancel_messages(calls: Sequence[Mapping[str, Any]], content: str) -> list[dict[str, Any]]:
    """给一组未执行的 tool_call 造回执占位（顺序与 tool_calls 一致）。"""
    return [_tool_message(str(call.get("id") or ""), content) for call in calls]


def _created_item(name: str, outcome: ToolOutcome) -> dict[str, str] | None:
    """write/edit 成功后返回本轮新建/修改的文件（旧 `createdPath()`，tools-ui.js:107）。"""
    if not outcome.ok or name not in ("write_file", "edit_file"):
        return None
    match = re.search(r"已(?:写入|追加|修改)\s+([^（\n]+)", str(outcome.output or ""))
    if not match:
        return None
    path = match.group(1).strip()
    return {"path": path, "name": path.replace("\\", "/").rsplit("/", 1)[-1]}


def _trim_written_args(call: dict[str, Any], args: Mapping[str, Any],
                       outcome: ToolOutcome) -> None:
    """把 write/edit 的正文参数换成 `{path, chars, appended, trimmed}`（旧 `trimWrittenArgs`）。

    迁移后浏览器不再组装历史，这一步必须由服务端做：否则每写一个文件，历史里就会
    多留一整份正文（assistant 参数一份、tool 结果一份），上下文白白翻倍。
    """
    if not outcome.ok:
        return
    fn = call.get("function")
    if not isinstance(fn, dict):
        return
    if str(fn.get("name") or "") not in ("write_file", "edit_file"):
        return
    content = args.get("content") if isinstance(args.get("content"), str) else ""
    new_text = args.get("new") if isinstance(args.get("new"), str) else ""
    if len(content) < TRIM_KEEP and len(new_text) < TRIM_KEEP:
        return
    slim = {
        "path": str(args.get("path") or args.get("file") or ""),
        "chars": len(content) or len(new_text),
        "appended": bool(args.get("append")),
        "trimmed": True,
    }
    fn["arguments"] = json.dumps(slim, ensure_ascii=False)


def _append_tool(msgs_history: list[dict[str, Any]], session: Any,
                 call_id: str, content: str) -> None:
    """工具消息同时进本次请求历史与落库通道（前端每个 push 后面都跟一次 save）。"""
    message = {"role": "tool", "tool_call_id": call_id, "content": content}
    msgs_history.append(message)
    _persist(session, message)


def _payload(view: SessionView, messages: Sequence[Mapping[str, Any]],
             tools: Sequence[Mapping[str, Any]] | None,
             chat_template_kwargs: Mapping[str, Any] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": view.alias,
        "messages": list(messages),
        "max_tokens": view.max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        # llama.cpp：在流式 SSE 的空 delta chunk 里附带 prompt_progress（total/cache/processed/time_ms）
        "return_progress": True,
    }
    if tools:
        payload["tools"] = list(tools)
        payload["tool_choice"] = "auto"
    if chat_template_kwargs:
        payload["chat_template_kwargs"] = dict(chat_template_kwargs)
    return payload


def _limit_of(view: SessionView, name: str) -> int:
    """该工具本轮的调用上限：0=每次都问，-1=不限；缺项按 0 处理（fail-closed）。"""
    return _int_or((view.tool_limits or {}).get(name), 0)


def _normalize_call(call: Mapping[str, Any], index: int) -> dict[str, Any]:
    """把上游的 tool_call 规整成会话里的形状；缺 id 的补一个稳定值。"""
    function = call.get("function") if isinstance(call.get("function"), Mapping) else {}
    arguments = function.get("arguments")
    return {
        "id": str(call.get("id") or f"call_{index + 1}"),
        "type": "function",
        "function": {
            "name": str(function.get("name") or ""),
            "arguments": arguments if isinstance(arguments, str) else json.dumps(
                dict(arguments or {}), ensure_ascii=False),
        },
    }


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _failed_message(failure: str, timing: "_Timing | None" = None) -> dict[str, Any]:
    return {
        "role": "assistant", "content": "", "failed": True,
        "failure": str(failure)[:600], "meta": _meta(None, timing),
    }
