# -*- coding: utf-8 -*-
"""回合收尾的纯辅助：消息 meta/用量、错误码、落库/回滚与整型兜底。"""
from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from agent.events import Builder
from agent.prompt import cap_reasoning
from agent.transport import StreamInterrupted, TransportError
from agent.view import SessionView

if TYPE_CHECKING:
    from agent.loop import _Timing

def _meta(usage: Mapping[str, Any] | None,
          timing: "_Timing | None" = None) -> dict[str, Any]:
    prompt = _int_or((usage or {}).get("prompt_tokens"), 0)
    completion = _int_or((usage or {}).get("completion_tokens"), 0)
    extra = timing.meta(completion) if timing is not None else {
        "ms": 0, "spd": 0, "ttft": 0, "at": 0}
    return {"p": prompt, "c": completion, "t": prompt + completion, **extra}


def _usage_event(builder: Builder, usage: Mapping[str, Any]):
    return builder.usage(
        _int_or(usage.get("prompt_tokens"), 0),
        _int_or(usage.get("completion_tokens"), 0),
        _int_or(usage.get("reasoning_tokens"), 0),
    )


def _usage_payload(usage: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return dict(usage) if usage else None


def _finish_reason(raw: Any) -> str:
    reason = str(raw or "stop")
    return reason if reason in {"stop", "length", "tool_calls"} else "stop"


def _error_code(exc: TransportError) -> str:
    if isinstance(exc, StreamInterrupted):
        return "upstream_interrupted"
    return "upstream_http" if getattr(exc, "status", 0) else "upstream_unreachable"


def _default_error_id() -> str:
    return f"e_{secrets.token_hex(2)}"


def _aborted(signal: Any) -> bool:
    return bool(signal is not None and getattr(signal, "aborted", False))


def _persist(session: Any, message: Mapping[str, Any]) -> None:
    """落库回调：没有 session（纯单测）就跳过。"""
    if session is None:
        return
    session.append(dict(message))


def _rollback_user(session: Any) -> bool:
    """撤回「这一轮刚写的提问」（旧 `rollbackBeforeStart()`）。

    只有落库层确认这一轮除了提问什么都没写时才成功；失败就保留提问，不影响收尾。
    """
    rollback = getattr(session, "rollback_user", None)
    if not callable(rollback):
        return False
    try:
        return bool(rollback())
    except Exception:  # noqa: BLE001 - 回滚失败不能挡住中断收尾
        return False


def _int_or(raw: Any, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _final_message(view: SessionView, answer: str, reasoning: str,
                   usage: Mapping[str, Any] | None,
                   timing: "_Timing | None" = None,
                   created: Sequence[Mapping[str, str]] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant", "content": answer, "model": view.alias, "meta": _meta(usage, timing),
    }
    if reasoning:
        message["reasoning"] = cap_reasoning(reasoning)
    if created:
        message["created"] = [dict(item) for item in created]
    return message
