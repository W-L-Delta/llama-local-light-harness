# -*- coding: utf-8 -*-
"""编排运行操作接口：显式中断续跑 / 放弃。

- ``/api/orchestration/resume``：先只读预览父运行（同会话、计划-执行、未放弃、未续跑、
  仍有剩余步骤），补写末尾未闭合调用的取消回执，然后复用现有后台回合管线启动一个新回合；
  新回合携带父计划与续跑标记，只执行剩余步骤，不重放已完成步骤；响应返回 turn_id，
  聊天页会按既有 /api/agent/attach 自动跟随（审批也在聊天页逐个处理）。
- ``/api/orchestration/abandon``：显式放弃，标记计划取消且不可再续跑；不调用模型/工具。
- 仅做输入校验与调度；不推导权限、不改闸门、不执行工具。
"""
from __future__ import annotations

from collections.abc import Mapping

from agent import runs as agent_runs
from agent import runtime


def _data(payload) -> dict:
    return dict(payload) if isinstance(payload, Mapping) else {}


def _ids(data: Mapping) -> tuple[str, str]:
    conv = str(data.get("conv") or "").strip()
    turn_id = str(data.get("turn_id") or data.get("parent_turn_id") or "").strip()
    return conv, turn_id


def _lang(data: Mapping) -> str:
    return "en" if str(data.get("lang") or "").strip().lower().startswith("en") else "zh"


def post_orchestration_resume(h, path, payload, A):
    del path, A
    data = _data(payload)
    conv, turn_id = _ids(data)
    if not conv or not turn_id:
        return h._error("需要 conv 与 turn_id", 400)
    from agent import orchestration_resume as resume_mod

    try:
        view = runtime.resolve_view(conv)
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)
    if view.orchestration not in ("plan_execute", "manager_worker"):
        return h._json({"ok": False, "code": "strategy_mismatch",
                        "error": "续跑需要模型卡编排策略为「计划-执行」或「主从协作」；当前为 "
                                 + str(view.orchestration)}, 409)
    if agent_runs.active_for(conv) is not None:
        return h._json({"ok": False, "code": "turn_busy",
                        "error": "这个会话正在回答，请先停止或等它结束"}, 409)
    try:
        preview = resume_mod.preview(conv, turn_id)
    except resume_mod.ResumeError as exc:
        return h._json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
    if str(preview.get("strategy") or "") != str(view.orchestration):
        return h._json({"ok": False, "code": "strategy_mismatch",
                        "error": "当前模型卡编排策略与父运行不一致：父运行 "
                                 + str(preview.get("strategy") or "")}, 409)

    from . import agent as agent_api
    from agent.cancel import CancelSignal

    lang = _lang(data)
    prompt = resume_mod.prompt_for(preview, lang)
    try:
        ctx = agent_api._prepare({"conv": conv, "prompt": prompt, "lang": lang},
                                 persist_user=False)
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)
    signal = CancelSignal()
    ctx["signal"] = signal
    model = str(getattr(ctx.get("view"), "alias", "") or "")
    try:
        job = agent_runs.create(conv, model, signal)
    except agent_runs.TurnRejected as exc:
        return h._error(str(exc), exc.status)
    ctx["turn_id"] = job.turn_id
    try:
        try:
            applied = resume_mod.apply(conv, turn_id)
        except resume_mod.ResumeError as exc:
            for item in agent_api._terminal_events(
                    ctx, exc.code, str(exc), job.turn_id, seq_start=job.count()):
                job.publish(item)
            agent_runs.finish(job)
            return h._json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        ctx["limits"] = {"resume": {
            "parent_turn_id": turn_id, "plan_id": preview["plan_id"],
            "repaired_calls": applied["repaired_calls"],
            "budget_policy": preview.get("budget_policy", "")}}
        if applied["repaired_calls"]:
            # 回执是在 _prepare 之后补的：刷新内存历史，避免新回合把悬空调用再发给模型。
            try:
                from agent import sessions

                ctx["history"] = sessions.load_messages(conv)
            except Exception as exc:  # noqa: BLE001 - 读不到修复后的历史就不启动回合
                detail = "读取修复后的会话历史失败：" + (str(exc) or type(exc).__name__)
                for item in agent_api._terminal_events(
                        ctx, "resume_history_unavailable", detail, job.turn_id,
                        seq_start=job.count()):
                    job.publish(item)
                agent_runs.finish(job)
                return h._json({"ok": False, "code": "resume_history_unavailable",
                                "error": detail}, 409)
        try:
            agent_api._commit_start(ctx)
        except Exception as exc:  # noqa: BLE001 - 准入后写会话失败：明确 409，父运行仍可续跑
            detail = "无法写入会话：" + (str(exc) or type(exc).__name__)
            for item in agent_api._terminal_events(
                    ctx, "session_write_failed", detail, job.turn_id, seq_start=job.count()):
                job.publish(item)
            agent_runs.finish(job)
            return h._json({"ok": False, "code": "session_write_failed",
                            "error": detail}, 409)
        try:
            agent_runs.launch(job, lambda item: agent_api._run_background_turn(item, ctx))
        except Exception as exc:  # noqa: BLE001 - 线程起不来也要给终止帧与失败占位
            detail = "服务端控制面异常：" + (str(exc) or type(exc).__name__)
            agent_api._record_failed_turn(ctx, detail)
            for item in agent_api._terminal_events(
                    ctx, "agent_internal", detail, job.turn_id, seq_start=job.count()):
                job.publish(item)
            agent_runs.finish(job)
            return h._json({"ok": False, "code": "agent_internal", "error": detail}, 500)
    except Exception as exc:  # noqa: BLE001 - 外层兜底：未启动回合必须归还名额
        detail = "服务端控制面异常：" + (str(exc) or type(exc).__name__)
        agent_api._record_failed_turn(ctx, detail)
        for item in agent_api._terminal_events(
                ctx, "agent_internal", detail, job.turn_id, seq_start=job.count()):
            job.publish(item)
        agent_runs.finish(job)
        return h._json({"ok": False, "code": "agent_internal", "error": detail}, 500)
    return h._json({
        "ok": True, "conv": conv, "turn_id": job.turn_id, "parent_turn_id": turn_id,
        "strategy": preview.get("strategy", ""),
        "plan_id": preview["plan_id"], "remaining": list(preview["remaining"]),
        "repaired_calls": list(applied["repaired_calls"]),
        "budget_policy": preview.get("budget_policy", ""),
        "budget_remaining": dict((preview.get("shared_budget") or {}).get("remaining") or {}),
        "stream": "/api/agent/attach",
    }, 202)


def post_orchestration_abandon(h, path, payload, A):
    del path, A
    data = _data(payload)
    conv, turn_id = _ids(data)
    if not conv or not turn_id:
        return h._error("需要 conv 与 turn_id", 400)
    from agent import orchestration_resume as resume_mod

    try:
        out = resume_mod.abandon(conv, turn_id)
    except resume_mod.ResumeError as exc:
        return h._json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
    return h._json(out)


ROUTES = {
    "/api/orchestration/resume": post_orchestration_resume,
    "/api/orchestration/abandon": post_orchestration_abandon,
}
