# -*- coding: utf-8 -*-
"""组件运行时 API：Node/Python 运行时状态、按需获取与容器运行时探测。

只读状态不下载；获取任务复用组件后台任务表（kind=runtime，component=runtime.<name>）。
进度/取消查询沿用 /api/components/tasks/status 与 /api/components/tasks/cancel。
"""
from __future__ import annotations

from core import component_tasks
from core.component_errors import ComponentError
from core.component_runtime import validate_runtime_name

from .post_p0_assets import (
    _component_error, _component_id, _component_manager, _dict, _opt_text,
)


def post_components_runtimes_status(h, path, payload, A):
    del path, payload, A
    try:
        manager = _component_manager()
        return h._json({
            "ok": True,
            "runtime": manager.runtime_status(),
            "container": manager.container_status(),
        })
    except ComponentError as exc:
        return _component_error(h, exc)


def post_components_runtimes_install(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        raw_name = str(data.get("name") or _component_id(data) or "").strip()
        if raw_name.startswith("runtime."):
            raw_name = raw_name[len("runtime."):]
        name = validate_runtime_name(raw_name)
        manager = _component_manager()
        ver, var, _spec = manager.select_runtime_target(
            name, _opt_text(data.get("version")), _opt_text(data.get("variant")))

        def runner(cancel, progress):
            return manager.install_runtime(name, ver, var, cancel=cancel, progress=progress)

        started = component_tasks.TASKS.start(
            component_id=f"runtime.{name}", kind="runtime", runner=runner,
            version=ver, variant=var, root=manager.root)
    except ComponentError as exc:
        return _component_error(h, exc)
    if not started.get("ok"):
        return h._json({
            "ok": False, "error": started.get("error") or "运行时任务未启动",
            "code": started.get("code") or "component_busy",
            "task": started.get("task"),
        }, 409)
    return h._json({"ok": True, "task": started["task"], "sync": False,
                    "background": True})


def post_components_container_status(h, path, payload, A):
    del path, payload, A
    try:
        manager = _component_manager()
        return h._json({"ok": True, "container": manager.container_status()})
    except ComponentError as exc:
        return _component_error(h, exc)


ROUTES = {
    "/api/components/runtimes/status": post_components_runtimes_status,
    "/api/components/runtimes/install": post_components_runtimes_install,
    "/api/components/container/status": post_components_container_status,
}

__all__ = [
    "ROUTES", "post_components_container_status",
    "post_components_runtimes_install", "post_components_runtimes_status",
]
