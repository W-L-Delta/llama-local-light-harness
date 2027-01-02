# -*- coding: utf-8 -*-
"""worker 派发的生成器实现。

根回合循环通过 `execute_tool` 钩子 `yield from spawn_events(...)`，让 worker 的
模型/工具/审批事件实时进入根事件流；非流式直调（OrchestrationExecutor.run）
由控制器同步消费同一个生成器并附到 `outcome.events`。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Mapping

from agent import orchestration_tools as tools_mod
from agent.events import ROOT_AGENT
from agent.events_v2 import AgentFinished, AgentSpawned, AgentState
from agent.prompt import is_en_lang
from core.resource_governor import READ_TOOLS

SAFE_WORKER_TOOLS = frozenset(set(READ_TOOLS) | {"web_search", "web_fetch"})


def _outcome(ok: bool, output: str, events: list[Any] | None = None) -> Any:
    return SimpleNamespace(ok=bool(ok), output=str(output or ""), truncated=False,
                           pending=None, images=(), archive_ref="",
                           events=list(events or []))


def _spawn_error(message: str) -> Any:
    return _outcome(False, "派发 worker 失败：" + message)


def worker_events(controller: Any, worker: Any, *, max_rounds: int,
                  emit_spawned: bool = False, prior_usage: dict[str, Any] | None = None):
    """生成器：运行已存在的 worker 节点；新派发与续跑重试共用同一执行路径。"""
    t = controller.t
    worker.start()
    if emit_spawned:
        yield t.builder.emit(
            AgentSpawned, agent=worker.id, parent=ROOT_AGENT, role=worker.role,
            task=worker.task, model=worker.model, tools=tuple(worker.tools),
            budget=dict(worker.budget))
    yield t.builder.emit(
        AgentState, agent_id=worker.id, agent=worker.id, state=worker.status,
        step="", budget={"used": t.budget.snapshot()})
    controller._save()
    wrapped = getattr(t.executor, "_base", None)
    base = wrapped if wrapped is not None else t.executor
    from agent.orchestration_worker import run_worker

    worker_lease = None
    result: dict[str, Any]
    controller._release_parent()
    lease_events: list[Any] = []
    try:
        worker_lease = controller._acquire(worker.id, "worker", lease_events)
        for event in lease_events:
            yield event
        lease_events = []
        if controller.governor is not None and worker_lease is None:
            result = {"state": "failed", "summary": "", "rounds": 0,
                      "error": "模型资源暂不可用", "usage": {}}
        else:
            try:
                result = yield from run_worker(
                    t, controller, worker, executor=base,
                    max_rounds=max_rounds,
                    timeout_s=controller.worker_timeout)
            except Exception as exc:  # noqa: BLE001 - worker 故障不拖垮父回合
                result = {"state": "failed", "summary": "", "rounds": 0,
                          "error": "worker 内部异常：" + (str(exc) or type(exc).__name__),
                          "usage": {}}
    finally:
        controller._release(worker_lease)
        controller.parent_lease = controller._acquire(
            ROOT_AGENT, "continuation", lease_events)
    for event in lease_events:
        yield event
    state = str(result.get("state") or "failed")
    summary = str(result.get("summary") or "")[:6000]
    error = str(result.get("error") or "")
    usage = dict(result.get("usage") or {})
    if prior_usage:
        combined = dict(prior_usage)
        for key, value in usage.items():
            try:
                combined[key] = int(combined.get(key) or 0) + int(value or 0)
            except (TypeError, ValueError):
                combined[key] = value
        usage = combined
    if state == "done":
        worker.finish(result_ref="tool_result", usage=usage, summary=summary)
    elif state == "cancelled":
        worker.cancel()
        worker.usage = usage
        worker.summary = summary
    else:
        state = "failed"
        worker.fail(error or "worker 失败", usage=usage)
        worker.summary = summary
    yield t.builder.emit(
        AgentState, agent_id=worker.id, agent=worker.id, state=state, step="",
        budget={"used": t.budget.snapshot()})
    yield t.builder.emit(
        AgentFinished, agent_id=worker.id, agent=worker.id, state=state,
        summary=summary, result_ref=worker.result_ref,
        error=error, usage=usage)
    controller.run.status = "running"
    controller.run.touch()
    controller._save()
    en = is_en_lang(getattr(t, "lang", "zh"))
    if state == "done":
        output = ("[worker done] " if en else "【worker 完成】") + worker.id + "\n" + summary
    elif state == "cancelled":
        output = ("[worker cancelled] " if en else "【worker 已取消】") + worker.id
    else:
        output = (("[worker failed] " if en else "【worker 失败】") + worker.id +
                  "：" + (error or "未知错误"))
    return _outcome(state == "done", output)


def resume_worker_events(controller: Any, worker: Any):
    """生成器：续跑时只重跑未完成的已有 worker，保留同一 worker id 与归属。"""
    try:
        max_rounds = int((worker.budget or {}).get("max_rounds")
                         or controller._worker_max_rounds({}))
    except (TypeError, ValueError):
        max_rounds = controller._worker_max_rounds({})
    max_rounds = max(1, min(6, max_rounds))
    prior = dict(worker.usage or {})
    return (yield from worker_events(
        controller, worker, max_rounds=max_rounds, emit_spawned=True,
        prior_usage=prior))


def spawn_events(controller: Any, args: Mapping[str, Any]):  # noqa: ANN201
    """生成器：逐个产出 worker 事件，最终 return 工具结果（与普通工具同形）。"""
    t = controller.t
    task = str(args.get("task") or "").strip()
    if not task:
        return _spawn_error("task 不能为空")
    raw_tools = args.get("tools")
    if not isinstance(raw_tools, list):
        return _spawn_error("tools 必须是数组")
    chosen = list(dict.fromkeys(str(x).strip() for x in raw_tools
                                if str(x or "").strip()))
    if not chosen:
        return _spawn_error("tools 不能为空")
    parent_tools = {str(x) for x in (getattr(t.view, "tool_names", ()) or ())}
    if any(name in tools_mod.INTERNAL_TOOL_NAMES for name in chosen):
        return _spawn_error("worker 不能获得内部编排工具")
    outside = sorted(set(chosen) - parent_tools)
    if outside:
        return _spawn_error("工具不在父代理能力面内：" + ", ".join(outside))
    unsafe = sorted(set(chosen) - SAFE_WORKER_TOOLS)
    if unsafe:
        return _spawn_error("worker 只允许只读工具：" + ", ".join(unsafe))
    if not set(chosen) < parent_tools:
        return _spawn_error("worker 工具面必须是父代理的严格子集")
    if controller.worker_count >= controller.max_workers:
        return _spawn_error("本回合 worker 数量已达上限")
    try:
        worker = controller.run.spawn_worker(
            "root", task=task[:4000], role=str(args.get("role") or "worker")[:80],
            tools=chosen, model=str(getattr(t.view, "alias", "") or ""),
            budget={"max_rounds": controller._worker_max_rounds(args),
                    "mode": "serial_read_only"})
    except ValueError as exc:
        return _spawn_error(str(exc))
    controller.worker_count += 1
    return (yield from worker_events(
        controller, worker, max_rounds=controller._worker_max_rounds(args),
        emit_spawned=True))
