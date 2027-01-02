# -*- coding: utf-8 -*-
"""保守的只读工具并发批次（设计 §13.6/§13.7 第一版）。

由 loop 在工具轮开始时调用。只有整批调用同时满足以下条件才并发执行：

- 至少 2 个调用，且都在 `view.tool_names` 中；
- 工具声明 `parallel-read` / `parallel-safe`（目录默认只给只读、无审批工具）；
- 全部无需审批（`approvals` 全假，只读工具不会触发审批）；
- 整批额度可由 `QuotaGate.reserve_batch()` 原子预留（任一不足则回退串行）；
- `view_image` 要求当前实例具备视觉。

任一条件不满足就返回 None，由 loop 走原来的串行路径（此时尚未发出任何事件）。
满足时先按原顺序发出所有 `tool.call`，再并发执行，结果/历史/落库仍按原顺序结算。
"""
from __future__ import annotations

from typing import Any

from agent.executor import ExecutionCancelled, ToolOutcome
from agent import resource_wire
from agent.loop_guard_wire import guard_call, guard_events, guard_finish_round, wait_call
from agent.loop_messages import (_created_item, _parse_arguments, _persist_round,
                                 _tool_message, _trim_written_args)
from agent.loop_retry import execute_tool
from core.tool_parallel import DEFAULT_MAX_WORKERS, plan_parallel, run_parallel

CANCEL_NOTE = "（已取消：操作者停止）"
_CANCELLED = object()


def _aborted(signal: Any) -> bool:
    return bool(getattr(signal, "aborted", False)) if signal is not None else False


def run_parallel_round(t: Any, assistant_msg: dict[str, Any],
                       round_tools: list[dict[str, Any]]):
    """生成器：处理整批并发返回 True/False；不适合并发时返回 None。"""
    calls = list(assistant_msg.get("tool_calls") or ())
    if len(calls) < 2:
        return None
    parsed = []
    names = []
    for call in calls:
        function = call.get("function") or {}
        name = str(function.get("name") or "")
        args = _parse_arguments(function.get("arguments"))
        parsed.append((call, name, args))
        names.append(name)
    view = t.view
    allowed = set(getattr(view, "tool_names", ()) or ())
    if any(not name or name not in allowed for name in names):
        return None
    if any(name == "view_image" and not bool(getattr(view, "vision", False))
           for name in names):
        return None
    if any(not t.quota.args_valid(name, args)
           for _call, name, args in parsed):
        return None
    attrs = dict(getattr(view, "tool_parallel", {}) or {})
    plan = plan_parallel(names, attrs, approvals=[False] * len(names),
                         max_workers=DEFAULT_MAX_WORKERS)
    if not plan.use_parallel:
        return None
    if _aborted(t.signal):
        return None
    reservations = t.quota.reserve_batch(names)
    if reservations is None:
        return None

    for call, name, args in parsed:
        call_event = t.builder.tool_call(call["id"], name, args)
        t.open_calls.append(call_event.call_id)
        yield call_event

    payloads = [{"index": i, "call_id": call["id"], "name": name, "args": args}
                for i, (call, name, args) in enumerate(parsed)]

    def worker(payload: dict[str, Any]) -> Any:
        if _aborted(t.signal):
            return _CANCELLED
        begin = resource_wire.begin_call(t.executor, payload["call_id"], payload["name"],
                                         turn_id=getattr(t, "turn", ""))
        try:
            return execute_tool(t, payload["name"], payload["args"])
        except ExecutionCancelled:
            return _CANCELLED
        finally:
            resource_wire.end_call(t.executor, begin)

    outcomes = run_parallel(payloads, worker, attributes=attrs,
                            approvals=[False] * len(names),
                            max_workers=DEFAULT_MAX_WORKERS)
    if outcomes is None:                     # 理论不可达：同一份 plan 条件；不重发 call
        outcomes = [worker(payload) for payload in payloads]
    yield from resource_wire.flush_resources(t)

    cancelled = False
    for (call, name, args), reservation, outcome in zip(parsed, reservations, outcomes, strict=True):
        call_id = call["id"]
        if outcome is _CANCELLED:
            cancelled = True
            t.quota.abandon(reservation)
            if call_id in t.open_calls:
                t.open_calls.remove(call_id)
            yield t.builder.tool_result(call_id, False, CANCEL_NOTE, False)
            msg = _tool_message(call_id, CANCEL_NOTE)
            t.msgs_history.append(msg)
            round_tools.append(msg)
            continue
        t.quota.seen(outcome, reservation)
        if getattr(outcome, "pending", None):
            pending = outcome.pending
            try:
                if str(pending.get("kind") or "") == "ask":
                    yield t.builder.tool_ask(
                        call_id, str(pending.get("question") or ""),
                        tuple(pending.get("options") or ()),
                        ticket=str(pending.get("ticket") or ""),
                        expires_in=int(pending.get("expires_in") or 0))
                    outcome = wait_call(t, t.executor.resume_ask, pending, signal=t.signal)
                else:
                    yield t.builder.tool_approval(
                        call_id, name, args,
                        ticket=str(pending.get("ticket") or ""),
                        reason=str(pending.get("reason") or ""),
                        risks=tuple(pending.get("risks") or ()),
                        expires_in=int(pending.get("expires_in") or 0))
                    outcome = wait_call(t, t.executor.resume, pending, signal=t.signal)
            except ExecutionCancelled:
                cancelled = True
                outcome = ToolOutcome(ok=False, output=CANCEL_NOTE)
        if call_id in t.open_calls:
            t.open_calls.remove(call_id)
        yield t.builder.tool_result(call_id, outcome.ok, outcome.output, outcome.truncated)
        _trim_written_args(call, args, outcome)
        item = _created_item(name, outcome)
        if item:
            t.created.append(item)
        result_msg = {"role": "tool", "tool_call_id": call_id, "content": outcome.output}
        if outcome.images:
            result_msg["attachment_ids"] = list(outcome.images)
        t.msgs_history.append(result_msg)
        round_tools.append(result_msg)
        guard_call(t, name, args, outcome)

    guard_finish_round(t)
    for event in guard_events(t, t.builder):
        yield event
    _persist_round(t.session, assistant_msg, round_tools)
    return True if cancelled else False
