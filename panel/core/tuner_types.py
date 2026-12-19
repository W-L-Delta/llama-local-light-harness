# -*- coding: utf-8 -*-
"""一键精调的常量与异常类型（与算法、进程、入口分离，供各子模块共用）。"""
from __future__ import annotations

PROBES_VERSION = "v2:short200-long55-tools96"
PROBE_NAMES = ("short", "long", "tools")
DEFAULT_MINUTES = 20.0
DEFAULT_MAX_CANDIDATES = 16
DEFAULT_DUEL_ROUNDS = 3
DEFAULT_THRESHOLD_PCT = 4.0
WARMUP_REQUESTS = 2

# 搜索参数在 extra_args 里手写会覆盖模型卡字段（启动器「手写优先」），精调拒绝启动。
_RESERVED_FLAGS = (
    "--n-cpu-moe", "--cpu-moe", "--moe-cache-mib", "--moe-cache-cpu-share",
    "--ubatch-size", "-ub",
)


class TuneError(RuntimeError):
    """精调无法开始/进行（参数或环境不满足）。"""


class TuneBusy(TuneError):
    """已有精调/后台任务在进行。"""
