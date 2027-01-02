# -*- coding: utf-8 -*-
"""受控 worker 循环：串行执行、只读工具面、共享父回合预算/用量/上下文账本。

`run_worker` 是生成器：每产生一个事件就 `yield` 给调用方（根回合循环），
最终 `return` 状态字典。这样 worker 的待审批调用可以把 `tool.approval`
实时送到根回合事件流里，再由 `executor.resume` 逐个等待决定：

- 批准：带票据执行，继续 worker 下一轮；
- 拒绝 / 超时 / 票据失效：把执行面的拒绝结果作为 tool 消息交回 worker 模型；
- 取消 / worker 超时：补 tool.result 取消回执，worker 状态标 cancelled/failed。
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Sequence

from agent.events import ToolApproval, ToolCall, ToolResult
from agent.executor import ExecutionCancelled
from agent.loop_guard_wire import wait_call
from agent.loop_messages import _normalize_call, _parse_arguments
from agent.orchestration_model import call_model, note_budget
from agent.orchestration_state import AgentNode
from agent.prompt import is_en_lang, sanitize_answer

WORKER_TOOL_FAIL = "工具不在 worker 的只读允许范围：{}"
WORKER_APPROVAL_SKIP = "worker 不等待人工审批，已跳过该调用"
WORKER_CANCELLED = "worker 已取消"
WORKER_CANCEL_APPROVAL = "worker 已取消（审批未完成）"


def _system_prompt(en: bool, names: Sequence[str]) -> str:
    tools = ", ".join(names) if names else ("(none)" if en else "（无）")
    if en:
        return (
            "You are a controlled worker subagent. Use only the read-only tools "
            "provided here: " + tools + ". Never dispatch another agent, update the "
            "parent plan, write files, or run commands. Return a concise, verifiable "
            "result for the parent agent, with evidence and unresolved items."
        )
    return (
        "你是受控 worker 子代理。只能使用这里提供的只读工具：" + tools +
        "。不得再派发子代理、不得改写父计划、不得写文件或执行命令。"
        "请向主代理返回简洁、可核验的结果摘要，并说明依据与未完成项。"
    )


def _snapshot_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, int]:
    keys = ("prompt_tokens", "completion_tokens", "total_tokens",
            "cached_tokens", "reasoning_tokens", "rounds")
    return {key: max(0, int(after.get(key, 0) or 0) - int(before.get(key, 0) or 0))
            for key in keys}


class _DeadlineSignal:
    """把「父回合取消」与「worker 超时」合成一个只读 signal 交给执行面/审批等待。"""

    def __init__(self, base: Any, deadline: float) -> None:
        self._base = base
        self._deadline = deadline

    @property
    def aborted(self) -> bool:
        if bool(getattr(self._base, "aborted", False)):
            return True
        return time.monotonic() >= self._deadline

    @property
    def reason(self) -> str:
        base_reason = str(getattr(self._base, "reason", "") or "")
        if bool(getattr(self._base, "aborted", False)):
            return base_reason or "已取消"
        if time.monotonic() >= self._deadline:
            return "worker 超时"
        return base_reason


def approval_decision(outcome: Any) -> str:
    """把 resume 返回的结果归成审计决策（执行面仍拥有票据核销权威）。"""
    if bool(getattr(outcome, "ok", False)):
        return "approved"
    text = str(getattr(outcome, "output", "") or "")
    if "超时" in text:
        return "timeout"
    if "失效" in text:
        return "gone"
    return "denied"


def _stop_state(t: Any, deadline: float) -> tuple[str, str]:
    if time.monotonic() >= deadline:
        return "failed", "worker 超时"
    if bool(getattr(getattr(t, "signal", None), "aborted", False)):
        return "cancelled", "父回合已取消"
    return "cancelled", WORKER_CANCELLED


def run_worker(t: Any, controller: Any, worker: AgentNode, *,
               executor: Any, max_rounds: int, timeout_s: float = 60.0):  # noqa: ANN201
    """跑一个 worker（生成器）：逐个产出事件，最终 return 结果字典。"""
    allowed = [str(x) for x in worker.tools]
    schema = []
    for item in getattr(t, "tools", None) or ():
        fn = item.get("function") if isinstance(item, Mapping) else None
        name = str((fn or {}).get("name") or "") if isinstance(fn, Mapping) else ""
        if name in allowed:
            schema.append(item)
    en = is_en_lang(getattr(t, "lang", "zh"))
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _system_prompt(en, allowed)},
        {"role": "user", "content": str(worker.task or "")},
    ]
    before = t.usage_ledger.snapshot()
    deadline = time.monotonic() + max(0.0, float(timeout_s or 0.0))
    executor_signal = _DeadlineSignal(getattr(t, "signal", None), deadline)
    state = "done"
    error = ""
    summary = ""
    rounds = 0
    for round_no in range(1, max(1, int(max_rounds or 1)) + 1):
        if bool(getattr(t.signal, "aborted", False)):
            state, error = "cancelled", "父回合已取消"
            break
        if time.monotonic() >= deadline:
            state, error = "failed", "worker 超时"
            break
        if getattr(t, "budget", None) is not None and t.budget.exhausted():
            state, error = "failed", "回合预算已耗尽：" + t.budget.exhausted()
            break
        t.model_round = int(getattr(t, "model_round", 0) or 0) + 1
        call = call_model(t, messages, tools=schema or None, agent_id=worker.id,
                          round_no=round_no, deadline=deadline)
        for event in call.events:
            yield event
        exhausted = note_budget(getattr(t, "budget", None), call.timing, call.usage,
                                resource_wait_ms=getattr(call, "resource_wait_ms", 0))
        if exhausted and not getattr(t, "budget_reason", ""):
            t.budget_reason = exhausted
        if call.error:
            if call.aborted or bool(getattr(t.signal, "aborted", False)):
                state, error = "cancelled", WORKER_CANCELLED
            else:
                state, error = "failed", "worker 模型调用失败：" + call.error
            break
        rounds = round_no
        if not call.tool_calls:
            summary = sanitize_answer(call.answer).strip()
            if not summary:
                state, error = "failed", "worker 未返回摘要"
            break
        normalized = []
        for index, raw in enumerate(call.tool_calls):
            item = _normalize_call(raw, index)
            raw_id = str(item["id"] or "call")
            item["id"] = "%s:r%d:%s" % (worker.id, round_no, raw_id)
            normalized.append(item)
        assistant = {"role": "assistant", "content": sanitize_answer(call.answer),
                     "tool_calls": normalized}
        messages.append(assistant)
        stop = False
        for item in normalized:
            if bool(getattr(t.signal, "aborted", False)):
                state, error, stop = "cancelled", "父回合已取消", True
                break
            name = str(((item.get("function") or {}).get("name")) or "")
            args = _parse_arguments((item.get("function") or {}).get("arguments"))
            call_id = str(item["id"])
            yield t.builder.emit(ToolCall, agent_id=worker.id, call_id=call_id,
                                 name=name, arguments=args)
            controller.call_started(t, call_id)
            output = ""
            ok = False
            truncated = False
            if name not in allowed:
                output = WORKER_TOOL_FAIL.format(name)
            else:
                force, reservation = t.quota.admit(name, args)
                try:
                    outcome = executor.run(name, args, signal=executor_signal,
                                           force_confirm=force)
                    t.quota.seen(outcome, reservation)
                except ExecutionCancelled:
                    t.quota.abandon(reservation)
                    state, error = _stop_state(t, deadline)
                    stop = True
                    output = WORKER_CANCELLED
                except Exception as exc:  # noqa: BLE001 - 工具失败回给 worker 模型
                    t.quota.abandon(reservation)
                    output = "worker 工具执行失败：" + (str(exc) or type(exc).__name__)
                else:
                    pending = getattr(outcome, "pending", None)
                    resume = getattr(executor, "resume", None)
                    if pending and str((pending or {}).get("kind") or "") == "approval" \
                            and callable(resume):
                        reason = str(pending.get("reason") or "")
                        controller.approval_pending(call_id, worker.id, name, reason, pending)
                        yield t.builder.emit(
                            ToolApproval, agent_id=worker.id, call_id=call_id, name=name,
                            arguments=args, ticket=str(pending.get("ticket") or ""),
                            reason=reason,
                            risks=tuple(str(x) for x in pending.get("risks") or ()),
                            expires_in=int(pending.get("expires_in") or 0))
                        try:
                            outcome = wait_call(t, resume, pending, signal=executor_signal)
                            controller.approval_resolved(call_id, approval_decision(outcome))
                        except ExecutionCancelled:
                            controller.approval_resolved(call_id, "cancelled")
                            state, error = _stop_state(t, deadline)
                            stop = True
                            output = WORKER_CANCEL_APPROVAL
                        except Exception as exc:  # noqa: BLE001 - 等待/续跑异常也不能留下无回执调用
                            controller.approval_resolved(call_id, "denied")
                            output = ("worker 审批等待失败："
                                      + (str(exc) or type(exc).__name__))
                        else:
                            ok = bool(outcome.ok)
                            output = str(outcome.output or "")
                            truncated = bool(outcome.truncated)
                    elif pending:
                        output = WORKER_APPROVAL_SKIP
                    else:
                        ok, output = bool(outcome.ok), str(outcome.output or "")
                        truncated = bool(outcome.truncated)
            yield t.builder.emit(
                ToolResult, agent_id=worker.id, call_id=call_id, ok=ok,
                output=output, truncated=truncated)
            controller.call_finished(t, call_id)
            messages.append({"role": "tool", "tool_call_id": call_id, "content": output})
            if stop:
                break
        controller._save()
        if stop:
            break
    else:
        state, error = "failed", "worker 达到轮次上限仍未结束"
    after = t.usage_ledger.snapshot()
    return {"state": state, "summary": summary, "error": error,
            "rounds": rounds, "usage": _snapshot_delta(before, after)}
