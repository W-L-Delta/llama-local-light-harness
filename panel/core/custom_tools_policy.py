# -*- coding: utf-8 -*-
"""自定义工具执行档案与内存配额的共享常量/默认策略（纯函数，无 IO）。

档案（``sandbox_profile``）：

- ``readonly``：工作区只读、私有临时目录可写、禁网；默认用于未声明写入的工具。
- ``workspace``：工作区可写（沿用现有 ``run_python`` 沙箱的级别策略）；作者显式声明
  ``writes`` 或把 ``sandbox_profile`` 设为 ``workspace`` 时才使用。

两种档案都仍按任意代码处理：需要可用的原生沙箱、每次调用询问，不因档案是只读就把
``permission`` 降为 read。内存配额单位 MiB，必须落在有界范围内，缺省即生效。
"""
from __future__ import annotations

from collections.abc import Sequence

SANDBOX_PROFILES = ("readonly", "workspace")
DEFAULT_SANDBOX_PROFILE = "readonly"
DEFAULT_MEMORY_MB = 512
MIN_MEMORY_MB = 128
MAX_MEMORY_MB = 4096


def default_sandbox_profile(write_params: Sequence[str] | None, wants_snapshot: bool) -> str:
    """缺省档案：声明了写入（路径或快照）才给 workspace，否则默认 readonly。"""
    return "workspace" if (write_params or wants_snapshot) else DEFAULT_SANDBOX_PROFILE


__all__ = [
    "DEFAULT_MEMORY_MB", "DEFAULT_SANDBOX_PROFILE", "MAX_MEMORY_MB", "MIN_MEMORY_MB",
    "SANDBOX_PROFILES", "default_sandbox_profile",
]
