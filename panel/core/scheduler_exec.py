# -*- coding: utf-8 -*-
"""定时任务的宿主执行器：只执行已登记的固定命令，走与 run_command 同源的沙箱。

由 lead 在 app.py 启动时注入 `scheduler.set_runner(run_scheduled_command)`；
调度线程只传入已登记的原样 command 与 workspace（不接受模型临时参数）。
沙箱未启用/显式 L0 时回落同源 run_command；沙箱启动失败绝不静默回落。
"""
from __future__ import annotations

import re

from core import sandbox, shellguard


def run_scheduled_command(command: str, workspace: str):
    """返回 (exit_code, output_text, ok)；异常也转成可记录的失败结果。"""
    cmd = str(command or "").strip()
    ws = str(workspace or "")
    if not cmd:
        return -1, "空命令，未执行", False
    import tools as local_tools
    from config import parse_conf

    def fallback():
        return local_tools.run("run_command", {"command": cmd}, "full", ws)

    try:
        values = parse_conf()
    except Exception:  # noqa: BLE001 - 读配置失败时仍让沙箱层用默认（默认 L2）兜底
        values = {}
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
