# -*- coding: utf-8 -*-
"""loop 与编排控制器的接线钩子：策略入口、执行面包装、审批归属与收尾。"""
from __future__ import annotations

from typing import Any, Mapping

from agent import orchestration_tools as tools_mod
from agent.events import ROOT_AGENT
from agent.orchestration_state import normalize_strategy


class OrchestrationExecutor:
    """叠加在真实 executor 上的内部工具入口；能力工具原样委派。"""

    def __init__(self, controller: Any, base: Any) -> None:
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


def begin(t: Any):  # noqa: ANN201 - 生成器
    """在 turn.started 之后接入策略；linear 或初始化失败时保持原线性路径。"""
    from agent import orchestration_engine as engine

    t.orchestration = None
    strategy = normalize_strategy(getattr(t.view, "orchestration", "linear"))
    limits = getattr(t, "limits", None)
    resume = limits.get("resume") if isinstance(limits, Mapping) else None
    if strategy == "linear" and not isinstance(resume, Mapping):
        return
    controller = None
    try:
        controller = engine.Controller(t, strategy)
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
    controller.approval_pending(call_id, ROOT_AGENT, name,
                                str((pending or {}).get("reason") or "") if isinstance(pending, Mapping) else "",
                                pending)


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
