# -*- coding: utf-8 -*-
"""MCP 专用平台沙箱适配器（长生命周期 stdio server）。

与 ``worker.py`` 的一次性 run_tool 不同，MCP server 需要一直保持
stdin/stdout JSON-RPC 连接。因此这里提供 ``spawn(plan)``：平台层直接持有
受隔离的 server 进程（Windows: AppContainer + Job Object；Linux: 先应用
Landlock/seccomp 再 exec），客户端仍按普通进程读写管道。

能力不足时 ``supports`` 为 False 并给出原因，策略层保持 fail-closed。
"""
from __future__ import annotations

import dataclasses
import os
import sys
import threading
from typing import Any

from core.mcp_profile import McpLaunchPlan
from core.workspaceroots import is_filesystem_root

from .contract import SandboxError

PROFILES = ("read", "write")


def _within(child: str, root: str) -> bool:
    try:
        c = os.path.normcase(os.path.realpath(child))
        r = os.path.normcase(os.path.realpath(root))
        return c == r or c.startswith(r + os.sep)
    except (OSError, ValueError):
        return False


class McpPlatformSandbox:
    """``McpSandbox`` 的真实平台实现；首次查询时探测能力并在进程内缓存。"""

    name = "platform_mcp_sandbox"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[bool, str]] = {}

    def _probe(self, profile: Any) -> tuple[bool, str]:
        key = str(profile or "").strip().lower()
        if key not in PROFILES:
            return False, f"MCP 沙箱只承载 read/write，不承载 {key or '空'} 档案"
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        try:
            if sys.platform == "win32":
                from .mcp_win import probe
                ok, reason = probe()
            elif sys.platform.startswith("linux"):
                from .mcp_linux import probe
                ok, reason = probe()
            else:
                ok, reason = False, f"当前平台（{sys.platform}）没有 MCP 沙箱适配器"
        except Exception as exc:  # noqa: BLE001 - 探测异常按能力不可用处理
            ok, reason = False, f"MCP 沙箱能力探测失败：{type(exc).__name__}: {exc}"
        result = (bool(ok), str(reason or ""))
        with self._lock:
            self._cache[key] = result
        return result

    def supports(self, profile: str) -> bool:
        return self._probe(profile)[0]

    def reason(self, profile: str) -> str:
        return self._probe(profile)[1]

    def capabilities(self) -> dict[str, Any]:
        profiles: dict[str, dict[str, Any]] = {}
        for profile in PROFILES:
            ok, reason = self._probe(profile)
            profiles[profile] = {"supported": ok, "reason": "" if ok else reason}
        return {
            "name": self.name,
            "platform": sys.platform,
            "profiles": profiles,
            "mode": "sandbox",
            "long_lived": True,
            "mechanisms": {
                "read": "workspace read-only + private temp + network deny",
                "write": "workspace read/write + private temp + network deny",
            },
        }

    def prepare(self, plan: McpLaunchPlan) -> McpLaunchPlan:
        profile = str(plan.profile or "").strip().lower()
        if profile not in PROFILES:
            raise SandboxError(f"MCP 沙箱不承载执行档案：{profile or '空'}")
        ok, reason = self._probe(profile)
        if not ok:
            raise SandboxError(reason or "MCP 沙箱能力不可用")
        roots: list[str] = []
        raw_roots = plan.workspace_roots or ((plan.cwd,) if plan.cwd else ())
        for raw in raw_roots:
            text = os.path.abspath(str(raw or ""))
            if not str(raw or "").strip() or not os.path.isdir(text):
                raise SandboxError(f"MCP 沙箱工作区根不存在或不是目录：{raw or '空'}")
            if is_filesystem_root(text):
                raise SandboxError(f"MCP 沙箱工作区根不能是盘符根/文件系统根：{text}")
            if text not in roots:
                roots.append(text)
        if not roots:
            raise SandboxError(
                "MCP 沙箱需要至少一个已存在的 workspace_roots；拒绝以整个宿主为范围")
        cwd = os.path.abspath(plan.cwd) if plan.cwd else roots[0]
        if not os.path.isdir(cwd) or not any(_within(cwd, root) for root in roots):
            raise SandboxError("MCP 沙箱 cwd 必须位于 workspace_roots 之内")
        return dataclasses.replace(
            plan, cwd=cwd, workspace_roots=tuple(roots), mode="sandbox", sandbox=self.name)

    def spawn(self, plan: McpLaunchPlan) -> Any:
        if plan.mode != "sandbox" or plan.sandbox != self.name:
            raise SandboxError("MCP 沙箱启动计划未经过 prepare；拒绝启动")
        prepared = self.prepare(plan)
        if sys.platform == "win32":
            from .mcp_win import spawn
        elif sys.platform.startswith("linux"):
            from .mcp_linux import spawn
        else:
            raise SandboxError(f"当前平台（{sys.platform}）没有 MCP 沙箱适配器")
        return spawn(prepared)


def create_mcp_sandbox() -> McpPlatformSandbox:
    """构造真实平台适配器；构造本身不探测、不启动进程。"""
    return McpPlatformSandbox()


__all__ = ["McpPlatformSandbox", "PROFILES", "create_mcp_sandbox"]
