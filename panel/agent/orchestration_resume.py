# -*- coding: utf-8 -*-
"""显式中断续跑：只读预览、会话回执修复与安全续跑回合。

安全语义：
- 恢复只把状态标 interrupted/cancelled，**从不自动重放工具或模型调用**；
- 会话历史里末尾未闭合的 tool_call 补一条取消回执；非末尾悬空调用拒绝续跑；
  已完成（有 tool 结果）的调用与未闭合记录冲突时按已完成处理，不补取消回执；
- 续跑由操作者显式发起：计划-执行只重试未完成步骤，主从协作保留已完成 worker
  及其结果、只重跑未完成 worker；重规划上限与已用次数沿用父计划；
- 预算与父运行共享：父已用计数/上限/用量注入新回合账本并在其上继续累加，父已耗尽时
  拒绝续跑；父快照仍写入 resume_info 供审计，父记录本身不改写；
- 每个父运行最多被显式续跑一次（resumed_by），之后从未完成的续跑回合继续；
- 进行中的工具/worker 内部状态不可恢复：只能显式取消并从剩余计划或未完成 worker 继续。
- 续跑/放弃会撤销父回合仍未使用的审批票据，避免过期审批在续跑后生效。
"""
from __future__ import annotations

from typing import Any

from agent import orchestration_budget as budget_mod
from agent.orchestration_state import AgentNode, ConversationRun, Plan
from agent.orchestration_store import OrchestrationStore, approval_states

RESUMABLE_RUN = frozenset({"interrupted", "cancelled"})
KEEP_STEP = frozenset({"done", "skipped"})
KEEP_WORKER = frozenset({"done"})
INTERRUPT_NOTE = (
    "（回合中断：该工具调用未返回结果，已按取消处理；如果它当时正在进行，"
    "其内部状态无法恢复、可能有部分副作用；续跑不会自动重放，请先核验再继续）")
FAILED_NOTE = "上次失败："
CANCEL_RECEIPT_PREFIXES = ("（已取消", "（回合中断")
RECOVERY_BOUNDARY = (
    "只恢复计划步骤/worker 结果与会话文本；不恢复进行中工具或 worker 的内部状态，"
    "已完成的调用不会重放，进行中的调用按取消处理。")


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


def remaining_workers(run: ConversationRun) -> list[str]:
    return [wid for wid, node in run.workers.items() if node.status not in KEEP_WORKER]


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
    if run.status not in RESUMABLE_RUN:
        raise ResumeError("当前运行状态为 %s，只有已中断或已取消的运行可以续跑"
                          % run.status, code="not_interrupted", status=409)
    if run.strategy == "plan_execute":
        if run.plan is None:
            raise ResumeError("只有已生成计划的「计划-执行」运行可以续跑",
                              code="not_plan", status=409)
        if run.plan.status == "cancelled":
            raise ResumeError("计划已取消，不能续跑", code="plan_cancelled", status=409)
        if not remaining_steps(run):
            raise ResumeError("计划没有剩余步骤可续跑", code="nothing_left", status=409)
    elif run.strategy == "manager_worker":
        if not run.workers:
            raise ResumeError("没有可续跑的 worker 记录", code="nothing_left", status=409)
    else:
        raise ResumeError("只有「计划-执行」或「主从协作」的运行可以续跑",
                          code="not_plan", status=409)
    reason = budget_mod.shared_budget(run.budget).get("exhausted")
    if reason:
        raise ResumeError("父运行预算已耗尽（%s），不能续跑；可放弃该运行后重新发起任务"
                          % reason, code="budget_exhausted", status=409)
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
        run.recover_interrupted(ticket_states=approval_states(run))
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


def workers_for_resume(run: ConversationRun) -> tuple[dict[str, AgentNode], list[str]]:
    """复制父 worker 树：已完成 worker 与结果原样保留，其余重置为 queued 待重跑。"""
    cloned: dict[str, AgentNode] = {}
    retry: list[str] = []
    for wid, worker in run.workers.items():
        node = AgentNode.from_dict(worker.to_dict())
        if node.status in KEEP_WORKER:
            cloned[wid] = node
            continue
        retry.append(wid)
        node.status = "queued"
        node.error = ""
        node.started_at = None
        node.finished_at = None
        node.summary = ""
        node.result_ref = ""
        cloned[wid] = node
    return cloned, retry


def _scan_details(conv: str) -> dict[str, Any]:
    """只读扫描会话历史：末尾未闭合调用、非末尾悬空调用、已完成调用与部分文本。"""
    from agent import sessions

    try:
        messages = sessions.load_messages(conv)
    except Exception as exc:  # noqa: BLE001 - 读不到历史就不能安全续跑
        raise ResumeError("读取会话历史失败：" + (str(exc) or type(exc).__name__),
                          code="history_unreadable", status=409) from exc
    open_ids: list[str] = []
    middle: list[str] = []
    completed: list[str] = []
    partials: list[dict[str, Any]] = []
    for index, message in enumerate(messages or []):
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
            content = str(message.get("content") or "")
            if message.get("interrupted") and content.strip():
                partials.append({"index": index, "chars": len(content),
                                 "preview": content[:120]})
        elif role == "tool":
            cid = str(message.get("tool_call_id") or "")
            if cid in open_ids:
                open_ids.remove(cid)
                content = str(message.get("content") or "")
                if not content.startswith(CANCEL_RECEIPT_PREFIXES):
                    completed.append(cid)
        elif role == "user":
            if open_ids:
                middle.extend(open_ids)
                open_ids = []
    return {"tail": open_ids, "middle": middle,
            "completed": sorted(set(completed)), "partials": partials}


def scan_history(conv: str) -> tuple[list[str], list[str]]:
    """只读扫描会话历史：返回 (末尾未闭合调用, 非末尾悬空调用)。"""
    details = _scan_details(conv)
    return list(details["tail"]), list(details["middle"])


def repair_history(conv: str) -> list[str]:
    """给末尾未闭合的 tool_call 补取消回执；非末尾悬空拒绝续跑。"""
    details = _scan_details(conv)
    tail = list(details["tail"])
    middle = list(details["middle"])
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


def _invalidate_parent_tickets(run: ConversationRun, reason: str) -> None:
    """撤销父回合未使用的审批票据；失败不阻断续跑（票据本身仍会过期）。"""
    try:
        from core import approval

        tickets = [str(item.get("ticket") or "") for item in run.approvals
                   if isinstance(item, dict) and item.get("ticket")]
        approval.invalidate_turn(run.conv, run.turn_id, tickets=tickets, reason=reason)
    except Exception:  # noqa: BLE001 - 票据撤销失败不能回滚已保存的运行状态
        pass


def _cancel_pending_approvals(run: ConversationRun) -> bool:
    """父运行进入续跑：仍未决定的审批记为取消（票据本身由 _invalidate 撤销）。"""
    changed = False
    for item in run.approvals:
        if item.get("decision") == "pending":
            item["decision"] = "cancelled"
            changed = True
    if changed:
        run.touch()
    return changed


def preview(conv: str, parent_turn_id: str, *, store: OrchestrationStore | None = None) -> dict[str, Any]:
    """只读预览：返回剩余/已完成步骤或 worker、预览计划与父记录摘要（不写盘）。"""
    raw = _store(store).load(conv, parent_turn_id)
    if raw is None:
        _validate(None, conv, parent_turn_id)
    assert raw is not None
    if raw.conv != conv:
        _validate(raw, conv, parent_turn_id)
    clone = ConversationRun.from_dict(raw.to_dict())
    if clone.status not in ("done", "failed", "interrupted", "cancelled"):
        clone.recover_interrupted(ticket_states=approval_states(clone))
    _validate(clone, conv, parent_turn_id)
    run = clone
    try:
        details = _scan_details(conv)
    except ResumeError:
        details = {"tail": [], "middle": [], "completed": [], "partials": []}
    shared = budget_mod.shared_budget(run.budget)
    base = {
        "conv": run.conv, "parent_turn_id": run.turn_id, "strategy": run.strategy,
        "dangling_calls": list(details["tail"]),
        "dangling_middle": list(details["middle"]),
        "interrupted_calls": list(run.interrupted_calls),
        "completed_tool_calls": sorted(
            set(run.completed_calls)
            | (set(run.unclosed_calls) & set(details.get("completed") or []))),
        "partial_stream": list(details.get("partials") or []),
        "recoverable_boundary": RECOVERY_BOUNDARY,
        "parent_status": run.status, "parent_termination": str(run.termination or ""),
        "parent_budget": dict(run.budget or {}), "parent_usage": dict(run.usage or {}),
        "budget_policy": budget_mod.BUDGET_POLICY,
        "budget_shared": bool(shared["shared"]),
        "shared_budget": shared, "budget_remaining": dict(shared["remaining"]),
    }
    if run.strategy == "plan_execute":
        if run.plan is None:
            raise ResumeError("计划缺失", code="not_plan", status=409)
        plan, retry = plan_for_resume(run.plan)
        base.update({
            "plan_id": plan.id, "goal": plan.goal, "revision": plan.revision,
            "replans": plan.replans, "max_replans": plan.max_replans,
            "remaining": retry,
            "completed": [step.id for step in run.plan.steps if step.status in KEEP_STEP],
            "remaining_kind": "plan_steps", "plan": plan.to_dict(),
        })
        return base
    workers, retry = workers_for_resume(run)
    completed = [wid for wid, node in run.workers.items() if node.status in KEEP_WORKER]
    base.update({
        "plan_id": "", "goal": "", "revision": 0, "replans": 0, "max_replans": 0,
        "remaining": retry, "completed": completed, "plan": None,
        "remaining_kind": "workers",
        "remaining_workers": retry, "completed_workers": completed,
        "workers": [node.to_dict() for node in workers.values()],
    })
    return base


def prompt_for(data: dict[str, Any], lang: str = "zh") -> str:
    """为新回合生成明确指令：只做剩余步骤/worker，不重复已完成工作。"""
    en = str(lang or "zh").lower().startswith("en")
    if str(data.get("strategy") or "") == "manager_worker":
        nodes = {str(node.get("id") or ""): node
                 for node in data.get("workers") or [] if isinstance(node, dict)}
        rows = []
        for wid in data.get("remaining") or []:
            entry = nodes.get(str(wid)) or {}
            rows.append(("%s %s" % (wid, str(entry.get("task") or "")[:200])).strip())
        detail = "；".join(rows) or ("(none)" if en else "（无）")
        if en:
            return ("Continue the interrupted manager/worker run. Completed workers are "
                    "preserved with their results; do not dispatch them again. Retry only "
                    "these unfinished workers: %s. After they finish, summarize the "
                    "verifiable result for the parent task." % detail)
        return ("继续上一次中断的主从协作运行；已完成的 worker 及其结果原样保留，"
                "不要再次派发。只重试这些未完成的 worker：%s。全部完成后汇总可核验的结果。"
                % detail)
    steps = {str(item.get("id") or ""): item
             for item in (data.get("plan") or {}).get("steps") or [] if isinstance(item, dict)}
    rows = []
    for sid in data.get("remaining") or []:
        entry = steps.get(str(sid)) or {}
        title = str(entry.get("title") or "")
        rows.append(("%s %s" % (sid, title)).strip())
    detail = "；".join(rows) or ("（无）")
    if en:
        return ("Continue the interrupted plan \"%s\" from its remaining steps only; do not "
                "redo completed steps. Remaining: %s. Record evidence with update_plan as "
                "each step finishes." % (data.get("goal") or "", detail if rows else "(none)"))
    return ("继续上一次中断的计划「%s」，只执行剩余步骤，已完成的步骤不要重复执行。"
            "剩余步骤：%s。每步完成后用 update_plan 记录证据。"
            % (data.get("goal") or "", detail))


def apply(conv: str, parent_turn_id: str, *, store: OrchestrationStore | None = None,
          repair: bool = True) -> dict[str, Any]:
    """显式续跑前落盘：恢复父状态、修复末尾回执并核对已完成调用。"""
    st = _store(store)
    run = _prepare_parent(st, conv, parent_turn_id)
    details = _scan_details(conv)
    if details["middle"]:
        raise ResumeError(
            "会话历史存在非末尾的未闭合工具调用，拒绝续跑以免破坏上下文："
            + ", ".join(details["middle"][:5]), code="history_dangling", status=409)
    repaired = repair_history(conv) if repair else []
    completed = set(details.get("completed") or [])
    resolved_completed = sorted(cid for cid in run.unclosed_calls if cid in completed)
    if resolved_completed:
        run.completed_calls = sorted(set(run.completed_calls) | set(resolved_completed))
    pending_unclosed = [cid for cid in run.unclosed_calls if cid not in completed]
    run.unclosed_calls = pending_unclosed
    run.interrupted_calls = sorted(
        (set(run.interrupted_calls) | set(pending_unclosed) | set(repaired)) - completed)
    _cancel_pending_approvals(run)
    run.touch()
    st.save(run)
    _invalidate_parent_tickets(run, "父运行进入显式续跑，未使用票据作废")
    return {"parent_turn_id": run.turn_id, "repaired_calls": repaired,
            "interrupted_calls": list(run.interrupted_calls), "parent_status": run.status,
            "completed_calls": resolved_completed,
            "partial_stream": list(details.get("partials") or [])}


def load_plan(store: OrchestrationStore, conv: str, parent_turn_id: str, *,
              child_turn_id: str = "") -> tuple[Plan, dict[str, Any]]:
    """供新回合控制器使用：校验父运行并返回可执行计划与续跑审计信息。"""
    run = _prepare_parent(store, conv, parent_turn_id, resumed_by=child_turn_id)
    if _cancel_pending_approvals(run):
        store.save(run)
    _invalidate_parent_tickets(run, "父运行进入显式续跑，未使用票据作废")
    if run.strategy != "plan_execute" or run.plan is None:
        raise ResumeError("只有「计划-执行」运行可以按计划续跑",
                          code="not_plan", status=409)
    plan, retry = plan_for_resume(run.plan)
    shared = budget_mod.shared_budget(run.budget)
    info = {
        "mode": "resume", "strategy": "plan_execute", "parent_turn_id": run.turn_id,
        "plan_id": plan.id, "parent_plan_revision": plan.revision, "remaining": retry,
        "completed": [step.id for step in run.plan.steps if step.status in KEEP_STEP],
        "parent_budget": dict(run.budget or {}), "parent_usage": dict(run.usage or {}),
        "budget_policy": budget_mod.BUDGET_POLICY,
        "budget_shared": bool(shared["shared"]),
        "shared_budget": shared, "budget_remaining": dict(shared["remaining"]),
        "recoverable_boundary": RECOVERY_BOUNDARY,
    }
    return plan, info


def load_workers(store: OrchestrationStore, conv: str, parent_turn_id: str, *,
                 child_turn_id: str = "") -> tuple[dict[str, AgentNode], dict[str, Any]]:
    """供主从协作续跑使用：保留已完成 worker/结果，只把未完成 worker 重新排队。"""
    run = _prepare_parent(store, conv, parent_turn_id, resumed_by=child_turn_id)
    if _cancel_pending_approvals(run):
        store.save(run)
    _invalidate_parent_tickets(run, "父运行进入显式续跑，未使用票据作废")
    if run.strategy != "manager_worker":
        raise ResumeError("只有「主从协作」运行可以按 worker 续跑",
                          code="not_worker", status=409)
    workers, retry = workers_for_resume(run)
    completed = [wid for wid, node in run.workers.items() if node.status in KEEP_WORKER]
    previous = {wid: {"status": run.workers[wid].status, "error": run.workers[wid].error,
                      "summary": run.workers[wid].summary[:500]} for wid in retry}
    shared = budget_mod.shared_budget(run.budget)
    info = {
        "mode": "resume", "strategy": "manager_worker", "parent_turn_id": run.turn_id,
        "plan_id": "", "remaining": retry, "remaining_workers": retry,
        "completed": completed, "completed_workers": completed,
        "previous_workers": previous, "worker_outputs": {},
        "parent_budget": dict(run.budget or {}), "parent_usage": dict(run.usage or {}),
        "budget_policy": budget_mod.BUDGET_POLICY,
        "budget_shared": bool(shared["shared"]),
        "shared_budget": shared, "budget_remaining": dict(shared["remaining"]),
        "recoverable_boundary": RECOVERY_BOUNDARY,
    }
    return workers, info


def apply_budget(t: Any, info: dict[str, Any]) -> dict[str, Any]:
    """新的续跑回合控制器入口：把父预算/用量注入回合账本（不写父记录）。"""
    return budget_mod.apply_to_turn(t, info.get("parent_budget"), info.get("parent_usage"))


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
    _invalidate_parent_tickets(run, "父运行已放弃，未使用票据作废")
    return {"ok": True, "already": False, "turn_id": run.turn_id, "status": run.status,
            "plan_status": run.plan.status if run.plan is not None else "",
            "termination_reason": run.termination_reason}
