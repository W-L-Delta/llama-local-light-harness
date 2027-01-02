# -*- coding: utf-8 -*-
"""工具轮的档位并发批次（设计 §13.6/§13.7）。

由 loop 在工具轮开始时调用。语义：

- 档位来自 view 的 ``trust_level`` / ``trust_base``：T1/T2 关闭并发，T3 上限 2，
  T4 上限 4；未识别的旧夹具值按旧逻辑兼容（缺省 2）；
- 只有连续一段 ≥2 个调用同时满足以下条件才并发：都在 ``view.tool_names`` 中、
  声明 ``parallel-read`` / ``parallel-safe``、分类为只读且来源是 TLH、
  参数静态预检通过、整段额度可由 ``QuotaGate.reserve_batch()`` 原子预留；
- 写类/重型/MCP/自建调用不进入并发；它们仍在 executor 内按既有权限、审批、
  路径安全与 ResourceGovernor 池（含 heavy / 每 MCP server 1）串行执行；
- 混合批次（自动只读 + 待审批/写调用）按原调用顺序分段：连续自动只读段并发，
  其余调用逐个串行；需要审批的调用在原位置发 tool.approval 并逐个等待，
  不会越过前面的调用先执行，也不占用工具池租约（executor 在审批通过后才取租约）；
- 整段只有全部无需审批的只读调用时才并发；任一条件不满足就返回 None，由 loop 走
  原串行路径（此时尚未发出任何事件）。并发段先按原顺序发出所有 tool.call，再并发
  执行，结果/历史/落库仍按原顺序结算；abort/cancel/异常都补齐未完成调用的回执。

审批等待期间不持有工具池/模型租约：模型槽位在 transport 结束后已释放，executor
在返回 pending 前没有申请工具池租约。
"""
from __future__ import annotations

from typing import Any

from agent import orchestration_engine as orchestration
from agent import resource_wire
from agent.executor import ExecutionCancelled, ToolOutcome
from agent.loop_guard_wire import guard_call, guard_events, guard_finish_round, wait_call
from agent.loop_messages import (_cancel_messages, _created_item, _parse_arguments,
                                 _persist_round, _tool_message, _trim_written_args)
from agent.loop_retry import execute_tool
from agent.loop_v2 import finish_extras
from core.tool_parallel import (PARALLEL_ATTRS, plan_parallel, run_parallel,
                                tool_concurrency_class, tool_parallel_attr,
                                trust_parallel_workers)

CANCEL_NOTE = "（已取消：操作者停止）"
_CANCELLED = object()


def _aborted(signal: Any) -> bool:
    return bool(getattr(signal, "aborted", False)) if signal is not None else False


def _source_of(name: str) -> str:
    try:
        return str(resource_wire.tool_source(name)[0] or "tlh").strip().lower()
    except Exception:  # noqa: BLE001 - 来源解析失败按 TLH 保守处理
        return "tlh"


def _call_eligible(t: Any, allowed: set[str], name: str, args: Any,
                   attrs: dict[str, Any], sources: dict[str, str]) -> bool:
    if not name or name not in allowed:
        return False
    if name == "view_image" and not bool(getattr(t.view, "vision", False)):
        return False
    if not t.quota.args_valid(name, args):
        return False
    record = attrs.get(name)
    if tool_parallel_attr(record) not in PARALLEL_ATTRS:
        return False
    if tool_concurrency_class(name, record) != "read":
        return False
    return sources.get(name, "tlh") == "tlh"


def _batch_worker(t: Any):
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
    return worker


def _run_group(t: Any, assistant_msg: dict[str, Any], round_tools: list[dict[str, Any]],
               group: list[tuple[dict[str, Any], str, Any]],
               attrs: dict[str, Any], sources: dict[str, str], workers: int):
    """并发执行一个连续段；额度预留失败返回 None（未发任何事件）。"""
    names = [name for _call, name, _args in group]
    reservations = t.quota.reserve_batch(names)
    if reservations is None:
        return None
    view = t.view
    plan = plan_parallel(names, attrs, approvals=[False] * len(names),
                         max_workers=workers,
                         trust_level=getattr(view, "trust_level", ""),
                         trust_base=getattr(view, "trust_base", ""), sources=sources)
    if not plan.use_parallel:
        t.quota.abandon_many(reservations)
        return None

    for call, name, args in group:
        call_event = t.builder.tool_call(call["id"], name, args)
        t.open_calls.append(call_event.call_id)
        orchestration.call_started(t, call_event.call_id)
        yield call_event

    payloads = [{"index": i, "call_id": call["id"], "name": name, "args": args}
                for i, (call, name, args) in enumerate(group)]
    outcomes = run_parallel(payloads, _batch_worker(t), attributes=attrs,
                            approvals=[False] * len(names), max_workers=plan.workers,
                            trust_level=getattr(view, "trust_level", ""),
                            trust_base=getattr(view, "trust_base", ""), sources=sources)
    if outcomes is None:                     # 理论不可达：同一份 plan 条件；不重发 call
        outcomes = [_batch_worker(t)(payload) for payload in payloads]
    yield from resource_wire.flush_resources(t)

    cancelled = False
    for (call, name, args), reservation, outcome in zip(group, reservations, outcomes,
                                                        strict=True):
        call_id = call["id"]
        if outcome is _CANCELLED:
            cancelled = True
            t.quota.abandon(reservation)
            if call_id in t.open_calls:
                t.open_calls.remove(call_id)
            orchestration.call_finished(t, call_id)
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
                    orchestration.approval_pending(t, call_id, name, pending)
                    yield t.builder.tool_approval(
                        call_id, name, args,
                        ticket=str(pending.get("ticket") or ""),
                        reason=str(pending.get("reason") or ""),
                        risks=tuple(pending.get("risks") or ()),
                        expires_in=int(pending.get("expires_in") or 0))
                    outcome = wait_call(t, t.executor.resume, pending, signal=t.signal)
                    orchestration.approval_resolved(t, call_id, outcome)
            except ExecutionCancelled:
                cancelled = True
                outcome = ToolOutcome(ok=False, output=CANCEL_NOTE)
        if call_id in t.open_calls:
            t.open_calls.remove(call_id)
        orchestration.call_finished(t, call_id)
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
    return cancelled


def _serial_call(t: Any, assistant_msg: dict[str, Any], round_tools: list[dict[str, Any]],
                 index: int, call: dict[str, Any], name: str, args: Any):
    """逐个串行处理一个调用；与 loop 原串行路径同序，返回 True 表示已终止。"""
    from agent import loop as loop_api

    calls = assistant_msg["tool_calls"]
    if _aborted(t.signal):
        pending_calls = calls[index:]
        _persist_round(t.session, assistant_msg,
                       [*round_tools, *_cancel_messages(pending_calls, CANCEL_NOTE)])
        yield from loop_api._cancel_calls(t.builder, t.session, t.msgs_history,
                                          pending_calls, t.turn, t.usage, t.timing,
                                          created=t.created, persist=False,
                                          open_calls=t.open_calls)
        return True
    call_event = t.builder.tool_call(call["id"], name, args)
    t.open_calls.append(call_event.call_id)
    orchestration.call_started(t, call_event.call_id)
    yield call_event
    force, reservation = t.quota.admit(name, args)
    begin = resource_wire.begin_call(t.executor, call["id"], name, turn_id=t.turn)
    try:
        outcome = yield from orchestration.execute_tool(t, name, args, force=force)
        for inner in getattr(outcome, "events", ()) or ():
            yield inner
        t.quota.seen(outcome, reservation)
        if outcome.pending:
            pending = outcome.pending
            if str(pending.get("kind") or "") == "ask":
                yield t.builder.tool_ask(
                    call["id"], str(pending.get("question") or ""),
                    tuple(pending.get("options") or ()),
                    ticket=str(pending.get("ticket") or ""),
                    expires_in=int(pending.get("expires_in") or 0))
                outcome = wait_call(t, t.executor.resume_ask, pending, signal=t.signal)
            else:
                orchestration.approval_pending(t, call["id"], name, pending)
                yield t.builder.tool_approval(
                    call["id"], name, args,
                    ticket=str(pending.get("ticket") or ""),
                    reason=str(pending.get("reason") or ""),
                    risks=tuple(pending.get("risks") or ()),
                    expires_in=int(pending.get("expires_in") or 0))
                outcome = wait_call(t, t.executor.resume, pending, signal=t.signal)
                orchestration.approval_resolved(t, call["id"], outcome)
        yield from resource_wire.flush_resources(t)
    except ExecutionCancelled:
        yield from resource_wire.flush_resources(t)
        t.quota.abandon(reservation)
        pending_calls = calls[index + 1:]
        _persist_round(t.session, assistant_msg,
                       [*round_tools, _tool_message(call["id"], CANCEL_NOTE),
                        *_cancel_messages(pending_calls, CANCEL_NOTE)])
        yield t.builder.tool_result(call["id"], False, CANCEL_NOTE, False)
        if call["id"] in t.open_calls:
            t.open_calls.remove(call["id"])
        t.msgs_history.append(_tool_message(call["id"], CANCEL_NOTE))
        yield from loop_api._cancel_calls(t.builder, t.session, t.msgs_history,
                                          pending_calls, t.turn, t.usage, t.timing,
                                          created=t.created, persist=False,
                                          open_calls=t.open_calls, extras=finish_extras(t))
        return True
    finally:
        resource_wire.end_call(t.executor, begin)

    result_event = t.builder.tool_result(call["id"], outcome.ok, outcome.output,
                                         outcome.truncated)
    if call["id"] in t.open_calls:
        t.open_calls.remove(call["id"])
    orchestration.call_finished(t, call["id"])
    yield result_event
    _trim_written_args(call, args, outcome)
    item = _created_item(name, outcome)
    if item:
        t.created.append(item)
    result_msg = {"role": "tool", "tool_call_id": call["id"], "content": outcome.output}
    if outcome.images:
        result_msg["attachment_ids"] = list(outcome.images)
    t.msgs_history.append(result_msg)
    round_tools.append(result_msg)
    plan_progress = bool(
        name == "update_plan" and getattr(outcome, "ok", False)
        and getattr(t, "orchestration", None) is not None)
    guard_call(t, name, args, outcome, plan_progress=plan_progress)
    return False


def _cancel_run_tail(t: Any, assistant_msg: dict[str, Any],
                     round_tools: list[dict[str, Any]], start: int):
    """并发段内出现取消：未执行调用补占位与取消回执，并产出终止帧。"""
    from agent import loop as loop_api

    remaining = assistant_msg["tool_calls"][start:]
    if remaining:
        _persist_round(t.session, assistant_msg,
                       [*round_tools, *_cancel_messages(remaining, CANCEL_NOTE)])
        yield from loop_api._cancel_calls(t.builder, t.session, t.msgs_history,
                                          remaining, t.turn, t.usage, t.timing,
                                          created=t.created, persist=False,
                                          open_calls=t.open_calls, extras=finish_extras(t))
        return True
    _persist_round(t.session, assistant_msg, round_tools)
    yield from loop_api._finish_abort(t.builder, t.session, t.turn, "", "", "",
                                      t.usage, t.timing, created=t.created,
                                      extras=finish_extras(t))
    return True


def _run_mixed(t: Any, assistant_msg: dict[str, Any], round_tools: list[dict[str, Any]],
               parsed: list[tuple[dict[str, Any], str, Any]], eligible: list[bool],
               attrs: dict[str, Any], sources: dict[str, str], workers: int):
    """混合批次：连续自动只读段并发，其余调用在原位置逐个串行。"""
    from agent import loop as loop_api

    calls = assistant_msg["tool_calls"]
    index, total = 0, len(calls)
    while index < total:
        if _aborted(t.signal):
            pending_calls = calls[index:]
            _persist_round(t.session, assistant_msg,
                           [*round_tools, *_cancel_messages(pending_calls, CANCEL_NOTE)])
            yield from loop_api._cancel_calls(t.builder, t.session, t.msgs_history,
                                              pending_calls, t.turn, t.usage, t.timing,
                                              created=t.created, persist=False,
                                              open_calls=t.open_calls)
            return True
        if eligible[index]:
            end = index
            while end < total and eligible[end]:
                end += 1
            if end - index >= 2:
                result = yield from _run_group(
                    t, assistant_msg, round_tools, parsed[index:end], attrs, sources, workers)
                if result is None:
                    for pos in range(index, end):
                        if (yield from _serial_call(t, assistant_msg, round_tools, pos,
                                                   *parsed[pos])):
                            return True
                elif result:
                    return (yield from _cancel_run_tail(t, assistant_msg, round_tools, end))
                index = end
                continue
        if (yield from _serial_call(t, assistant_msg, round_tools, index, *parsed[index])):
            return True
        index += 1
    guard_finish_round(t)
    for event in guard_events(t, t.builder):
        yield event
    _persist_round(t.session, assistant_msg, round_tools)
    return False


def _run_all_parallel(t: Any, assistant_msg: dict[str, Any], round_tools: list[dict[str, Any]],
                      parsed: list[tuple[dict[str, Any], str, Any]],
                      attrs: dict[str, Any], sources: dict[str, str], workers: int):
    result = yield from _run_group(t, assistant_msg, round_tools, parsed, attrs, sources,
                                   workers)
    if result is None:
        return None
    cancelled = result
    guard_finish_round(t)
    for event in guard_events(t, t.builder):
        yield event
    _persist_round(t.session, assistant_msg, round_tools)
    if cancelled:
        from agent import loop as loop_api

        yield from loop_api._finish_abort(t.builder, t.session, t.turn, "", "", "",
                                          t.usage, t.timing, created=t.created,
                                          extras=finish_extras(t))
        return True
    return False


def run_parallel_round(t: Any, assistant_msg: dict[str, Any],
                       round_tools: list[dict[str, Any]]):
    """生成器：处理整批并发/混合分段返回 True/False；不适合并发时返回 None。"""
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
    attrs = dict(getattr(view, "tool_parallel", {}) or {})
    workers = trust_parallel_workers(getattr(view, "trust_level", ""),
                                     getattr(view, "trust_base", ""))
    if workers < 2:
        return None
    allowed = set(getattr(view, "tool_names", ()) or ())
    sources = {name: _source_of(name) for name in names}
    eligible = [_call_eligible(t, allowed, name, args, attrs, sources)
                for _call, name, args in parsed]
    # 只对连续自动只读段并发；跨过串行/待审批调用可能破坏写屏障，
    # 所以 [只读, 写, 只读] 这种没有相邻自动只读段的批次整体回退串行。
    has_run = any(eligible[i] and eligible[i + 1] for i in range(len(eligible) - 1))
    if not has_run:
        return None
    if _aborted(t.signal):
        return None
    if all(eligible):
        return (yield from _run_all_parallel(t, assistant_msg, round_tools, parsed,
                                             attrs, sources, workers))
    return (yield from _run_mixed(t, assistant_msg, round_tools, parsed, eligible,
                                  attrs, sources, workers))
