"""兼容 facade：实现已拆到 proc_panel / proc_server / proc_pool，这里原样聚合它们。

保持 ``from core.panelproc import X`` 的既有调用一行都不用改；对外的函数和常量
都从三个实现模块显式 import 回来（不使用 import *）。
"""
from __future__ import annotations

from core.proc_panel import (
    http_json,
    open_browser,
    panel_running,
    pid_alive,
    pid_is_llama_server,
    systemd_scope,
)
from core.proc_pool import (
    POOL_PORT_BASE,
    POOL_PORT_MAX,
    plan_pool_ports,
    pool_cfg,
    pool_instance_cmd,
    pool_instance_info,
    pool_port_map,
    pool_ports_text,
    pool_running,
    port_in_use,
    port_owner_hint,
    stop_instance_cmd,
    stop_pool_instance,
)
from core.proc_server import (
    CACHE_TYPES,
    KA_TTL,
    KEEPALIVE_TASK,
    ROLE_ARG_MAP,
    _keepalive_refresh_async,  # noqa: F401  app.py 从这里取（保活状态定时刷新）
    conf_set_active,
    control_cmd,
    ensure_ps1_bom,
    health,
    keepalive_state,
    keepalive_cached,
    keepalive_state_linux,
    last_eval,
    launcher_cmd,
    loaded_model,
    server_port,
    set_keepalive,
    tail_text,
)

__all__ = [
    "CACHE_TYPES",
    "KA_TTL",
    "KEEPALIVE_TASK",
    "POOL_PORT_BASE",
    "POOL_PORT_MAX",
    "ROLE_ARG_MAP",
    "conf_set_active",
    "control_cmd",
    "ensure_ps1_bom",
    "health",
    "http_json",
    "keepalive_state",
    "keepalive_cached",
    "keepalive_state_linux",
    "last_eval",
    "launcher_cmd",
    "loaded_model",
    "open_browser",
    "panel_running",
    "pid_alive",
    "pid_is_llama_server",
    "plan_pool_ports",
    "pool_cfg",
    "pool_instance_cmd",
    "pool_instance_info",
    "pool_port_map",
    "pool_ports_text",
    "pool_running",
    "port_in_use",
    "port_owner_hint",
    "server_port",
    "set_keepalive",
    "stop_instance_cmd",
    "stop_pool_instance",
    "systemd_scope",
    "tail_text",
]
