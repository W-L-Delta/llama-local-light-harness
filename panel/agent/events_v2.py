# -*- coding: utf-8 -*-
"""事件协议 v2 的扩展事件（设计 §16.2 / §17.2）。

本模块只定义新事件类型、payload 编码与逐事件校验；信封（proto/seq/turn_id/agent_id）
由 `agent.events.Event` 统一产出，序号由 `agent.events.Builder` 分配。
工具 call/result 的全局配对与终止顺序仍由 `agent.events.validate` 负责。

约定：事件的 envelope `agent_id` 是**产生/归属**该事件的 agent；`agent.*` 事件的
payload 用 `agent` / `parent` 表示被描述的子 agent 身份，避免与信封混淆。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, ClassVar, Mapping, Sequence

from agent.events import Event, ProtocolError, ROOT_AGENT

TOOL_STATES = frozenset({"queued", "running", "waiting_resource", "waiting_approval",
                         "waiting_user", "cancelled"})
AGENT_STATES = frozenset({"queued", "running", "done", "failed", "cancelled"})
AGENT_TERMINAL = frozenset({"done", "failed", "cancelled"})
PLAN_STEP_STATES = frozenset({"pending", "running", "done", "failed", "skipped"})
BUDGET_KINDS = frozenset({"rounds", "active_ms", "tokens"})
GUARD_SCOPES = frozenset({"turn", "agent"})
BUDGET_SCOPES = frozenset({"turn", "agent", "worker"})


def _num(value: Any, label: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProtocolError(f"{label} 必须是有限数值")
    if value < minimum:
        raise ProtocolError(f"{label} 不能小于 {minimum}")
    return float(value)


def _int(value: Any, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ProtocolError(f"{label} 必须是 >= {minimum} 的整数")
    return int(value)


def _steps(raw: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], ...]:
    out: list[dict[str, Any]] = []
    for item in raw or ():
        if not isinstance(item, Mapping):
            raise ProtocolError("plan steps 的每一项必须是对象")
        out.append(dict(item))
    return tuple(out)


# ---------------------------------------------------------------- 用量 / 工具状态


@dataclass(frozen=True)
class ModelUsage(Event):
    """单次模型调用的真实 usage；loop 每轮模型调用后发送（上游没给就不发）。"""

    TYPE: ClassVar[str] = "model.usage"

    round: int = 1
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    prompt_ms: float = 0.0
    predicted_per_second: float = 0.0

    def __post_init__(self) -> None:
        _int(self.round, "model.usage.round", minimum=1)
        _int(self.prompt_tokens, "model.usage.prompt_tokens")
        _int(self.completion_tokens, "model.usage.completion_tokens")
        _int(self.cached_tokens, "model.usage.cached_tokens")
        _int(self.reasoning_tokens, "model.usage.reasoning_tokens")
        if self.cached_tokens > self.prompt_tokens:
            raise ProtocolError("model.usage.cached_tokens 不能大于 prompt_tokens")
        _num(self.prompt_ms, "model.usage.prompt_ms")
        _num(self.predicted_per_second, "model.usage.predicted_per_second")

    def payload(self) -> dict[str, Any]:
        return {
            "round": int(self.round),
            "prompt_tokens": int(self.prompt_tokens),
            "completion_tokens": int(self.completion_tokens),
            "cached_tokens": int(self.cached_tokens),
            "reasoning_tokens": int(self.reasoning_tokens),
            "prompt_ms": float(self.prompt_ms),
            "predicted_per_second": float(self.predicted_per_second),
        }


@dataclass(frozen=True)
class ToolState(Event):
    """工具调用生命周期状态（非终止；之后仍必须有同 call_id 的 tool.result）。"""

    TYPE: ClassVar[str] = "tool.state"

    call_id: str = ""
    state: str = "queued"
    reason: str = ""
    resource: str = ""
    position: int = 0

    def __post_init__(self) -> None:
        if not str(self.call_id or "").strip():
            raise ProtocolError("tool.state 缺少 call_id")
        if self.state not in TOOL_STATES:
            raise ProtocolError(f"tool.state 的 state 非法：{self.state!r}")
        _int(self.position, "tool.state.position")

    def payload(self) -> dict[str, Any]:
        return {"call_id": self.call_id, "state": self.state, "reason": self.reason,
                "resource": self.resource, "position": int(self.position)}


# ---------------------------------------------------------------- 守卫 / 预算


@dataclass(frozen=True)
class _GuardBase(Event):
    reason: str = ""
    scope: str = "turn"
    tool: str = ""
    repeated: int = 0
    no_progress_rounds: int = 0
    text: str = ""

    def __post_init__(self) -> None:
        if not str(self.reason or "").strip():
            raise ProtocolError(f"{self.TYPE} 缺少可读的 reason")
        if self.scope not in GUARD_SCOPES:
            raise ProtocolError(f"{self.TYPE} 的 scope 非法：{self.scope!r}")
        _int(self.repeated, f"{self.TYPE}.repeated")
        _int(self.no_progress_rounds, f"{self.TYPE}.no_progress_rounds")

    def payload(self) -> dict[str, Any]:
        return {"reason": self.reason, "scope": self.scope, "tool": self.tool,
                "repeated": int(self.repeated),
                "no_progress_rounds": int(self.no_progress_rounds), "text": self.text}


@dataclass(frozen=True)
class GuardWarning(_GuardBase):
    """软提醒：已向下一轮注入 system 提醒，不打断执行。"""

    TYPE: ClassVar[str] = "guard.warning"


@dataclass(frozen=True)
class GuardStop(_GuardBase):
    """硬停止：本轮停止继续调用工具，转入无工具收尾轮。"""

    TYPE: ClassVar[str] = "guard.stop"


@dataclass(frozen=True)
class _BudgetBase(Event):
    kind: str = "tokens"
    used: int = 0
    limit: int = 0
    scope: str = "turn"
    text: str = ""

    def __post_init__(self) -> None:
        if self.kind not in BUDGET_KINDS:
            raise ProtocolError(f"{self.TYPE} 的 kind 非法：{self.kind!r}")
        _int(self.used, f"{self.TYPE}.used")
        _int(self.limit, f"{self.TYPE}.limit")
        if self.scope not in BUDGET_SCOPES:
            raise ProtocolError(f"{self.TYPE} 的 scope 非法：{self.scope!r}")

    def payload(self) -> dict[str, Any]:
        return {"kind": self.kind, "used": int(self.used), "limit": int(self.limit),
                "scope": self.scope, "text": self.text}


@dataclass(frozen=True)
class BudgetUpdated(_BudgetBase):
    """预算用量变化（非终止）。"""

    TYPE: ClassVar[str] = "budget.updated"


@dataclass(frozen=True)
class BudgetExhausted(_BudgetBase):
    """预算耗尽（非终止；之后走无工具收尾并由 turn.finished 标 budget_exhausted）。"""

    TYPE: ClassVar[str] = "budget.exhausted"


# ---------------------------------------------------------------- 计划


@dataclass(frozen=True)
class PlanCreated(Event):
    """计划创建（revision 从 1 开始）。"""

    TYPE: ClassVar[str] = "plan.created"

    plan_id: str = ""
    revision: int = 1
    goal: str = ""
    status: str = "ready"
    steps: tuple[dict[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if not str(self.plan_id or "").strip():
            raise ProtocolError("plan.created 缺少 plan_id")
        _int(self.revision, "plan.created.revision", minimum=1)
        object.__setattr__(self, "steps", _steps(self.steps))

    def payload(self) -> dict[str, Any]:
        return {"plan_id": self.plan_id, "revision": int(self.revision), "goal": self.goal,
                "status": self.status, "steps": [dict(s) for s in self.steps]}


@dataclass(frozen=True)
class PlanUpdated(Event):
    """计划更新 / 重规划：revision 严格递增。"""

    TYPE: ClassVar[str] = "plan.updated"

    plan_id: str = ""
    revision: int = 1
    goal: str = ""
    status: str = ""
    steps: tuple[dict[str, Any], ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if not str(self.plan_id or "").strip():
            raise ProtocolError("plan.updated 缺少 plan_id")
        _int(self.revision, "plan.updated.revision", minimum=1)
        object.__setattr__(self, "steps", _steps(self.steps))

    def payload(self) -> dict[str, Any]:
        return {"plan_id": self.plan_id, "revision": int(self.revision), "goal": self.goal,
                "status": self.status, "steps": [dict(s) for s in self.steps],
                "reason": self.reason}


@dataclass(frozen=True)
class PlanStepUpdated(Event):
    """计划步骤状态变化。"""

    TYPE: ClassVar[str] = "plan.step_updated"

    plan_id: str = ""
    step_id: str = ""
    status: str = "pending"
    revision: int = 0
    note: str = ""

    def __post_init__(self) -> None:
        if not str(self.plan_id or "").strip() or not str(self.step_id or "").strip():
            raise ProtocolError("plan.step_updated 缺少 plan_id / step_id")
        if self.status not in PLAN_STEP_STATES:
            raise ProtocolError(f"plan.step_updated 的 status 非法：{self.status!r}")
        _int(self.revision, "plan.step_updated.revision")

    def payload(self) -> dict[str, Any]:
        return {"plan_id": self.plan_id, "step_id": self.step_id, "status": self.status,
                "revision": int(self.revision), "note": self.note}


# ---------------------------------------------------------------- 子代理


@dataclass(frozen=True)
class AgentSpawned(Event):
    """子代理创建：parent 必须已存在（root 或更早 spawn 的 agent）。"""

    TYPE: ClassVar[str] = "agent.spawned"

    agent: str = ""
    parent: str = ROOT_AGENT
    role: str = ""
    task: str = ""
    model: str = ""
    tools: tuple[str, ...] = ()
    budget: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not str(self.agent or "").strip() or self.agent == ROOT_AGENT:
            raise ProtocolError("agent.spawned 的 agent 必须是非 root 的非空 id")
        if not str(self.parent or "").strip():
            raise ProtocolError("agent.spawned 缺少 parent")
        object.__setattr__(self, "tools", tuple(str(t) for t in (self.tools or ())))

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"agent": self.agent, "parent": self.parent,
                               "role": self.role, "task": self.task, "model": self.model,
                               "tools": list(self.tools)}
        if self.budget is not None:
            out["budget"] = dict(self.budget)
        return out


@dataclass(frozen=True)
class AgentState(Event):
    """子代理当前状态与步骤。"""

    TYPE: ClassVar[str] = "agent.state"

    agent: str = ""
    state: str = "queued"
    step: str = ""
    budget: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not str(self.agent or "").strip():
            raise ProtocolError("agent.state 缺少 agent")
        if self.state not in AGENT_STATES:
            raise ProtocolError(f"agent.state 的 state 非法：{self.state!r}")

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"agent": self.agent, "state": self.state, "step": self.step}
        if self.budget is not None:
            out["budget"] = dict(self.budget)
        return out


@dataclass(frozen=True)
class AgentFinished(Event):
    """子代理结束（终态一次）。"""

    TYPE: ClassVar[str] = "agent.finished"

    agent: str = ""
    state: str = "done"
    summary: str = ""
    result_ref: str = ""
    error: str = ""
    usage: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not str(self.agent or "").strip():
            raise ProtocolError("agent.finished 缺少 agent")
        if self.state not in AGENT_TERMINAL:
            raise ProtocolError(f"agent.finished 的 state 必须是终态：{self.state!r}")

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"agent": self.agent, "state": self.state,
                               "summary": self.summary, "result_ref": self.result_ref,
                               "error": self.error}
        if self.usage is not None:
            out["usage"] = dict(self.usage)
        return out


# ---------------------------------------------------------------- 资源排队


@dataclass(frozen=True)
class ResourceQueued(Event):
    """资源申请进入队列。"""

    TYPE: ClassVar[str] = "resource.queued"

    request_id: str = ""
    resource: str = ""
    key: str = ""
    reason: str = ""
    position: int = 0
    tool_call_id: str = ""
    priority: int = 0

    def __post_init__(self) -> None:
        if not str(self.request_id or "").strip() or not str(self.resource or "").strip():
            raise ProtocolError("resource.queued 缺少 request_id / resource")
        _int(self.position, "resource.queued.position")

    def payload(self) -> dict[str, Any]:
        return {"request_id": self.request_id, "resource": self.resource, "key": self.key,
                "reason": self.reason, "position": int(self.position),
                "tool_call_id": self.tool_call_id, "priority": int(self.priority)}


@dataclass(frozen=True)
class ResourceGranted(Event):
    """资源已授予（一次排队/一次立即申请得到一个租约）。"""

    TYPE: ClassVar[str] = "resource.granted"

    request_id: str = ""
    resource: str = ""
    key: str = ""
    wait_ms: int = 0
    tool_call_id: str = ""
    lease: str = ""

    def __post_init__(self) -> None:
        if not str(self.request_id or "").strip() or not str(self.resource or "").strip():
            raise ProtocolError("resource.granted 缺少 request_id / resource")
        _int(self.wait_ms, "resource.granted.wait_ms")

    def payload(self) -> dict[str, Any]:
        return {"request_id": self.request_id, "resource": self.resource, "key": self.key,
                "wait_ms": int(self.wait_ms), "tool_call_id": self.tool_call_id,
                "lease": self.lease}


# ---------------------------------------------------------------- 校验

V2_TYPES = frozenset({
    "model.usage", "tool.state", "guard.warning", "guard.stop", "budget.updated",
    "budget.exhausted", "plan.created", "plan.updated", "plan.step_updated",
    "agent.spawned", "agent.state", "agent.finished", "resource.queued", "resource.granted",
})


def validate_event(ev: Event, state: dict[str, Any]) -> bool:
    """校验一个 v2 扩展事件；返回 False 表示不是本模块认识的事件（调用方按未知忽略）。"""
    kind = str(getattr(ev, "TYPE", ""))
    if kind not in V2_TYPES:
        return False
    if int(getattr(ev, "proto", 0) or 0) < 2:
        raise ProtocolError(f"{kind} 属于协议 v2，不能出现在 proto={getattr(ev, 'proto', 0)!r} 的事件流")
    calls: dict[str, bool] = state.setdefault("calls", {})
    agents: set[str] = state.setdefault("agents", {ROOT_AGENT})
    plans: dict[str, int] = state.setdefault("plans", {})
    finished_agents: set[str] = state.setdefault("finished_agents", set())
    resources: set[str] = state.setdefault("resources", set())

    if kind == "tool.state":
        if ev.call_id not in calls:
            raise ProtocolError(f"tool.state 没有对应的 tool.call：{ev.call_id!r}")
        if calls[ev.call_id]:
            raise ProtocolError(f"tool.call {ev.call_id!r} 已经出过 tool.result，不能再报状态")
    elif kind == "plan.created":
        plans[ev.plan_id] = int(ev.revision)
    elif kind == "plan.updated":
        if ev.plan_id not in plans:
            raise ProtocolError(f"plan.updated 没有对应的 plan.created：{ev.plan_id!r}")
        if int(ev.revision) <= plans[ev.plan_id]:
            raise ProtocolError("plan.updated 的 revision 必须严格递增")
        plans[ev.plan_id] = int(ev.revision)
    elif kind == "plan.step_updated":
        if ev.plan_id not in plans:
            raise ProtocolError(f"plan.step_updated 没有对应的 plan.created：{ev.plan_id!r}")
        if int(getattr(ev, "revision", 0)) > plans[ev.plan_id]:
            raise ProtocolError("plan.step_updated 的 revision 超过当前计划 revision")
    elif kind == "agent.spawned":
        if ev.parent not in agents:
            raise ProtocolError(f"agent.spawned 的 parent 不存在：{ev.parent!r}")
        if ev.agent in agents:
            raise ProtocolError(f"agent.spawned 的 agent 重复：{ev.agent!r}")
        agents.add(ev.agent)
    elif kind == "agent.state":
        if ev.agent not in agents:
            raise ProtocolError(f"agent.state 的 agent 不存在：{ev.agent!r}")
    elif kind == "agent.finished":
        if ev.agent not in agents:
            raise ProtocolError(f"agent.finished 的 agent 不存在：{ev.agent!r}")
        if ev.agent == ROOT_AGENT:
            raise ProtocolError("agent.finished 不能用于根 agent（根用 turn.finished）")
        if ev.agent in finished_agents:
            raise ProtocolError(f"agent.finished 重复：{ev.agent!r}")
        finished_agents.add(ev.agent)
    elif kind in ("resource.queued", "resource.granted"):
        if ev.tool_call_id and ev.tool_call_id not in calls:
            raise ProtocolError(f"{kind} 的 tool_call_id 没有对应的 tool.call：{ev.tool_call_id!r}")
        if kind == "resource.queued":
            resources.add(ev.request_id)
    return True
