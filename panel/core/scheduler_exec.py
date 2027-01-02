# -*- coding: utf-8 -*-
"""定时任务的宿主执行器：只执行已登记的固定命令，走与 run_command 同源的沙箱。

由 lead 在 app.py 启动时注入 `scheduler.set_runner(run_scheduled_command)`；
调度线程只传入已登记的原样 command 与 workspace（不接受模型临时参数）。
执行前按当前 [shell] allow_commands/allow_cwd 复核白名单（审计 P2-1）：add 时通过并
已登记的任务在配置收紧后也会被拒——写 schedule-refused 审计、不调用沙箱/宿主执行器；
白名单留空时行为不变。沙箱未启用/显式 L0 时回落同源 run_command；启动失败绝不静默回落。
执行期间持有 background 池租约；获取超时/执行失败都由 finally 释放，绝不占用已运行任务。
"""
from __future__ import annotations

import re
import uuid

from core import sandbox, shellguard


def check_shell_policy(command: str, workspace: str) -> dict | None:
    """按当前 [shell] allow_commands / allow_cwd 检查命令；拒绝时返回原因 dict。

    与 ctl.exec_tool 的 run_command 同源：每次调用都重新读配置（收紧后存量任务也被拦），
    allow_cwd 为空时兼容旧键 allow_dirs，两项都留空 = 不限制。读配置失败时 fail closed
    （返回 policy-unreadable），不把「读不出来」当成「没有白名单」。
    """
    from config import cfg_get, parse_conf
    try:
        values = parse_conf()
        allow_programs = shellguard.parse_allow(cfg_get(values, "shell", "allow_commands", ""))
        allow_cwds = (shellguard.parse_allow(cfg_get(values, "shell", "allow_cwd", ""))
                      or shellguard.parse_allow(cfg_get(values, "shell", "allow_dirs", "")))
    except Exception as exc:  # noqa: BLE001 - 无法确认白名单时拒绝，而不是放行
        return {"reason": "policy-unreadable",
                "error": f"读取 [shell] 白名单配置失败，无法确认是否允许：{type(exc).__name__}: {exc}",
                "hint": "检查 llama.conf 是否可读且 [shell] 配置合法后重试；恢复前不会放行"}
    return shellguard.check_policy(command, workspace, allow_programs, allow_cwds)


def run_scheduled_command(command: str, workspace: str):
    """返回 (exit_code, output_text, ok)；异常也转成可记录的失败结果。

    执行前复核白名单：拒绝时写 ``schedule-refused`` 审计并返回 (-1, 原因, False)，
    绝不调用沙箱/宿主执行器。被拒仍算一次 runner 失败尝试（调度器据此 runs+1 并推进
    next_run_at，与 runner 失败契约一致），不会每个 tick 重复刷审计。
    """
    cmd = str(command or "").strip()
    ws = str(workspace or "")
    if not cmd:
        return -1, "空命令，未执行", False
    blocked = check_shell_policy(cmd, ws)
    if blocked:
        err = "未执行：" + str(blocked.get("error") or "定时命令被 [shell] 白名单拒绝")
        hint = str(blocked.get("hint") or "")
        try:
            shellguard.audit({"event": "schedule-refused", "tool": "schedule",
                              "reason": blocked.get("reason"), "workspace": ws,
                              "command": cmd[:2000], "error": err[:500]})
        except Exception:  # noqa: BLE001 - 拒绝已成立；审计失败不改变「不执行」
            pass
        return -1, (f"{err}；{hint}" if hint else err), False
    import tools as local_tools
    from config import parse_conf

    def fallback():
        return local_tools.run("run_command", {"command": cmd}, "full", ws)

    try:
        values = parse_conf()
    except Exception:  # noqa: BLE001 - 读配置失败时仍让沙箱层用默认（默认 L2）兜底
        values = {}
    from core import resource_estimates, resource_runtime
    plan = resource_estimates.estimate_background_job(
        cmd, log_limit_bytes=resource_estimates.SCHEDULER_LOG_CAP_BYTES)
    try:
        handle = resource_runtime.acquire_operation(
            "schedule", pool="background", owner="background",
            request_id="schedule-" + uuid.uuid4().hex[:16],
            timeout_ms=resource_runtime.OPERATION_TIMEOUT_MS, track_wait=False,
            ram_bytes=plan["ram_bytes"], disk_bytes=plan["disk_bytes"])
    except Exception as exc:  # noqa: BLE001
        err = f"资源准入未通过，定时命令未执行：{exc}"
        try:
            shellguard.audit({"event": "schedule-error", "command": cmd[:2000], "workspace": ws,
                              "error": err[:500]})
        except Exception:  # noqa: BLE001 - 审计失败不改变未执行事实
            pass
        return -1, err, False
    try:
        resource_runtime.hold_bucket("background")
        started = shellguard.audit({"event": "schedule-start", "command": cmd[:2000], "workspace": ws})
        if not started.get("ok"):
            return -1, "审计日志不可写，定时命令未执行（shell/exec 必须有审计）", False
        result = None
        try:
            if sandbox.is_host_tool("run_command"):
                result = sandbox.run_tool("run_command", {"command": cmd}, ws, "full",
                                          fallback=fallback, values=values)
            else:
                result = fallback()
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            shellguard.audit({"event": "schedule-error", "command": cmd[:2000], "workspace": ws,
                              "error": err[:500]})
            return -1, err, False
        if not isinstance(result, dict):
            result = {"ok": False, "output": "工具返回了非法结果"}
        out = str(result.get("output") or result.get("error") or "")
        ok = bool(result.get("ok"))
        m = re.search(r"exit=(-?\d+)", out)
        code = int(m.group(1)) if m else (-1 if not ok else 0)
        try:
            shellguard.audit({"event": "schedule-run", "command": cmd[:2000], "exit": code,
                              "ok": ok and code == 0, "workspace": ws})
        except Exception:  # noqa: BLE001 - 审计失败不应丢失运行结果
            pass
        return code, out, bool(ok and code == 0)
    finally:
        resource_runtime.release_bucket("background")
        handle.release()
