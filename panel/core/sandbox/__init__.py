# -*- coding: utf-8 -*-
"""沙箱平台适配层（core 统一接口）。

对外只用这几个入口：
- status / set_requested_level / accept_downgrade
- is_host_tool / run_tool
- reset_probe_cache（测试/重探）
"""
from __future__ import annotations

from .contract import (
    HOST_TOOLS, L0, LEVELS, OFF, ProbeResult, RunSpec, SandboxBackend,
    SandboxConsentRequired, SandboxError, SandboxUnavailable, LEVEL_LABELS,
)
from .engine import (
    accept_downgrade, is_host_tool, reset_probe_cache, run_tool, set_requested_level,
    status,
)

__all__ = [
    "HOST_TOOLS", "L0", "LEVELS", "OFF", "LEVEL_LABELS", "ProbeResult", "RunSpec",
    "SandboxBackend", "SandboxConsentRequired", "SandboxError", "SandboxUnavailable",
    "accept_downgrade", "is_host_tool", "reset_probe_cache", "run_tool",
    "set_requested_level", "status",
]
