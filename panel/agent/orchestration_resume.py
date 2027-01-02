# -*- coding: utf-8 -*-
"""显式中断续跑：只读预览、会话回执修复与父计划安全续跑。

安全语义：
- 恢复只把状态标 interrupted/cancelled，**从不自动重放工具或模型调用**；
- 会话历史里末尾未闭合的 tool_call 补一条取消回执（非末尾的悬空调用拒绝续跑）；
- 续跑由操作者显式发起：新建回合携带父计划，只重试未完成步骤；已完成/已跳过
  步骤与证据原样保留，重规划上限与已用次数沿用父计划；
- 预算按新回合重新计算（父回合预算/用量写入 resume_info 供审计），不合并计数；
- 每个父运行最多被显式续跑一次（resumed_by），之后从未完成的续跑回合继续。
"""
from __future__ import annotations

from typing import Any

from agent.orchestration_state import ConversationRun, Plan
from agent.orchestration_store import OrchestrationStore

RESUMABLE_RUN = frozenset({"interrupted", "cancelled"})
KEEP_STEP = frozenset({"done", "skipped"})
INTERRUPT_NOTE = "（回合中断：该调用未执行或未返回结果，已按取消处理；续跑不会自动重放）"
FAILED_NOTE = "上次失败："


class ResumeError(RuntimeError):
    """续跑/放弃被拒绝；code 与 status 供 HTTP 层映射。"""

    def __init__(self, message: str, *, code: str = "resume_invalid",
                 status: int = 409) -> None:
        super().__init__(message)
        self.code = str(code or "resume_invalid")
        self.status = int(status)


def _store(store: OrchestrationStore | None) -> OrchestrationStore:
    return store if store is not None else OrchestrationStore()


def remaining_steps(run: ConversationRun) -> list[str]:
    if run.plan is None:
        return []
    return [step.id for step in run.plan.steps if step.status not in KEEP_STEP]


def _validate(run: ConversationRun | None, conv: str, parent_turn_id: str,
              *, resumed_by: str = "") -> ConversationRun:
    if run is None:
        raise ResumeError("找不到编排运行记录：" + parent_turn_id, code="not_found", status=404)
    if run.conv != conv:
        raise ResumeError("运行记录不属于该会话", code="not_found", status=404)
    if run.abandoned:
        raise ResumeError("该运行已放弃，不能再续跑", code="abandoned", status=409)
    if run.resumed_by and run.resumed_by != resumed_by:
        raise ResumeError("该运行已续跑过（续跑回合 %s）；请从最新回合继续或放弃"
                          % run.resumed_by, code="already_resumed", status=409)
    if run.strategy != "plan_execute" or run.plan is None:
        raise ResumeError("只有「计划-执行」且已生成计划的运行可以续跑",
                          code="not_plan", status=409)
    if run.status not in RESUMABLE_RUN:
        raise ResumeError("当前运行状态为 %s，只有已中断或已取消的运行可以续跑"
                          % run.status, code="not_interrupted", status=409)
    if run.plan.status == "cancelled":
        raise ResumeError("计划已取消，不能续跑", code="plan_cancelled", status=409)
    if not remaining_steps(run):
        raise ResumeError("计划没有剩余步骤可续跑", code="nothing_left", status=409)
    return run


def _prepare_parent(store: OrchestrationStore, conv: str, parent_turn_id: str,
                    *, resumed_by: str = "") -> ConversationRun:
    run = store.load(conv, parent_turn_id)
    if run is None:
        _validate(None, conv, parent_turn_id)
    assert run is not None
    if run.conv != conv:
        _validate(run, conv, parent_turn_id)
    if run.status not in ("done", "failed", "interrupted", "cancelled"):
        run.recover_interrupted()
        store.save(run)
    return _validate(run, conv, parent_turn_id, resumed_by=resumed_by)


def plan_for_resume(plan: Plan) -> tuple[Plan, list[str]]:
    """复制父计划：已完成/已跳过与证据保留，其余步骤重置为 pending 待重试。"""
    cloned = Plan.from_dict(plan.to_dict())
    retry: list[str] = []
    for step in cloned.steps:
        if step.status in KEEP_STEP:
            continue
        if step.error:
            step.evidence.append(FAILED_NOTE + step.error)
        step.status = "pending"
        step.error = ""
        step.started_at = None
        step.finished_at = None
        retry.append(step.id)
    cloned.status = "plan_ready"
    cloned.touch()
    return cloned, retry


def scan_history(conv: str) -> tuple[list[str], list[str]]:
    """只读扫描会话历史：返回 (末尾未闭合调用, 非末尾悬空调用)。"""
    from agent import sessions

    try:
        messages = sessions.load_messages(conv)
    except Exception as exc:  # noqa: BLE001 - 读不到历史就不能安全续跑
        raise ResumeError("读取会话历史失败：" + (str(exc) or type(exc).__name__),
                          code="history_unreadable", status=409) from exc
    open_ids: list[str] = []
    middle: list[str] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        if role == "assistant":
            if open_ids:
                middle.extend(open_ids)
            open_ids = []
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                cid = str(call.get("id") or "")
                if cid:
                    open_ids.append(cid)
        elif role == "tool":
            cid = str(message.get("tool_call_id") or "")
            if cid in open_ids:
                open_ids.remove(cid)
        elif role == "user":
            if open_ids:
                middle.extend(open_ids)
                open_ids = []
    return open_ids, middle


def repair_history(conv: str) -> list[str]:
    """给末尾未闭合的 tool_call 补取消回执；非末尾悬空拒绝续跑。"""
    tail, middle = scan_history(conv)
    if middle:
        raise ResumeError(
            "会话历史存在非末尾的未闭合工具调用，拒绝续跑以免破坏上下文："
            + ", ".join(middle[:5]), code="history_dangling", status=409)
    if not tail:
        return []
    from agent import sessions

    receipts = [{"role": "tool", "tool_call_id": cid, "content": INTERRUPT_NOTE}
                for cid in tail]
    try:
        sessions.append_many(conv, receipts)
    except Exception as exc:  # noqa: BLE001 - 写不进去就不能安全续跑
        raise ResumeError("写入中断回执失败：" + (str(exc) or type(exc).__name__),
                          code="history_write_failed", status=409) from exc
    return tail


def preview(conv: str, parent_turn_id: str, *, store: OrchestrationStore | None = None) -> dict[str, Any]:
    """只读预览：返回剩余/已完成步骤、预览计划与父记录摘要（不写盘）。"""
    raw = _store(store).load(conv, parent_turn_id)
    if raw is None:
        _validate(None, conv, parent_turn_id)
    assert raw is not None
    if raw.conv != conv:
        _validate(raw, conv, parent_turn_id)
    clone = ConversationRun.from_dict(raw.to_dict())
    if clone.status not in ("done", "failed", "interrupted", "cancelled"):
        clone.recover_interrupted()
    _validate(clone, conv, parent_turn_id)
    run = clone
    plan, retry = plan_for_resume(clone.plan) if clone.plan is not None else (None, [])
    if plan is None:
        raise ResumeError("计划缺失", code="not_plan", status=409)
    tail: list[str] = []
    middle: list[str] = []
    try:
        tail, middle = scan_history(conv)
    except ResumeError:
        middle = []
    return {
        "conv": run.conv, "parent_turn_id": run.turn_id, "strategy": run.strategy,
        "plan_id": plan.id, "goal": plan.goal, "revision": plan.revision,
        "replans": plan.replans, "max_replans": plan.max_replans,
        "remaining": retry,
        "completed": [step.id for step in clone.plan.steps if step.status in KEEP_STEP],
        "plan": plan.to_dict(),
        "dangling_calls": tail, "dangling_middle": middle,
        "interrupted_calls": list(clone.interrupted_calls),
        "parent_status": run.status, "parent_termination": str(run.termination or ""),
        "parent_budget": dict(run.budget or {}), "parent_usage": dict(run.usage or {}),
    }


def prompt_for(data: dict[str, Any], lang: str = "zh") -> str:
    """为新回合生成明确指令：只做剩余步骤，不重复已完成步骤。"""
    steps = {str(item.get("id") or ""): item
             for item in (data.get("plan") or {}).get("steps") or [] if isinstance(item, dict)}
    rows = []
    for sid in data.get("remaining") or []:
        entry = steps.get(str(sid)) or {}
        title = str(entry.get("title") or "")
        rows.append(("%s %s" % (sid, title)).strip())
    detail = "；".join(rows) or "（无）"
    if str(lang or "zh").lower().startswith("en"):
        return ("Continue the interrupted plan \"%s\" from its remaining steps only; do not "
                "redo completed steps. Remaining: %s. Record evidence with update_plan as "
                "each step finishes." % (data.get("goal") or "", detail if rows else "(none)"))
    return ("继续上一次中断的计划「%s」，只执行剩余步骤，已完成的步骤不要重复执行。"
            "剩余步骤：%s。每步完成后用 update_plan 记录证据。"
            % (data.get("goal") or "", detail))


def apply(conv: str, parent_turn_id: str, *, store: OrchestrationStore | None = None,
          repair: bool = True) -> dict[str, Any]:
    """显式续跑前落盘：父运行恢复为 interrupted/cancelled，并修复末尾未闭合回执。"""
    st = _store(store)
    run = _prepare_parent(st, conv, parent_turn_id)
    repaired = repair_history(conv) if repair else []
    run.interrupted_calls = sorted(set(run.interrupted_calls)
                                   | set(run.unclosed_calls) | set(repaired))
    st.save(run)
    return {"parent_turn_id": run.turn_id, "repaired_calls": repaired,
            "interrupted_calls": list(run.interrupted_calls), "parent_status": run.status}


def load_plan(store: OrchestrationStore, conv: str, parent_turn_id: str, *,
              child_turn_id: str = "") -> tuple[Plan, dict[str, Any]]:
    """供新回合控制器使用：校验父运行并返回可执行计划与续跑审计信息。"""
    run = _prepare_parent(store, conv, parent_turn_id, resumed_by=child_turn_id)
    plan, retry = plan_for_resume(run.plan) if run.plan is not None else (None, [])
    if plan is None:
        raise ResumeError("计划缺失", code="not_plan", status=409)
    info = {
        "mode": "resume", "parent_turn_id": run.turn_id, "plan_id": plan.id,
        "parent_plan_revision": plan.revision, "remaining": retry,
        "completed": [step.id for step in run.plan.steps if step.status in KEEP_STEP],
        "parent_budget": dict(run.budget or {}), "parent_usage": dict(run.usage or {}),
        "budget_policy": "fresh_turn_budget",
    }
    return plan, info


def mark_resumed(store: OrchestrationStore, conv: str, parent_turn_id: str,
                 child_turn_id: str) -> None:
    """新回合真正开始执行时登记 resumed_by，防止同一父运行被再次重复续跑。"""
    run = store.load(conv, parent_turn_id)
    if run is None:
        raise ResumeError("找不到编排运行记录：" + parent_turn_id, code="not_found", status=404)
    if run.resumed_by and run.resumed_by != child_turn_id:
        raise ResumeError("该运行已续跑过（续跑回合 %s）" % run.resumed_by,
                          code="already_resumed", status=409)
    run.resumed_by = child_turn_id
    run.touch()
    store.save(run)


def abandon(conv: str, parent_turn_id: str, *, store: OrchestrationStore | None = None,
            reason: str = "操作者放弃续跑") -> dict[str, Any]:
    """显式放弃：标记取消且不可续跑；不会调用模型或工具。"""
    st = _store(store)
    run = st.load(conv, parent_turn_id)
    if run is None:
        raise ResumeError("找不到编排运行记录：" + parent_turn_id, code="not_found", status=404)
    if run.conv != conv:
        raise ResumeError("运行记录不属于该会话", code="not_found", status=404)
    if run.resumed_by:
        raise ResumeError("该运行已续跑过（续跑回合 %s）；请放弃最新回合" % run.resumed_by,
                          code="already_resumed", status=409)
    if run.abandoned:
        return {"ok": True, "already": True, "turn_id": run.turn_id, "status": run.status}
    if run.status not in RESUMABLE_RUN:
        raise ResumeError("当前运行状态为 %s，只有已中断或已取消的运行可以放弃" % run.status,
                          code="not_interrupted", status=409)
    run.recover_interrupted()
    run.abandon(reason)
    st.save(run)
    return {"ok": True, "already": False, "turn_id": run.turn_id, "status": run.status,
            "plan_status": run.plan.status if run.plan is not None else "",
            "termination_reason": run.termination_reason}
