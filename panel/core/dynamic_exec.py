# -*- coding: utf-8 -*-
"""动态来源执行门面：我的工具（custom_*）与 MCP（mcp__server__tool）。

只被 ctl.exec_tool 在权限/审批/票据之后调用；不接触审批、不写审计策略、
不修改工具面。MCP 的凭据与 profile 校验由 mcp_runtime 负责。
"""
from __future__ import annotations

from typing import Any, Mapping

from core import source_runtime


def is_dynamic(name: str) -> bool:
    text = str(name or "")
    return text.startswith("custom_") or text.startswith("mcp__")


def confirm_verdict(name: str, verdict: Mapping[str, Any], *, ticket: str,
                    quota_automatic: bool) -> Mapping[str, Any]:
    if is_dynamic(name) and not ticket and not quota_automatic:
        return {**verdict, "needs_confirm": True,
                "reason": "MCP / 自定义工具默认每次调用都需要确认"}
    return verdict


def _custom_result(name: str, result: Mapping[str, Any]) -> dict[str, Any]:
    out = str(result.get("stdout") or "")
    err = str(result.get("stderr") or "")
    artifacts = [str(item) for item in (result.get("artifacts") or []) if str(item)]
    meta = {
        "source": "custom", "origin": "user", "tool": str(result.get("tool") or name),
        "permission": "full", "exit_code": result.get("exit_code"),
        "elapsed_ms": result.get("elapsed_ms"), "truncated": bool(result.get("truncated")),
        "audit": result.get("audit"), "artifacts": artifacts, "mutating": True,
        "sandbox_profile": result.get("sandbox_profile"),
        "isolation": result.get("isolation"),
    }
    if isinstance(result.get("snapshot"), Mapping):
        meta["snapshot"] = dict(result["snapshot"])
    if result.get("ok"):
        text = out
        if err:
            text = (text + "\n" if text else "") + "[stderr]\n" + err
        if artifacts:
            text = (text + "\n" if text else "") + "\n".join(
                f"[产物] {item}" for item in artifacts)
        payload = {"ok": True, "tool": str(result.get("tool") or name),
                   "output": text, "truncated": bool(result.get("truncated")), "meta": meta}
        if isinstance(result.get("changed"), bool):
            payload["changed"] = result["changed"]
        return payload
    error = str(result.get("error") or "自定义工具执行失败")
    if err and err not in error:
        error = error + "；stderr：" + err[:800]
    return {"ok": False, "tool": str(result.get("tool") or name), "error": error,
            "hint": "在「我的工具」里检查源码/参数；运行需要可用沙箱；默认每次调用都要确认",
            "meta": {**meta, "error_code": result.get("error_code")}}


def run(name: str, args: Mapping[str, Any], workspace: str, level: str, *,
        conv: str = "", should_stop: Any = None,
        approval: str | None = None) -> dict[str, Any] | None:
    """执行动态工具；非动态名字返回 None。可预期错误都返回 ok=False dict。"""
    text = str(name or "")
    if text.startswith("custom_"):
        if str(level or "").lower() != "full":
            return {"ok": False, "tool": text,
                    "error": f"权限不足：{text} 需要 full 级别，当前 {level}",
                    "hint": "自定义工具默认按任意代码处理；在卡片/会话权限显式给到 full"}
        from core.custom_tools_exec import run_custom_tool
        try:
            store = source_runtime.custom_store()
            result = run_custom_tool(text, dict(args or {}), workspace,
                                     store=store, should_stop=should_stop, conv=conv)
        except Exception as exc:  # noqa: BLE001 - 执行门面保持结构化结果
            return {"ok": False, "tool": text,
                    "error": f"自定义工具执行失败：{type(exc).__name__}: {exc}",
                    "hint": "检查「我的工具」状态与沙箱配置"}
        return _custom_result(text, result)
    if text.startswith("mcp__"):
        found = source_runtime.find_mcp_tool(text)
        if found is None:
            return {"ok": False, "tool": text,
                    "error": f"MCP 工具不在已发现缓存中：{text}",
                    "hint": "在控制台 MCP 配置中重新发现工具；确认卡片来源为 MCP 且已勾选该工具"}
        server, original, _record = found
        try:
            return source_runtime.mcp_runtime().call_tool(
                server, original, dict(args or {}), permission=level,
                approval=approval)
        except Exception as exc:  # noqa: BLE001 - 运行时应已兜底，这里再保一层
            return {"ok": False, "tool": text,
                    "error": f"MCP 调用失败：{type(exc).__name__}: {exc}",
                    "hint": "检查 MCP server 状态与执行档案"}
    return None


def audit_result(name: str, result: Mapping[str, Any], *, level: str, role: str,
                 workspace: str) -> None:
    from core import shellguard
    meta = result.get("meta") if isinstance(result, Mapping) else {}
    shellguard.audit({"event": "dynamic-tool", "tool": name,
                      "ok": bool(isinstance(result, Mapping) and result.get("ok")),
                      "level": level, "role": role, "workspace": workspace,
                      "meta": {k: meta.get(k) for k in
                               ("source", "server", "tool", "profile", "exit_code",
                                "elapsed_ms", "audit", "sandbox_profile")
                               if k in (meta or {})}})
