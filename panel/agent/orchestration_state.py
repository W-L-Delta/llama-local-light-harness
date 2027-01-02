# -*- coding: utf-8 -*-
"""编排状态机纯内核：线性 / 计划-执行 / 主从协作（设计 §15.3）。

这里只保存可序列化状态、执行状态转换与恢复规则，不调用模型/工具。
上层 loop 在计划创建、步骤结束、worker 完成等边界调用 save()。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
STRATEGIES = ("linear", "plan_execute", "manager_worker")
PLAN_STATUSES = ("planning", "plan_ready", "executing", "verifying", "replanning",
                 "done", "failed", "cancelled", "interrupted")
STEP_STATUSES = ("pending", "running", "done", "failed", "skipped", "interrupted")
AGENT_STATUSES = ("queued", "running", "done", "failed", "cancelled", "interrupted")
RUN_STATUSES = ("idle", "running", "model_round", "tool_batch", "planning", "plan_ready",
                "executing", "verifying", "dispatching", "workers_running",
                "collecting", "reviewing", "replanning", "finalizing", "done",
                "failed", "cancelled", "interrupted")


def _now() -> float:
    return time.time()


def _check(value: str, allowed: tuple[str, ...], label: str) -> str:
    if value not in allowed:
        raise ValueError(f"{label} 非法：{value!r}")
    return value


def normalize_strategy(value: Any, default: str = "linear") -> str:
    """配置/会话里的策略名归一化；未知值安全回落默认策略。"""
    text = str(value or "").strip().lower()
    return text if text in STRATEGIES else default


@dataclass
class PlanStep:
    id: str
    title: str
    acceptance: str = ""
    tools: list[str] = field(default_factory=list)
    status: str = "pending"
    evidence: list[str] = field(default_factory=list)
    error: str = ""
    started_at: float | None = None
    finished_at: float | None = None

    def start(self) -> None:
        if self.status != "pending":
            raise ValueError(f"步骤 {self.id} 不是 pending，不能开始")
        self.status = "running"
        self.started_at = _now()

    def finish(self, *, evidence: list[str] | None = None) -> None:
        if self.status != "running":
            raise ValueError(f"步骤 {self.id} 不是 running，不能完成")
        self.status = "done"
        self.finished_at = _now()
        if evidence:
            self.evidence.extend(str(x) for x in evidence)

    def fail(self, error: str, *, evidence: list[str] | None = None) -> None:
        if self.status not in ("pending", "running"):
            raise ValueError(f"步骤 {self.id} 已终结，不能再失败")
        self.status = "failed"
        self.error = str(error or "未知错误")
        self.finished_at = _now()
        if evidence:
            self.evidence.extend(str(x) for x in evidence)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "acceptance": self.acceptance,
                "tools": list(self.tools), "status": self.status,
                "evidence": list(self.evidence), "error": self.error,
                "started_at": self.started_at, "finished_at": self.finished_at}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlanStep":
        if not isinstance(data, dict):
            raise ValueError("步骤必须是对象")
        status = _check(str(data.get("status") or "pending"), STEP_STATUSES, "步骤状态")
        return cls(id=str(data.get("id") or ""), title=str(data.get("title") or ""),
                   acceptance=str(data.get("acceptance") or ""),
                   tools=[str(x) for x in data.get("tools") or []],
                   status=status, evidence=[str(x) for x in data.get("evidence") or []],
                   error=str(data.get("error") or ""),
                   started_at=data.get("started_at"), finished_at=data.get("finished_at"))


@dataclass
class Plan:
    id: str
    goal: str
    steps: list[PlanStep] = field(default_factory=list)
    revision: int = 1
    status: str = "planning"
    replans: int = 0
    max_replans: int = 2
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)

    @classmethod
    def new(cls, goal: str, steps: list[dict[str, Any]] | list[PlanStep],
            *, plan_id: str = "", max_replans: int = 2) -> "Plan":
        if not str(goal or "").strip():
            raise ValueError("计划目标不能为空")
        norm = []
        for idx, item in enumerate(steps, 1):
            if isinstance(item, PlanStep):
                norm.append(item)
            elif isinstance(item, dict):
                step = PlanStep.from_dict({**item, "id": str(item.get("id") or f"s{idx}")})
                norm.append(step)
            else:
                raise ValueError("步骤必须是对象")
        if not norm:
            raise ValueError("计划至少要有一步")
        if len({s.id for s in norm}) != len(norm):
            raise ValueError("步骤 id 必须唯一")
        return cls(id=plan_id or ("plan_" + uuid.uuid4().hex[:10]), goal=str(goal).strip(),
                   steps=norm, max_replans=max(0, int(max_replans)))

    def set_ready(self) -> None:
        _check(self.status, PLAN_STATUSES, "计划状态")
        if any(s.status == "running" for s in self.steps):
            raise ValueError("有步骤正在运行")
        self.status = "plan_ready"
        self.touch()

    def start(self) -> None:
        if self.status != "plan_ready":
            raise ValueError("计划尚未 ready")
        self.status = "executing"
        self.touch()

    def next_step(self) -> PlanStep | None:
        for step in self.steps:
            if step.status == "pending":
                return step
        return None

    def all_done(self) -> bool:
        return all(s.status in ("done", "skipped") for s in self.steps)

    def replan(self, *, goal: str | None = None,
               steps: list[PlanStep] | list[dict[str, Any]] | None = None) -> "Plan":
        if self.replans >= self.max_replans:
            raise ValueError("重规划次数已达上限")
        if not steps:
            raise ValueError("重规划必须给出新步骤")
        replacement = Plan.new(goal or self.goal, steps,
                               max_replans=self.max_replans).steps
        self.goal = str(goal or self.goal).strip()
        self.steps = replacement
        self.revision += 1
        self.replans += 1
        self.status = "plan_ready"
        self.touch()
        return self

    def touch(self) -> None:
        self.updated_at = _now()

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "goal": self.goal, "steps": [s.to_dict() for s in self.steps],
                "revision": self.revision, "status": self.status, "replans": self.replans,
                "max_replans": self.max_replans, "created_at": self.created_at,
                "updated_at": self.updated_at}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Plan":
        if not isinstance(data, dict):
            raise ValueError("计划必须是对象")
        plan = cls(id=str(data.get("id") or "plan"), goal=str(data.get("goal") or ""),
                   steps=[PlanStep.from_dict(x) for x in data.get("steps") or []],
                   revision=int(data.get("revision") or 1),
                   status=_check(str(data.get("status") or "planning"), PLAN_STATUSES, "计划状态"),
                   replans=int(data.get("replans") or 0),
                   max_replans=(2 if data.get("max_replans") is None
                                else max(0, int(data.get("max_replans") or 0))),
                   created_at=data.get("created_at") or _now(),
                   updated_at=data.get("updated_at") or _now())
        if not plan.id or not plan.goal or not plan.steps:
            raise ValueError("计划缺少 id/目标/步骤")
        return plan


@dataclass
class AgentNode:
    id: str
    parent_id: str
    role: str
    task: str
    status: str = "queued"
    tools: list[str] = field(default_factory=list)
    model: str = ""
    depth: int = 1
    budget: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    result_ref: str = ""
    summary: str = ""
    error: str = ""
    started_at: float | None = None
    finished_at: float | None = None

    def start(self) -> None:
        if self.status != "queued":
            raise ValueError("worker 不是 queued")
        self.status = "running"
        self.started_at = _now()

    def finish(self, *, result_ref: str = "", usage: dict[str, Any] | None = None,
               summary: str = "") -> None:
        if self.status != "running":
            raise ValueError("worker 不是 running")
        self.status = "done"
        self.result_ref = str(result_ref or "")
        self.summary = str(summary or "")
        self.usage = dict(usage or self.usage)
        self.finished_at = _now()

    def fail(self, error: str, *, usage: dict[str, Any] | None = None) -> None:
        if self.status not in ("queued", "running"):
            raise ValueError("worker 已终结")
        self.status = "failed"
        self.error = str(error or "未知错误")
        self.usage = dict(usage or self.usage)
        self.finished_at = _now()

    def cancel(self) -> None:
        if self.status in ("done", "failed", "cancelled"):
            return
        self.status = "cancelled"
        self.finished_at = _now()

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "parent_id": self.parent_id, "role": self.role,
                "task": self.task, "status": self.status, "tools": list(self.tools),
                "model": self.model, "depth": self.depth, "budget": dict(self.budget),
                "usage": dict(self.usage), "result_ref": self.result_ref,
                "summary": self.summary,
                "error": self.error, "started_at": self.started_at,
                "finished_at": self.finished_at}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentNode":
        if not isinstance(data, dict):
            raise ValueError("worker 必须是对象")
        return cls(id=str(data.get("id") or ""), parent_id=str(data.get("parent_id") or ""),
                   role=str(data.get("role") or "worker"), task=str(data.get("task") or ""),
                   status=_check(str(data.get("status") or "queued"), AGENT_STATUSES, "worker 状态"),
                   tools=[str(x) for x in data.get("tools") or []],
                   model=str(data.get("model") or ""), depth=int(data.get("depth") or 1),
                   budget=dict(data.get("budget") or {}), usage=dict(data.get("usage") or {}),
                   result_ref=str(data.get("result_ref") or ""),
                   summary=str(data.get("summary") or ""),
                   error=str(data.get("error") or ""),
                   started_at=data.get("started_at"), finished_at=data.get("finished_at"))


@dataclass
class ConversationRun:
    turn_id: str
    conv: str
    strategy: str = "linear"
    status: str = "idle"
    parent_turn_id: str = ""
    plan: Plan | None = None
    workers: dict[str, AgentNode] = field(default_factory=dict)
    termination: str = ""
    termination_reason: str = ""
    fallback_reason: str = ""
    budget: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    unclosed_calls: list[str] = field(default_factory=list)
    interrupted_calls: list[str] = field(default_factory=list)
    completed_calls: list[str] = field(default_factory=list)
    approvals: list[dict[str, Any]] = field(default_factory=list)
    resume_info: dict[str, Any] = field(default_factory=dict)
    abandoned: bool = False
    resumed_by: str = ""
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    schema_version: int = SCHEMA_VERSION

    @classmethod
    def new(cls, turn_id: str, conv: str, *, strategy: str = "linear",
            parent_turn_id: str = "") -> "ConversationRun":
        if not str(turn_id or "").strip() or not str(conv or "").strip():
            raise ValueError("turn_id 与 conv 不能为空")
        return cls(turn_id=str(turn_id), conv=str(conv),
                   strategy=_check(strategy, STRATEGIES, "编排策略"),
                   parent_turn_id=str(parent_turn_id or ""),
                   schema_version=SCHEMA_VERSION)

    def set_strategy(self, strategy: str) -> None:
        _check(strategy, STRATEGIES, "编排策略")
        if self.status not in ("idle", "done", "failed", "cancelled", "interrupted"):
            raise ValueError("只能在回合开始前或干净结束边界切换编排策略")
        self.strategy = strategy
        self.touch()

    def attach_plan(self, plan: Plan) -> None:
        if self.strategy != "plan_execute":
            raise ValueError("只有计划-执行策略可以附加计划")
        if self.status not in ("idle", "planning", "plan_ready", "executing", "verifying",
                               "replanning", "finalizing"):
            raise ValueError("当前状态不能附加计划")
        self.plan = plan
        self.status = "plan_ready" if plan.status == "plan_ready" else plan.status
        self.touch()

    def spawn_worker(self, parent_id: str, *, task: str, role: str = "worker",
                     tools: list[str] | None = None, model: str = "",
                     budget: dict[str, Any] | None = None) -> AgentNode:
        if self.strategy != "manager_worker":
            raise ValueError("当前策略不是主从协作")
        if self.status not in ("idle", "running", "workers_running", "collecting", "reviewing"):
            raise ValueError("当前状态不能派发 worker")
        parent = self.workers.get(parent_id)
        if parent is None:
            if parent_id != "root":
                raise ValueError("父 worker 不存在")
            parent_tools: list[str] = []
            depth = 0
        else:
            parent_tools = parent.tools
            depth = parent.depth
            if parent.depth >= 1:
                raise ValueError("只允许一层子代理，禁止递归派发")
        chosen = [str(x) for x in (tools or [])]
        if parent is not None and any(x not in parent_tools for x in chosen):
            raise ValueError("worker 工具面必须是父代理的严格子集")
        worker = AgentNode(id="worker_" + uuid.uuid4().hex[:8], parent_id=parent_id,
                           role=str(role or "worker"), task=str(task or ""),
                           tools=chosen, model=str(model or ""), depth=depth + 1,
                           budget=dict(budget or {}))
        if not worker.task:
            raise ValueError("worker 任务不能为空")
        self.workers[worker.id] = worker
        self.status = "workers_running"
        self.touch()
        return worker

    def cancel(self) -> None:
        self.status = "cancelled"
        self.termination = "cancelled"
        for worker in self.workers.values():
            worker.cancel()
        self.touch()

    def note_approval(self, call_id: str, agent: str, name: str, reason: str = "",
                      *, ticket: str = "", expires_at: float = 0.0) -> None:
        """记录一次待审批、归属 agent 与票据元数据；同一 call_id 覆盖旧记录。"""
        key = str(call_id or "")
        if not key:
            return
        self.approvals = [item for item in self.approvals if item.get("call_id") != key]
        record = {"call_id": key, "agent": str(agent or "root"),
                  "name": str(name or ""), "reason": str(reason or ""),
                  "decision": "pending", "at": _now(),
                  "ticket": str(ticket or ""),
                  "expires_at": float(expires_at or 0.0)}
        self.approvals.append(record)
        self.approvals = self.approvals[-50:]
        self.touch()

    def resolve_approval(self, call_id: str, decision: str) -> bool:
        key = str(call_id or "")
        for item in reversed(self.approvals):
            if item.get("call_id") == key:
                item["decision"] = str(decision or "denied")
                item["decided_at"] = _now()
                self.touch()
                return True
        return False

    def abandon(self, reason: str = "操作者放弃续跑") -> None:
        """显式放弃：关闭运行与计划，阻止再次续跑；不回放任何工具。"""
        if self.plan is not None:
            self.plan.status = "cancelled"
            self.plan.touch()
        for worker in self.workers.values():
            if worker.status in ("queued", "running"):
                worker.status = "interrupted"
                worker.finished_at = worker.finished_at or _now()
        self.abandoned = True
        self.status = "cancelled"
        self.termination = "cancelled"
        self.termination_reason = str(reason or "操作者放弃续跑")
        for item in self.approvals:
            if item.get("decision") == "pending":
                item["decision"] = "cancelled"
        self.touch()

    def recover_interrupted(self, *, ticket_states: dict[str, str] | None = None) -> dict[str, Any]:
        """进程重启恢复：未完成步骤/worker 置 interrupted，不自动重放工具。

        ``ticket_states`` 来自审批票据存储（pending/allow/deny/timeout/used/gone）：
        仍 pending 且未过期的审批保持 pending 供重启后继续决定；已决定/过期/失效的
        同步为对应决策。未提供时保留带未过期票据的 pending 记录，其余按取消处理。
        """
        changed = []
        if self.plan is not None:
            for step in self.plan.steps:
                if step.status in ("running",):
                    step.status = "interrupted"
                    step.finished_at = _now()
                    changed.append("plan:" + step.id)
            if self.plan.status not in ("done", "failed", "cancelled", "interrupted"):
                self.plan.status = "interrupted"
                changed.append("plan")
        for worker in self.workers.values():
            if worker.status in ("queued", "running"):
                worker.status = "interrupted"
                worker.finished_at = _now()
                changed.append("worker:" + worker.id)
        if self.status not in ("done", "failed", "cancelled", "interrupted"):
            self.status = "interrupted"
            changed.append("run")
        self.interrupted_calls = sorted(set(self.interrupted_calls) | set(self.unclosed_calls))
        changed.extend(self.sync_approvals(ticket_states))
        self.termination = "interrupted"
        self.touch()
        return {"changed": changed, "unclosed_calls": list(self.unclosed_calls)}

    def sync_approvals(self, ticket_states: dict[str, str] | None = None) -> list[str]:
        """把 pending 审批与票据状态同步；仍 pending 且未过期的票据保留待决定。"""
        states = ticket_states if isinstance(ticket_states, dict) else None
        changed: list[str] = []
        now = time.time()
        for item in self.approvals:
            if item.get("decision") != "pending":
                continue
            ticket = str(item.get("ticket") or "")
            try:
                expires = float(item.get("expires_at") or 0)
            except (TypeError, ValueError):
                expires = 0.0
            if states is not None:
                state = str(states.get(ticket) or "") if ticket else ""
                if state == "pending":
                    continue
                decision = {"allow": "approved", "deny": "denied",
                            "timeout": "timeout", "used": "gone",
                            "gone": "gone"}.get(state, "")
                if decision:
                    item["decision"] = decision
                    changed.append("approval:" + str(item.get("call_id") or ""))
                    continue
            if ticket and (expires <= 0 or expires > now):
                continue
            item["decision"] = "cancelled"
            changed.append("approval:" + str(item.get("call_id") or ""))
        if changed:
            self.touch()
        return changed

    def touch(self) -> None:
        self.updated_at = _now()

    def to_dict(self) -> dict[str, Any]:
        return {"schemaVersion": self.schema_version, "turn_id": self.turn_id,
                "conv": self.conv, "strategy": self.strategy, "status": self.status,
                "parent_turn_id": self.parent_turn_id,
                "plan": self.plan.to_dict() if self.plan else None,
                "workers": {k: v.to_dict() for k, v in self.workers.items()},
                "termination": self.termination,
                "termination_reason": self.termination_reason,
                "fallback_reason": self.fallback_reason,
                "budget": dict(self.budget), "usage": dict(self.usage),
                "unclosed_calls": list(self.unclosed_calls),
                "interrupted_calls": list(self.interrupted_calls),
                "completed_calls": list(self.completed_calls),
                "approvals": [dict(item) for item in self.approvals],
                "resume_info": dict(self.resume_info),
                "abandoned": bool(self.abandoned), "resumed_by": self.resumed_by,
                "created_at": self.created_at, "updated_at": self.updated_at}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConversationRun":
        if not isinstance(data, dict) or int(data.get("schemaVersion") or 0) != SCHEMA_VERSION:
            raise ValueError("运行状态 schemaVersion 不支持")
        run = cls(turn_id=str(data.get("turn_id") or ""), conv=str(data.get("conv") or ""),
                  strategy=_check(str(data.get("strategy") or "linear"), STRATEGIES, "编排策略"),
                  status=_check(str(data.get("status") or "idle"), RUN_STATUSES, "运行状态"),
                  parent_turn_id=str(data.get("parent_turn_id") or ""),
                  plan=Plan.from_dict(data["plan"]) if data.get("plan") else None,
                  workers={str(k): AgentNode.from_dict(v)
                           for k, v in (data.get("workers") or {}).items()},
                  termination=str(data.get("termination") or ""),
                  termination_reason=str(data.get("termination_reason") or ""),
                  fallback_reason=str(data.get("fallback_reason") or ""),
                  budget=dict(data.get("budget") or {}), usage=dict(data.get("usage") or {}),
                  unclosed_calls=[str(x) for x in data.get("unclosed_calls") or []],
                  interrupted_calls=[str(x) for x in data.get("interrupted_calls") or []],
                  completed_calls=[str(x) for x in data.get("completed_calls") or []],
                  approvals=[dict(item) for item in data.get("approvals") or []
                             if isinstance(item, dict)],
                  resume_info=dict(data.get("resume_info") or {}),
                  abandoned=bool(data.get("abandoned")),
                  resumed_by=str(data.get("resumed_by") or ""),
                  created_at=data.get("created_at") or _now(),
                  updated_at=data.get("updated_at") or _now(),
                  schema_version=SCHEMA_VERSION)
        if not run.turn_id or not run.conv:
            raise ValueError("运行状态缺少 turn_id/conv")
        return run

    def save(self, path: str | os.PathLike[str]) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
        try:
            tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "ConversationRun":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)
