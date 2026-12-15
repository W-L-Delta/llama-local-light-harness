# -*- coding: utf-8 -*-
"""平台选择：唯一按平台选 adapter 的地方。

core 的级别/降级/风险确认逻辑不在这里，也不在 adapter 里；这里只返回实现。
"""
from __future__ import annotations

import sys

from .contract import ProbeResult, SandboxBackend, SandboxError, RunSpec


class UnsupportedBackend:
    name = "unsupported"

    def probe(self) -> ProbeResult:
        return ProbeResult(
            backend=self.name,
            features={"fs_isolation": False, "net_isolation": False,
                      "privilege_hardening": False},
            reasons={k: "当前平台没有 TLH 原生沙箱适配器" for k in
                     ("fs_isolation", "net_isolation", "privilege_hardening")},
        )

    def run(self, spec: RunSpec) -> dict:
        raise SandboxError("当前平台没有沙箱适配器，不能执行受限工具")


def get_backend() -> SandboxBackend:
    if sys.platform == "win32":
        from .win import WindowsBackend
        return WindowsBackend()
    if sys.platform.startswith("linux"):
        from .linux import LinuxBackend
        return LinuxBackend()
    return UnsupportedBackend()
