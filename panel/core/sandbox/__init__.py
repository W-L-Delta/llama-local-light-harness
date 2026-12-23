# -*- coding: utf-8 -*-
"""沙箱平台适配层（core 统一接口）。

对外只用这几个入口：
- status / set_requested_level / accept_downgrade / normalize_requested
- is_host_tool / run_tool
- reset_probe_cache（测试/重探）
- cleanup_on_startup / cleanup_on_exit（面板启动/退出的平台资源回收）
- cleanup_all（Windows 一次性历史清理；运维/部署显式调用，不自动执行）
"""
from __future__ import annotations

from .contract import (
    HOST_TOOLS, L0, LEVELS, OFF, ProbeResult, RunSpec, SandboxBackend,
    SandboxConsentRequired, SandboxError, SandboxUnavailable, LEVEL_LABELS,
)
from .engine import (
    DEFAULT_LEVEL, DEFAULT_REQUESTED, accept_downgrade, cleanup_all, cleanup_on_exit,
    cleanup_on_startup, is_host_tool, normalize_requested, reset_probe_cache, run_tool,
    set_requested_level, status,
)

__all__ = [
    "DEFAULT_LEVEL", "DEFAULT_REQUESTED",
    "HOST_TOOLS", "L0", "LEVELS", "OFF", "LEVEL_LABELS", "ProbeResult", "RunSpec",
    "SandboxBackend", "SandboxConsentRequired", "SandboxError", "SandboxUnavailable",
    "accept_downgrade", "cleanup_all", "cleanup_on_exit", "cleanup_on_startup",
    "is_host_tool", "normalize_requested", "reset_probe_cache", "run_tool",
    "set_requested_level", "status",
]
