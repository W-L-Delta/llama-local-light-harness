# -*- coding: utf-8 -*-
"""沙箱平台适配层：跨平台契约。

这里只放**与平台无关**的类型、级别与能力名；Windows/Linux 的差异在 adapter 里。
core 只通过这份契约调用 adapter，不在业务里写 os.name / sys.platform 分支。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence

OFF = "off"
L0 = "L0"
# 每次沙箱调用在工作区内创建的私有 TEMP/HOME 目录前缀。它是实现细节，不算工作区内容：
# 文件工具/目录清单必须隐藏它，否则模型会把正在运行的临时目录当成真实工作区内容。
SANDBOX_TMP_PREFIX = ".tlh-sandbox-"
LEVELS = ("L1", "L2", "L3")
# 执行档案：workspace 是现有触宿主机工具的默认行为；readonly 额外要求工作区只读、
# 私有临时目录可写、禁网与内存配额（由平台 adapter 原生落实，不支持时 fail-closed）。
PROFILES = ("workspace", "readonly")

# 隔离强度：每一级都是最低保证；平台原生机制顺带更严没问题。
LEVEL_REQUIRES: dict[str, tuple[str, ...]] = {
    "L1": ("fs_isolation",),
    "L2": ("fs_isolation", "net_isolation"),
    "L3": ("fs_isolation", "net_isolation", "privilege_hardening"),
}

FEATURE_LABELS: dict[str, str] = {
    "fs_isolation": "文件隔离",
    "net_isolation": "网络隔离",
    "privilege_hardening": "权限/系统调用加固",
}

LEVEL_LABELS: dict[str, str] = {
    OFF: "不启用",
    L0: "未隔离",
    "L1": "文件隔离",
    "L2": "文件 + 网络隔离",
    "L3": "严格隔离",
}

HOST_TOOLS: frozenset[str] = frozenset({
    "list_dir", "read_file", "glob", "grep", "write_file", "edit_file",
    "apply_patch", "delete_file", "move_file", "run_command", "run_python",
    "run_tests", "template",
    "run_command_bg",   # 内部：run_in_background 的后台线程用，不暴露给模型
})


class SandboxError(RuntimeError):
    """沙箱不能安全执行 / 平台实现失败。

    一经抛出就**不得**回落到无沙箱执行；调用方只应把错误交给操作者。
    """

    code = "sandbox_error"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.details = dict(details or {})


class SandboxConsentRequired(SandboxError):
    """请求级别高于实际可用级别，还没显式承担风险。"""

    code = "sandbox_consent_required"

    def __init__(self, message: str, status: Mapping[str, Any]):
        super().__init__(message, details={"sandbox": dict(status)})
        self.status = dict(status)


class SandboxUnavailable(SandboxError):
    code = "sandbox_unavailable"


@dataclass(frozen=True)
class ProbeResult:
    backend: str
    features: Mapping[str, bool]
    reasons: Mapping[str, str] = field(default_factory=dict)
    details: Mapping[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "features": {k: bool(v) for k, v in self.features.items()},
            "reasons": dict(self.reasons),
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class RunSpec:
    tool: str
    args: Mapping[str, Any]
    workspace: str
    permission: str          # 工具权限档位（off/read/write/full）；worker 里的 tools.run 要用
    sandbox_level: str       # 实际生效的隔离级别（L1/L2/L3）
    timeout: float = 120.0
    profile: str = "workspace"   # workspace / readonly
    memory_mb: int = 0           # >0 时落为平台内存配额（MiB）；0 表示沿用平台默认


class SandboxBackend(Protocol):
    """平台 adapter 必须实现的统一接口。

    adapter 只负责原生隔离和运行；级别、降级、风险确认、审计都在 core。
    """

    name: str

    def probe(self) -> ProbeResult:
        ...

    def run(self, spec: RunSpec) -> Mapping[str, Any]:
        ...
