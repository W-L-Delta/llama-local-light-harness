# -*- coding: utf-8 -*-
"""loop 与计划-执行 / 主从协作的接线控制器。

- 只在回合开始前根据 SessionView.orchestration 分派；linear 不创建状态、不写盘。
- 计划与 worker 共用父回合 TurnBudget / UsageLedger / ContextLedger。
- worker 严格串行、只读、最多一层；父工具面必须至少删去一项才允许派发。
"""
from __future__ import annotations

import time
import uuid
from types import SimpleNamespace
from typing import Any, Iterable, Mapping, Sequence

from agent import orchestration_plan as plan_mod
from agent import orchestration_tools as tools_mod
from agent.events import ROOT_AGENT
from agent.events_v2 import PlanCreated, PlanStepUpdated, PlanUpdated, ResourceGranted
from agent.orchestration_model import call_model, note_budget
from agent.orchestration_state import ConversationRun, Plan, PlanStep, normalize_strategy
from agent.orchestration_store import OrchestrationStore, from_limits
from agent.prompt import is_en_lang

TERMINAL_RUN = frozenset({"done", "failed", "cancelled", "interrupted"})


def _outcome(ok: bool, output: str, events: Sequence[Any] = ()) -> Any:
    return SimpleNamespace(ok=bool(ok), output=str(output or ""), truncated=False,
                           pending=None, images=(), archive_ref="",
                           events=list(events))


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _evidence(value: Any, fallback: str) -> list[str]:
    if isinstance(value, (list, tuple)):
        items = [str(x).strip() for x in value if str(x).strip()]
    else:
        text = str(value or "").strip()
        items = [text] if text else []
    return items or [fallback]


class OrchestrationExecutor:
    """叠加在真实 executor 上的内部工具入口；能力工具原样委派。"""

    def __init__(self, controller: "Controller", base: Any) -> None:
        self._controller = controller
        self._base = base

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)

    def run(self, name: str, arguments: Mapping[str, Any] | None = None, *,
            signal: Any = None, force_confirm: str = "") -> Any:
        args = dict(arguments or {})
        if name == tools_mod.UPDATE_PLAN and self._controller.strategy == "plan_execute":
            return self._controller.update_plan(args)
        if name == tools_mod.SPAWN_AGENT and self._controller.strategy == "manager_worker":
            return self._controller.spawn_agent(args)
        return self._base.run(name, args, signal=signal, force_confirm=force_confirm)


class Controller:
    """一个非线性的编排回合；所有方法都不让编排故障打断线性主循环。"""

    def __init__(self, t: Any, strategy: str) -> None:
        self.t = t
        self.strategy = normalize_strategy(strategy)
        self.limits = dict(getattr(t, "limits", None) or {})
        self.store: OrchestrationStore = from_limits(self.limits)
        self.run = ConversationRun.new(t.turn, t.view.conv, strategy=self.strategy)
        self.run.status = "planning" if self.strategy == "plan_execute" else "running"
        self.open_calls: set[str] = set()
        self.governor = self.limits.get("resource_governor")
        self.parent_lease: Any = None
        self.finished = False
        self.store_error = ""
        self.resource_error = ""
        self.worker_count = 0
        self.max_workers = _as_int(self.limits.get("max_workers"), 4, 1, 8)
        self.worker_timeout = float(self.limits.get("worker_timeout_s", 60.0) or 0.0)
        self.resource_timeout_ms = _as_int(
            self.limits.get("resource_timeout_ms"), 2000, 1, 600000)
        self.model_key = str(getattr(t.view, "role", "") or "default")
        self._resume_plan: Plan | None = None
        self.resume_mode = False
        try:
            self.store.recover_previous(t.view.conv, t.turn)
        except Exception as exc:  # noqa: BLE001 - 恢复失败不能阻断新回合
            self.store_error = str(exc)
        resume = self.limits.get("resume")
        if isinstance(resume, Mapping):
            self._load_resume(resume)

    def _load_resume(self, spec: Mapping[str, Any]) -> None:
        """显式续跑：载入父计划并只准备剩余步骤；校验失败交给 run_turn 异常收尾。"""
        parent = str(spec.get("parent_turn_id") or "").strip()
        if not parent:
            raise ValueError("续跑缺少 parent_turn_id")
        if self.strategy != "plan_execute":
            raise ValueError("续跑需要计划-执行策略")
        from agent import orchestration_resume as resume_mod

        plan, info = resume_mod.load_plan(self.store, self.t.view.conv, parent,
                                          child_turn_id=self.run.turn_id)
        info["repaired_calls"] = [str(x) for x in spec.get("repaired_calls") or []]
        self.run.parent_turn_id = parent
        self.run.resume_info = dict(info)
        self.run.attach_plan(plan)
        self.run.status = "plan_ready"
        self._resume_plan = plan
        self.resume_mode = True
    # ------------------------------------------------------------ 状态 / 资源

    def _save(self) -> None:
        try:
            self.run.unclosed_calls = sorted(self.open_calls)
            self.run.usage = self.t.usage_ledger.snapshot()
            budget = getattr(self.t, "budget", None)
            if budget is not None:
                self.run.budget = {
                    "used": budget.snapshot(),
                    "limits": {"max_rounds": int(getattr(budget, "max_rounds", 0) or 0),
                               "max_active_ms": int(getattr(budget, "max_active_ms", 0) or 0),
                               "max_total_tokens": int(
                                   getattr(budget, "max_total_tokens", 0) or 0)},
                }
            self.store.save(self.run)
        except Exception as exc:  # noqa: BLE001 - 状态落盘失败不影响本回合继续
            self.store_error = str(exc)

    def call_started(self, _t: Any, call_id: str) -> None:
        self.open_calls.add(str(call_id))
        self._save()

    def call_finished(self, _t: Any, call_id: str) -> None:
        self.open_calls.discard(str(call_id))
        self._save()
    def _acquire(self, agent_id: str, priority: str,
                 events: list[Any] | None = None) -> Any:
        if self.governor is None:
            return None
        request_id = "orch-" + uuid.uuid4().hex[:12]
        try:
            lease = self.governor.acquire(
                pool="model", key=self.model_key, units=1, priority=priority,
                turn_id=self.t.turn, agent_id=agent_id, request_id=request_id,
                timeout_ms=self.resource_timeout_ms)
        except Exception as exc:  # noqa: BLE001 - 准入失败由上层降级/标记失败
            self.resource_error = str(exc)
            return None
        if events is not None:
            events.append(self.t.builder.emit(
                ResourceGranted, agent_id=agent_id or ROOT_AGENT,
                request_id=request_id, resource="model", key=self.model_key,
                wait_ms=max(0, int(getattr(lease, "waited_ms", 0) or 0)),
                lease=str(getattr(lease, "lease_id", "") or "")))
        return lease

    def _release(self, lease: Any) -> None:
        if lease is None or self.governor is None:
            return
        try:
            self.governor.release(lease)
        except Exception as exc:  # noqa: BLE001
            self.resource_error = str(exc)

    def _release_parent(self) -> None:
        if self.parent_lease is not None:
            self._release(self.parent_lease)
            self.parent_lease = None

    # ------------------------------------------------------------ 回合入口

    def begin(self):  # noqa: ANN201 - 生成器
        self._save()
        lease_events: list[Any] = []
        self.parent_lease = self._acquire(ROOT_AGENT, "continuation", lease_events)
        for event in lease_events:
            yield event
        if self._resume_plan is not None:
            yield from self._resume_phase()
        elif self.strategy == "plan_execute":
            yield from self._plan_phase()
        else:
            self.run.status = "running"
            self._save()

    def _resume_phase(self):  # noqa: ANN201
        """续跑回合入口：不调用规划模型，只恢复父计划并启动第一个剩余步骤。"""
        from agent import orchestration_resume as resume_mod

        plan = self._resume_plan
        if plan is None:
            return
        resume_mod.mark_resumed(self.store, self.t.view.conv,
                                self.run.parent_turn_id, self.run.turn_id)
        yield self.t.builder.emit(
            PlanCreated, plan_id=plan.id, revision=plan.revision, goal=plan.goal,
            status=plan.status, steps=plan_mod.event_steps(plan))
        plan.start()
        step = plan.next_step()
        if step is not None:
            step.start()
        self.run.status = "executing"
        self.run.touch()
        if step is not None:
            yield self.t.builder.emit(
                PlanStepUpdated, plan_id=plan.id, step_id=step.id, status=step.status,
                revision=plan.revision, note="续跑：从剩余步骤开始")
        self._save()

    def _plan_phase(self):  # noqa: ANN201
        names = [str(((item.get("function") or {}).get("name") or ""))
                 for item in (getattr(self.t, "tools", None) or ())
                 if isinstance(item, Mapping)]
        allowed = [name for name in names
                   if name and name not in tools_mod.INTERNAL_TOOL_NAMES]
        max_replans = _as_int(self.limits.get("max_replans"), 2, 0, 6)
        messages = plan_mod.planning_messages(
            self.t, tool_names=allowed, max_replans=max_replans)
        self.t.model_round = int(getattr(self.t, "model_round", 0) or 0) + 1
        call = call_model(self.t, messages, tools=None,
                          round_no=self.t.model_round)
        for event in call.events:
            yield event
        exhausted = note_budget(getattr(self.t, "budget", None), call.timing, call.usage,
                                resource_wait_ms=getattr(call, "resource_wait_ms", 0))
        if exhausted and not getattr(self.t, "budget_reason", ""):
            self.t.budget_reason = exhausted
        if call.error:
            self._fallback("计划模型调用失败：" + call.error)
            return
        try:
            plan = plan_mod.parse_plan(call.answer, allowed_tools=allowed,
                                       max_replans=max_replans)
        except ValueError as exc:
            self._fallback("计划解析失败：" + str(exc))
            return
        plan.set_ready()
        self.run.attach_plan(plan)
        yield self.t.builder.emit(
            PlanCreated, plan_id=plan.id, revision=plan.revision, goal=plan.goal,
            status=plan.status, steps=plan_mod.event_steps(plan))
        plan.start()
        step = plan.next_step()
        if step is not None:
            step.start()
        self.run.status = "executing"
        self.run.touch()
        if step is not None:
            yield self.t.builder.emit(
                PlanStepUpdated, plan_id=plan.id, step_id=step.id, status=step.status,
                revision=plan.revision, note="计划已就绪，开始执行")
        self._save()

    def _fallback(self, reason: str) -> None:
        self.run.plan = None
        self.run.fallback_reason = (str(reason or "计划阶段不可用")[:800])
        self.run.status = "executing"
        self.run.touch()
        self._save()

    # ------------------------------------------------------------ 计划更新

    def _allowed_tools(self) -> set[str]:
        names = set()
        for item in getattr(self.t, "tools", None) or ():
            if not isinstance(item, Mapping):
                continue
            name = str(((item.get("function") or {}).get("name") or ""))
            if name and name not in tools_mod.INTERNAL_TOOL_NAMES:
                names.add(name)
        if not names:
            names = {str(x) for x in (getattr(self.t.view, "tool_names", ()) or ())}
        return names

    def _find_step(self, plan: Plan, step_id: str = "") -> PlanStep | None:
        want = str(step_id or "").strip()
        if want:
            return next((step for step in plan.steps if step.id == want), None)
        return next((step for step in plan.steps if step.status == "running"), None) \
            or plan.next_step()

    def _plan_output(self, plan: Plan) -> str:
        step = plan.next_step()
        if step is None:
            step = next((item for item in plan.steps if item.status == "running"), None)
        tail = ("当前步骤 %s：%s" % (step.id, step.title)) if step is not None else "无待执行步骤"
        return "计划 %s 已更新（revision %d，重规划 %d/%d）；%s" % (
            plan.id, plan.revision, plan.replans, plan.max_replans, tail)

    def update_plan(self, args: Mapping[str, Any]) -> Any:
        plan = self.run.plan
        if plan is None:
            return _outcome(False, "当前回合没有计划，无法更新")
        action = str(args.get("action") or "").strip().lower()
        events: list[Any] = []
        try:
            if action == "replan":
                if plan.replans >= plan.max_replans:
                    raise ValueError("重规划次数已达上限")
                steps = plan_mod.normalize_steps(
                    args.get("steps"), allowed_tools=self._allowed_tools())
                plan.replan(goal=str(args.get("goal") or "") or None, steps=steps)
                budget = getattr(self.t, "budget", None)
                if budget is not None:
                    budget.note_round(active_ms=0, tokens=0)
                    reason = budget.exhausted()
                    if reason and not getattr(self.t, "budget_reason", ""):
                        self.t.budget_reason = reason
                events.append(self.t.builder.emit(
                    PlanUpdated, plan_id=plan.id, revision=plan.revision,
                    goal=plan.goal, status=plan.status,
                    steps=plan_mod.event_steps(plan),
                    reason=str(args.get("reason") or "replan")))
                plan.start()
                step = plan.next_step()
                if step is not None:
                    step.start()
                self.run.status = "executing"
                if step is not None:
                    events.append(self.t.builder.emit(
                        PlanStepUpdated, plan_id=plan.id, step_id=step.id,
                        status=step.status, revision=plan.revision,
                        note="重规划后开始执行"))
                self._save()
                return _outcome(True, self._plan_output(plan), events)
            if action not in ("complete", "fail"):
                raise ValueError("action 只能是 complete / fail / replan")
            step = self._find_step(plan, str(args.get("step_id") or ""))
            if step is None:
                raise ValueError("找不到指定步骤")
            if step.status not in ("pending", "running"):
                raise ValueError("步骤 %s 已结束" % step.id)
            if action == "complete":
                if step.status == "pending":
                    step.start()
                evidence = _evidence(args.get("evidence"), "update_plan: complete")
                step.finish(evidence=evidence)
                events.append(self.t.builder.emit(
                    PlanStepUpdated, plan_id=plan.id, step_id=step.id, status="done",
                    revision=plan.revision, note="；".join(evidence)))
                nxt = plan.next_step()
                if nxt is not None:
                    nxt.start()
                    self.run.status = "executing"
                    events.append(self.t.builder.emit(
                        PlanStepUpdated, plan_id=plan.id, step_id=nxt.id,
                        status="running", revision=plan.revision,
                        note="上一步已完成"))
                else:
                    plan.status = "verifying"
                    plan.touch()
                    self.run.status = "verifying"
            else:
                evidence = _evidence(args.get("evidence"), "update_plan: fail")
                step.fail(str(args.get("error") or "步骤执行失败"), evidence=evidence)
                events.append(self.t.builder.emit(
                    PlanStepUpdated, plan_id=plan.id, step_id=step.id, status="failed",
                    revision=plan.revision,
                    note=str(args.get("error") or "；".join(evidence))))
                nxt = plan.next_step()
                if nxt is not None:
                    nxt.start()
                    events.append(self.t.builder.emit(
                        PlanStepUpdated, plan_id=plan.id, step_id=nxt.id,
                        status="running", revision=plan.revision,
                        note="前一步失败，继续后续步骤"))
                else:
                    plan.status = "failed"
                    plan.touch()
            self.run.touch()
            self._save()
            return _outcome(True, self._plan_output(plan), events)
        except ValueError as exc:
            return _outcome(False, "计划更新失败：" + str(exc))

    # ------------------------------------------------------------ worker

    def _spawn_error(self, message: str) -> Any:
        return _outcome(False, "派发 worker 失败：" + message)

    def _worker_max_rounds(self, args: Mapping[str, Any]) -> int:
        default = _as_int(self.limits.get("worker_max_rounds"), 3, 1, 6)
        return _as_int(args.get("max_rounds"), default, 1, 6)

    def spawn_events(self, args: Mapping[str, Any]):
        """生成器：实时产出 worker 事件；loop 的 execute_tool 钩子直接转发到根流。"""
        from agent import orchestration_spawn
        return orchestration_spawn.spawn_events(self, args)

    def spawn_agent(self, args: Mapping[str, Any]) -> Any:
        """同步直调兼容：消费同一个生成器并把事件附在 outcome.events 上。"""
        events: list[Any] = []
        gen = self.spawn_events(args)
        try:
            while True:
                events.append(next(gen))
        except StopIteration as stop:
            outcome = stop.value
        outcome.events = events + list(getattr(outcome, "events", ()) or ())
        return outcome
    def approval_pending(self, call_id: str, agent: str, name: str, reason: str = "") -> None:
        try:
            self.run.note_approval(call_id, agent, name, reason)
            self._save()
        except Exception:  # noqa: BLE001 - 审批归属记账失败不能阻断审批本身
            pass

    def approval_resolved(self, call_id: str, decision: str) -> None:
        try:
            if self.run.resolve_approval(call_id, decision):
                self._save()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ 提醒 / 收尾

    def note(self) -> str:
        plan = self.run.plan
        if plan is None:
            return ""
        en = is_en_lang(getattr(self.t, "lang", "zh"))
        current = next((step for step in plan.steps if step.status == "running"), None) \
            or plan.next_step()
        lines = []
        if en:
            lines.append("[Plan] goal: %s (revision %d, status %s)" % (
                plan.goal, plan.revision, plan.status))
            lines.append("Steps:")
            for step in plan.steps:
                lines.append("- [%s] %s: %s" % (step.id, step.status, step.title))
            if current is not None:
                lines.append("Current step: %s. Acceptance: %s" % (
                    current.title, current.acceptance or "(none)"))
            lines.append("Call update_plan with action=complete/fail and evidence, or "
                         "action=replan; replans used %d/%d." % (
                             plan.replans, plan.max_replans))
        else:
            lines.append("【计划】目标：%s（revision %d，状态 %s）" % (
                plan.goal, plan.revision, plan.status))
            lines.append("步骤：")
            for step in plan.steps:
                lines.append("- [%s] %s：%s" % (step.id, step.status, step.title))
            if current is not None:
                lines.append("当前步骤：%s；验收条件：%s" % (
                    current.title, current.acceptance or "（未填写）"))
            lines.append("需要时调用 update_plan：action=complete/fail 并附 evidence，"
                         "或 action=replan；重规划已用 %d/%d。" % (
                             plan.replans, plan.max_replans))
        return "\n".join(lines)

    def finish(self, state: str = "done"):  # noqa: ANN201
        if self.finished:
            return
        events: list[Any] = []
        plan = self.run.plan
        if plan is not None:
            for step in plan.steps:
                if step.status == "running":
                    step.finish(evidence=["回合最终答复"])
                    events.append(self.t.builder.emit(
                        PlanStepUpdated, plan_id=plan.id, step_id=step.id,
                        status="done", revision=plan.revision, note="回合最终答复"))
                elif step.status == "pending":
                    step.status = "skipped"
                    step.finished_at = time.time()
                    events.append(self.t.builder.emit(
                        PlanStepUpdated, plan_id=plan.id, step_id=step.id,
                        status="skipped", revision=plan.revision, note="回合结束未执行"))
            if all(step.status in ("done", "skipped") for step in plan.steps):
                plan.status = "done"
            else:
                plan.status = "failed"
            plan.touch()
        for worker in self.run.workers.values():
            if worker.status in ("queued", "running"):
                worker.cancel()
        ok = state == "done" and (plan is None or plan.status == "done")
        self.run.status = "done" if ok else "failed"
        self.run.termination = "completed" if ok else "failed"
        self.run.termination_reason = (
            "" if ok else "计划存在未完成/失败步骤")
        self.run.touch()
        self._save()
        self._release_parent()
        self.finished = True
        for event in events:
            yield event

    def close(self) -> None:
        if not self.finished:
            try:
                if self.run.status not in TERMINAL_RUN:
                    self.run.recover_interrupted()
                    self.run.termination = "interrupted"
                    self.run.termination_reason = "回合未正常收尾，已标记中断"
                    self._save()
            except Exception:  # noqa: BLE001 - 收尾不能反向抛错
                pass
            self.finished = True
        self._release_parent()

def begin(t: Any):  # noqa: ANN201 - 生成器
    """在 turn.started 之后接入策略；linear 或初始化失败时保持原线性路径。"""
    t.orchestration = None
    strategy = normalize_strategy(getattr(t.view, "orchestration", "linear"))
    limits = getattr(t, "limits", None)
    resume = limits.get("resume") if isinstance(limits, Mapping) else None
    if strategy == "linear" and not isinstance(resume, Mapping):
        return
    controller = None
    try:
        controller = Controller(t, strategy)
        t.orchestration = controller
        t.executor = OrchestrationExecutor(controller, t.executor)
    except Exception:  # noqa: BLE001 - 编排装配失败安全降级线性
        t.orchestration = None
        if isinstance(resume, Mapping):
            raise
        return
    try:
        yield from controller.begin()
    except Exception as exc:  # noqa: BLE001
        if controller.resume_mode:
            raise
        controller._fallback("编排启动失败，降级线性：" + str(exc))

def finish(t: Any, state: str = "done"):  # noqa: ANN201
    controller = getattr(t, "orchestration", None)
    if controller is None:
        return
    try:
        yield from controller.finish(state)
    except Exception:  # noqa: BLE001 - 状态收尾故障不能阻断最终回答
        pass


def note(t: Any) -> str:
    controller = getattr(t, "orchestration", None)
    if controller is None:
        return ""
    try:
        return controller.note()
    except Exception:  # noqa: BLE001
        return ""


def call_started(t: Any, call_id: str) -> None:
    controller = getattr(t, "orchestration", None)
    if controller is not None:
        controller.call_started(t, call_id)


def call_finished(t: Any, call_id: str) -> None:
    controller = getattr(t, "orchestration", None)
    if controller is not None:
        controller.call_finished(t, call_id)


def approval_pending(t: Any, call_id: str, name: str, pending: Any) -> None:
    controller = getattr(t, "orchestration", None)
    if controller is None:
        return
    data = pending if isinstance(pending, Mapping) else {}
    controller.approval_pending(call_id, ROOT_AGENT, name, str(data.get("reason") or ""))


def approval_resolved(t: Any, call_id: str, outcome: Any) -> None:
    controller = getattr(t, "orchestration", None)
    if controller is None:
        return
    from agent.orchestration_worker import approval_decision

    controller.approval_resolved(call_id, approval_decision(outcome))


def execute_tool(t: Any, name: str, args: Any, *, force: str = ""):
    """loop 钩子（生成器）：spawn_agent 实时转发 worker 事件，其余工具原样委派。"""
    controller = getattr(t, "orchestration", None)
    if (controller is not None and controller.strategy == "manager_worker"
            and name == tools_mod.SPAWN_AGENT):
        return (yield from controller.spawn_events(args))
    from agent import loop_retry

    return loop_retry.execute_tool(t, name, args, force=force)


def close(t: Any) -> None:
    controller = getattr(t, "orchestration", None)
    if controller is not None:
        controller.close()
