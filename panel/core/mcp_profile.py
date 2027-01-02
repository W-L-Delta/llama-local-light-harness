# -*- coding: utf-8 -*-
"""MCP 执行档案策略（设计 §7.2 / §15.5）。

规则：

- 工具所需权限 = ``max(server 档案, 工具更严格标注)``，远端固定 ``full``；
  档案只能抬高，不能靠工具标注或审批把 server 档案降级。
- 本地 stdio 的 ``read`` / ``write`` 必须由真实平台沙箱承载。默认由
  ``core.sandbox.mcp.McpPlatformSandbox`` 提供：平台能力不足时保持
  fail-closed 并说明原因，不静默回落到宿主；只有调用方显式注入且声明
  支持对应档案的适配器才放行。
- 本地 stdio 的 ``full`` 是操作者显式选择的宿主侧运行；TLH 无法限制
  server 内部行为，状态里明确标注 ``host_side=True``。
- 远端 http/sse 固定 ``full`` 且 ``data_leaves_host=True``；sse 使用旧版
  HTTP+SSE 的 endpoint/event 流程，http 同时接受 JSON 与可流式 SSE 响应。

策略判断集中在 ``profile_support``，不在客户端里各自实现。适配器还可实现
可选的长生命周期 ``spawn(plan)``，由客户端用它启动真正受限的 MCP server。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from core.mcp_errors import McpConfigError, McpError, McpProfileError
from core.mcp_refs import base_env, redact_text, resolve_mapping
from core.tool_surface import TOOL_LEVELS, mcp_tool_level

PROFILE_LEVELS = ("read", "write", "full")
PROFILE_RANK = {"read": 1, "write": 2, "full": 3}
LOCAL_TRANSPORTS = ("stdio",)
REMOTE_TRANSPORTS = ("http", "sse")
TRANSPORTS = LOCAL_TRANSPORTS + REMOTE_TRANSPORTS


def is_remote_transport(transport: Any) -> bool:
    return str(transport or "").strip().lower() in REMOTE_TRANSPORTS


def local_remote(transport: Any) -> str:
    return "remote" if is_remote_transport(transport) else "local"


def effective_profile(transport: Any, profile: Any) -> str:
    """远端固定 full；本地按配置（非法值原样返回，由调用方 fail-closed）。"""
    if is_remote_transport(transport):
        return "full"
    return str(profile or "").strip().lower()


def required_level(transport: Any, profile: Any, tool_level: Any = None) -> str:
    """工具所需权限 = max(server 档案, 工具更严格标注)；非法标注返回 off。"""
    base = effective_profile(transport, profile)
    if base not in TOOL_LEVELS:
        return "off"
    annotation = "" if tool_level is None else str(tool_level).strip().lower()
    if not annotation:
        return base
    return mcp_tool_level(base, annotation)


@dataclass(frozen=True)
class McpLaunchPlan:
    """一次本地 server 启动的完整计划；``env`` 里可能有引用解析后的凭据值。"""

    argv: tuple[str, ...]
    cwd: str | None
    env: Mapping[str, str]
    secret_values: tuple[str, ...]
    profile: str
    mode: str                 # host / sandbox
    sandbox: str = ""
    server: str = ""
    workspace_roots: tuple[str, ...] = ()


class McpSandbox(Protocol):
    """真实 MCP 沙箱适配器的最小协议。"""

    name: str

    def supports(self, profile: str) -> bool:
        ...

    def prepare(self, plan: McpLaunchPlan) -> McpLaunchPlan:
        ...

    # 可选：长生命周期启动。实现它的适配器自行完成平台隔离并返回
    # 具备 pid/stdin/stdout/stderr/poll/wait/kill 的进程对象；未实现时
    # 客户端只按 prepare 改写后的 argv 启动（测试注入用，不是生产隔离）。
    def spawn(self, plan: McpLaunchPlan) -> Any:
        ...


def profile_support(transport: Any, profile: Any,
                    sandbox: McpSandbox | None = None) -> dict[str, Any]:
    """当前环境能否承载该传输 + 执行档案；只做策略判断，不启动进程。"""
    transport = str(transport or "").strip().lower()
    profile = str(profile or "").strip().lower()
    remote = is_remote_transport(transport)
    out: dict[str, Any] = {
        "transport": transport,
        "profile": "full" if remote else profile,
        "configured_profile": profile,
        "local_remote": "remote" if remote else "local",
        "is_remote": remote,
        "data_leaves_host": remote,
        "host_side": False,
        "sandboxed": False,
        "allowed": False,
        "mode": "refused",
        "reason": "",
    }
    if transport not in TRANSPORTS:
        out["reason"] = f"未知传输：{transport or '空'}"
        return out
    if profile not in PROFILE_LEVELS:
        out["reason"] = f"执行档案只能是 read/write/full：{profile or '空'}"
        return out
    if remote:
        if profile != "full":
            out["reason"] = "远端 MCP 固定 full 档案，不能配置为 read/write"
            return out
        out.update(allowed=True, mode="remote",
                   reason="远端 MCP 不在本机，TLH 无法沙箱化；固定 full，数据会离开本机")
        return out
    if profile == "full":
        out.update(allowed=True, mode="host", host_side=True,
                   reason="本地 full 为操作者显式选择的宿主侧运行；TLH 无法限制 server 内部行为")
        return out
    # 本地 read/write：只有真实沙箱适配器声明支持时才放行。
    if sandbox is None:
        out["reason"] = (
            f"本地 MCP 的 {profile} 档案需要可用的平台沙箱，但当前没有接入 MCP server "
            "沙箱适配器；已拒绝启动，不会回落到宿主。如确认信任该 server，"
            "可由操作者把执行档案显式改为 full（宿主侧，TLH 无法限制其内部行为）"
        )
        return out
    name = str(getattr(sandbox, "name", "") or "sandbox")
    out["sandbox"] = name
    try:
        supported = bool(sandbox.supports(profile)) if callable(
            getattr(sandbox, "supports", None)) else False
    except Exception as exc:  # noqa: BLE001 - 适配器异常同样按不可用处理
        out["reason"] = (
            f"沙箱适配器 {name} 能力查询失败：{type(exc).__name__}: {exc}；"
            "已拒绝启动，不会回落到宿主")
        return out
    if not supported:
        detail = ""
        reason_fn = getattr(sandbox, "reason", None)
        if callable(reason_fn):
            try:
                detail = str(reason_fn(profile) or "").strip()
            except Exception:  # noqa: BLE001 - 原因查询失败不影响拒绝语义
                detail = ""
        out["reason"] = (
            f"沙箱适配器 {name} 不支持 MCP 的 {profile} 档案"
            + (f"：{detail}" if detail else "")
            + "；已拒绝启动，不会回落到宿主"
        )
        return out
    out.update(allowed=True, mode="sandbox", sandboxed=True, sandbox=name,
               reason="由沙箱适配器承载")
    return out


def require_profile(transport: Any, profile: Any,
                    sandbox: McpSandbox | None = None) -> dict[str, Any]:
    support = profile_support(transport, profile, sandbox)
    if not support["allowed"]:
        raise McpProfileError(support["reason"], details=support)
    return support


def build_launch_plan(config: Mapping[str, Any], *,
                      sandbox: McpSandbox | None = None,
                      environ: Mapping[str, str] | None = None,
                      secret_lookup: Callable[[str], str | None] | None = None,
                      ) -> McpLaunchPlan:
    """解析引用并校验档案，生成 stdio 启动计划；不启动进程。"""
    transport = str(config.get("transport") or "").strip().lower()
    if transport != "stdio":
        raise McpConfigError("只有 stdio server 能生成本地启动计划")
    profile = str(config.get("profile") or "").strip().lower()
    support = require_profile(transport, profile, sandbox)
    resolved_env, secrets = resolve_mapping(
        config.get("env"), environ=environ, secret_lookup=secret_lookup, where="env")
    env = base_env(environ)
    env.update(resolved_env)
    roots = [str(x) for x in (config.get("workspace_roots") or ()) if str(x)]
    command = str(config.get("command") or "")
    args = tuple(str(a) for a in (config.get("args") or ()))
    plan = McpLaunchPlan(
        argv=(command, *args),
        cwd=roots[0] if roots else None,
        env=env,
        secret_values=secrets,
        profile=profile,
        mode=support["mode"],
        sandbox=str(support.get("sandbox") or ""),
        server=str(config.get("id") or ""),
        workspace_roots=tuple(roots),
    )
    if support["mode"] == "sandbox":
        try:
            prepared = sandbox.prepare(plan)  # type: ignore[union-attr]
        except McpError:
            raise
        except Exception as exc:  # noqa: BLE001 - 适配器准备失败同样 fail-closed
            detail = redact_text(f"{type(exc).__name__}: {exc}", plan.secret_values)
            raise McpProfileError(
                f"沙箱适配器 {support.get('sandbox') or 'sandbox'} 无法准备启动计划："
                f"{detail}；已拒绝启动，不会回落到宿主") from exc
        if not isinstance(prepared, McpLaunchPlan) or prepared.mode != "sandbox":
            raise McpProfileError("沙箱适配器返回了非法启动计划；拒绝启动")
        if prepared.profile != plan.profile:
            raise McpProfileError("沙箱适配器不能修改执行档案；拒绝启动")
        plan = prepared
    return plan


def build_http_headers(config: Mapping[str, Any], *,
                       environ: Mapping[str, str] | None = None,
                       secret_lookup: Callable[[str], str | None] | None = None,
                       ) -> tuple[dict[str, str], tuple[str, ...]]:
    """解析 HTTP 请求头引用；返回 (头, 需要脱敏的值)。"""
    return resolve_mapping(
        config.get("headers"), environ=environ, secret_lookup=secret_lookup,
        where="headers")
