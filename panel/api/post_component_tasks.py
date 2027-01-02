# -*- coding: utf-8 -*-
"""组件安装/更新后台任务 HTTP 路由：启动、进度查询与取消。

安装/更新在独立后台线程执行，HTTP 立即返回 taskId；进度由内核下载器逐块上报到
进程内任务表，并随阶段变化写 ``<组件根>/.tasks/`` 侧车。取消只设置取消事件，
内核负责删除 .part/元数据并释放资源租约。测试注入点沿用 post_p0_assets 的
``COMPONENT_ROOT`` / ``COMPONENT_INDEX`` 与 post_update_support 的 ``UPDATE_*``。
"""
from __future__ import annotations

from core import component_tasks
from core.component_errors import ComponentError, ComponentSpecError
from core.component_model import validate_component_id

from . import post_update_support as S
from .post_p0_assets import (
    _component_error, _component_id, _component_manager, _dict, _opt_text,
)
from .post_update_assistant import resolve_stage_target


def _task_target(data):
    kind = str(data.get("kind") or "install").strip().lower()
    version = _opt_text(data.get("version"))
    variant = _opt_text(data.get("variant"))
    if kind == "install":
        cid = validate_component_id(_component_id(data))
        manager = _component_manager()
        ver = manager._select_version(cid, version)
        var = manager._select_variant(cid, ver, variant)
        manager.index.variant(cid, ver, var)

        def runner(cancel, progress):
            return manager.install(cid, ver, var, cancel=cancel,
                                   progress=progress).as_dict()

        return cid, kind, ver, var, manager.root, runner
    if kind == "update":
        cid = validate_component_id(_component_id(data) or S.TLH_COMPONENT_ID)
        assistant = S._assistant()
        if S._index_spec(assistant) is None:
            raise S._fail("tlh_not_in_index", "组件索引中没有 TLH 条目；无法暂存更新")

        def runner(cancel, progress):
            with S._api_lock(assistant):
                target_version, target_variant = resolve_stage_target(
                    assistant, version, variant)
                if not target_version or not target_variant:
                    raise S._fail("no_staged_update", "没有可暂存的更新")
                return assistant.stage(target_version, target_variant, cancel=cancel,
                                       progress=progress)

        return cid, kind, version or "", variant or "", assistant.root, runner
    raise ComponentSpecError(f"未知任务类型：{kind}（只支持 install / update）")


def post_component_tasks_start(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        cid, kind, version, variant, root, runner = _task_target(data)
        started = component_tasks.TASKS.start(
            component_id=cid, kind=kind, runner=runner, version=version,
            variant=variant, root=root)
    except ComponentError as exc:
        return _component_error(h, exc)
    if not started.get("ok"):
        body = {"ok": False, "error": started.get("error") or "组件任务未启动",
                "code": started.get("code") or "component_busy",
                "task": started.get("task")}
        return h._json(body, 409)
    return h._json({"ok": True, "task": started["task"], "sync": False,
                    "background": True})


def _root_for(kind):
    if kind == "update":
        return S._assistant().root
    return _component_manager().root


def post_component_tasks_status(h, path, payload, A):
    del path, A
    data = _dict(payload)
    task_id = _opt_text(data.get("taskId"))
    cid = _component_id(data) or None
    kind = str(data.get("kind") or "").strip().lower() or None
    task = component_tasks.TASKS.get(task_id=task_id, component_id=cid, kind=kind)
    if task is None and cid and kind in ("install", "update", "runtime"):
        try:
            task = component_tasks.read_sidecar(_root_for(kind), cid, kind)
        except ComponentError:
            task = None
    return h._json({"ok": True, "task": task,
                    "tasks": component_tasks.TASKS.active()})


def post_component_tasks_cancel(h, path, payload, A):
    del path, A
    data = _dict(payload)
    task = component_tasks.TASKS.cancel(
        task_id=_opt_text(data.get("taskId")),
        component_id=_component_id(data) or None,
        kind=str(data.get("kind") or "").strip().lower() or None)
    if task is None:
        return h._json({"ok": False, "code": "no_active_task",
                        "error": "没有可取消的组件任务"}, 404)
    return h._json({"ok": True, "task": task})


ROUTES = {
    "/api/components/tasks/start": post_component_tasks_start,
    "/api/components/tasks/status": post_component_tasks_status,
    "/api/components/tasks/cancel": post_component_tasks_cancel,
}
