# -*- coding: utf-8 -*-
"""编排阶段的模型调用：复用同一 transport / payload 构造 / 用量账本。

计划生成与 worker 都不发 message.delta，避免子代理文本混入根回答；两者只发
model.usage 与各自的编排事件。调用失败以返回值表达，由上层降级或标记失败。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from agent.events import MessageDelta, PromptProgress
from agent import resource_wire
from agent.loop_finalize import _Timing
from agent.loop_messages import _payload
from agent.loop_v2 import record_model_usage
from agent.transport import (StreamAborted, StreamEnd, StreamInterrupted,
                             TransportError)


@dataclass
class ModelCall:
    answer: str = ""
    reasoning: str = ""
    finish_reason: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: Mapping[str, Any] | None = None
    timing: Any = None
    events: list[Any] = field(default_factory=list)
    error: str = ""
    aborted: bool = False
    resource_wait_ms: int = 0


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, Mapping):
                parts.append(str(item.get("text") or ""))
        return "".join(parts)
    return str(value or "")


def _usage_host(t: Any, timing: _Timing, payload: dict[str, Any],
                answer: str, reasoning: str) -> Any:
    return SimpleNamespace(
        builder=t.builder,
        usage_ledger=t.usage_ledger,
        context_ledger=getattr(t, "context_ledger", None),
        timing=timing,
        _last_prompt_chars=len(json.dumps(payload, ensure_ascii=False)),
        _last_completion_chars=len(answer) + len(reasoning),
    )


def call_model(t: Any, messages: Sequence[Mapping[str, Any]], *,
               tools: Sequence[Mapping[str, Any]] | None = None,
               agent_id: str | None = None, round_no: int = 1,
               deadline: float | None = None) -> ModelCall:
    """跑一次不带流式正文的模型调用；usage 事件按 envelope agent_id 归属。"""
    timing = _Timing()
    payload = _payload(t.view, messages, tools, t.chat_template_kwargs)
    result = ModelCall(timing=timing)
    end: StreamEnd | None = None
    answer: list[str] = []
    reasoning: list[str] = []
    if deadline is not None and time.monotonic() >= deadline:
        result.error = "timeout"
        return result
    acquire_events, handle, acquire_error = resource_wire.run_model_acquire(
        t, agent_id=agent_id,
        owner="worker" if agent_id and agent_id != "root" else "turn")
    result.events.extend(acquire_events)
    if handle is None:
        if resource_wire.is_aborted(getattr(t, "signal", None)):
            result.aborted = True
            result.error = "cancelled"
            return result
        detail = "" if acquire_error is None else str(acquire_error)
        result.error = "resource_unavailable" + (("：" + detail) if detail else "")
        return result
    result.resource_wait_ms = int(getattr(handle, "waited_ms", 0) or 0)
    try:
        for item in t.transport.stream(payload, t.signal):
            if deadline is not None and time.monotonic() > deadline:
                result.error = "timeout"
                return result
            if isinstance(item, StreamEnd):
                end = item
                timing.absorb(item.timings)
            elif isinstance(item, PromptProgress):
                continue
            elif isinstance(item, MessageDelta):
                timing.mark_first()
                if item.channel == "reasoning":
                    reasoning.append(item.text)
                else:
                    answer.append(item.text)
    except StreamAborted:
        result.error = "cancelled"
        result.aborted = True
        return result
    except StreamInterrupted as exc:
        result.answer = "".join(answer)
        result.reasoning = "".join(reasoning)
        result.error = str(exc) or "interrupted"
        return result
    except TransportError as exc:
        result.error = str(exc) or type(exc).__name__
        return result
    finally:
        resource_wire.release_model(handle)
    result.answer = "".join(answer)
    result.reasoning = "".join(reasoning)
    if end is None:
        result.error = "upstream_empty"
        return result
    result.finish_reason = str(end.finish_reason or "")
    result.tool_calls = [dict(c) for c in (end.tool_calls or [])
                         if isinstance(c, Mapping)]
    result.usage = end.usage if end.usage else None
    if end.interrupted:
        result.error = str(end.failure or "interrupted")
    if result.usage:
        host = _usage_host(t, timing, payload, result.answer, result.reasoning)
        result.events.append(record_model_usage(
            host, result.usage, round_no=round_no, agent_id=agent_id))
        # 该调用已在 note_budget() 里按 usage 计入预算；同步水位，避免下一次
        # budget_finish_round 通过 ledger 增量把同一批 token 再记一次。
        ledger = getattr(t, "usage_ledger", None)
        if ledger is not None:
            t._budget_usage_seen = (
                int(getattr(ledger, "prompt_tokens", 0) or 0)
                + int(getattr(ledger, "completion_tokens", 0) or 0))
    return result


def note_budget(budget: Any, timing: _Timing | None,
                usage: Mapping[str, Any] | None, resource_wait_ms: int = 0) -> str:
    """把一次编排水位调用计入共享回合预算，返回耗尽原因（未耗尽为空）。"""
    if budget is None:
        return ""
    wall_ms = 0
    if timing is not None and getattr(timing, "t0", 0):
        wall_ms = max(0, int((time.monotonic() - float(timing.t0)) * 1000))
    tokens = 0
    try:
        tokens = int((usage or {}).get("prompt_tokens") or 0) + int(
            (usage or {}).get("completion_tokens") or 0)
    except (TypeError, ValueError):
        tokens = 0
    wait_ms = max(0, int(resource_wait_ms or 0))
    budget.note_round(active_ms=max(0, wall_ms - wait_ms), tokens=tokens)
    return str(budget.exhausted() or "")


def last_operator_text(t: Any, limit: int = 12000) -> str:
    """取本轮最后一条操作者输入的可读文本，作为规划任务描述。"""
    for message in reversed(list(getattr(t, "msgs_history", ()) or ())):
        if isinstance(message, Mapping) and message.get("role") == "user":
            text = _text(message.get("content"))
            return text[:limit]
    return ""
