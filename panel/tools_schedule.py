# -*- coding: utf-8 -*-
"""schedule 工具：登记 / 查看 / 暂停 / 恢复 / 删除定时固定命令。

分工：
* 本模块只做参数校验与文本格式化，不执行任何命令，也没有 run_now；
* 真正的持久化、到期执行与 daemon 线程在 ``core.scheduler``；
* add 的审批由 ctl/approval 强制（每次 add 都问操作者）；执行阶段由 daemon 按登记的原样
  command 调用宿主注入的沙箱执行器，不再弹审批，也没有修改 command 的入口——
  要改命令只能 remove 后重新 add（会重新审批）。
* ``_conv`` 由面板注入（模型不能伪造）：所有 action 都只作用于本会话 + 本工作区的任务。
"""
from __future__ import annotations

import time

from core import scheduler
from tools_catalog import LEVELS, level_of
from tools_common import _err

_TOOL = "schedule"
_ACTIONS = ("add", "list", "remove", "pause", "resume")


# --------------------------------------------------------------------------
# 文本辅助
# --------------------------------------------------------------------------
def _fail_from(res: dict) -> dict:
    return _err(_TOOL, str(res.get("error") or "schedule 操作失败"), str(res.get("hint") or ""))


def _fmt_ts(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (OSError, OverflowError, ValueError, TypeError):
        return "?"


def _fmt_when(ts, now) -> str:
    try:
        left = float(ts) - float(now)
    except (TypeError, ValueError):
        return "?"
    if left <= 0:
        return f"{_fmt_ts(ts)}（已到期）"
    if left < 60:
        span = f"约 {max(1, int(left + 0.999))} 秒后"
    elif left < 3600:
        span = f"约 {max(1, int(left // 60))} 分钟后"
    elif left < 86400:
        span = f"约 {left / 3600:.1f} 小时后"
    else:
        span = f"约 {left / 86400:.1f} 天后"
    return f"{_fmt_ts(ts)}（{span}）"


def _one_line(text, limit: int = 120) -> str:
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    return flat[: max(1, limit - 1)] + "…"


def _status_text(job: dict) -> str:
    runs = int(job.get("runs") or 0)
    max_runs = int(job.get("max_runs") or 0)
    if max_runs > 0 and runs >= max_runs:
        return "已完成"
    if job.get("paused"):
        return "已暂停"
    if job.get("running"):
        return "执行中"
    return "等待调度"


def _last_text(job: dict) -> str:
    last_ok = job.get("last_ok")
    if last_ok is None:
        return "尚未执行"
    exit_code = job.get("last_exit")
    ms = job.get("last_duration_ms")
    detail = f"exit={exit_code}" if exit_code is not None else "未执行"
    if last_ok:
        return f"成功（{detail}，{ms}ms）" if ms is not None else f"成功（{detail}）"
    return f"失败（{detail}，{ms}ms）" if ms is not None else f"失败（{detail}）"


def _describe_job(job: dict, now: float) -> str:
    runs = int(job.get("runs") or 0)
    max_runs = int(job.get("max_runs") or 0)
    runs_text = f"{runs}/{max_runs}" if max_runs else f"{runs}/不限"
    status = _status_text(job)
    if status == "已完成":
        when = "无（已达最大次数）"
    elif status == "已暂停":
        when = "暂停中（resume 后重新计时）"
    elif status == "执行中":
        when = "执行中（本轮结束后更新）"
    else:
        when = _fmt_when(job.get("next_run_at"), now)
    lines = [
        f"- id: {job.get('id')} | name: {job.get('name')} | 每 {job.get('interval_sec')} 秒"
        f" | 状态: {status} | 已执行: {runs_text} | 下次: {when} | 上次: {_last_text(job)}",
        f"  command: {_one_line(job.get('command'), 100)}",
    ]
    if job.get("last_ok") is False and job.get("last_tail"):
        lines.append(f"  上次输出: {_one_line(job.get('last_tail'), 200)}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 各 action
# --------------------------------------------------------------------------
def _add(args: dict, conv: str, workspace: str) -> str | dict:
    cwd = args.get("cwd")
    if cwd not in (None, ""):
        return _err(_TOOL, "schedule 不支持 cwd：定时任务固定在登记时的工作区根目录执行",
                    "去掉 cwd；需要子目录就在 command 里写相对/绝对路径，或把逻辑写进工作区脚本")
    res = scheduler.add_job(
        conv, workspace, args.get("command"),
        interval_sec=args.get("interval_sec"),
        max_runs=args.get("max_runs", 0),
        name=args.get("name"),
    )
    if not res.get("ok"):
        return _fail_from(res)
    job = res["job"]
    now = time.time()
    max_runs = int(job.get("max_runs") or 0)
    lines = [
        "已登记定时任务（命令固定：到点由宿主自动执行，不再询问，也不能再改命令）：",
        f"id: {job['id']}",
        f"name: {job['name']}",
        f"command: {job['command']}",
        f"interval: 每 {job['interval_sec']} 秒",
        f"max_runs: {max_runs}" + ("（不限次数）" if max_runs == 0 else f"（最多执行 {max_runs} 次）"),
        f"first_run: {_fmt_when(job.get('next_run_at'), now)}（不会立即执行）",
    ]
    for note in res.get("notes") or []:
        lines.append(f"注意: {note}")
    lines.append("要修改命令：先 action=remove 删除，再 action=add 重新登记（会重新审批）。")
    return "\n".join(lines)


def _list(conv: str, workspace: str) -> str:
    jobs = scheduler.list_jobs(conv, workspace)
    now = time.time()
    if not jobs:
        return ("本会话在当前工作区没有定时任务。\n"
                "提示：action=add 登记固定命令（需操作者批准），必填 command 与 interval_sec（30–86400 秒）；"
                "登记后不会立即执行，首次执行在 interval_sec 秒后。")
    counts = scheduler.job_counts()
    mine = counts.get("by_conv", {}).get(conv, 0)
    total = counts.get("total", 0)
    head = (f"本会话在当前工作区有 {len(jobs)} 个定时任务"
            f"（本会话总计 {mine}/{scheduler.MAX_JOBS_PER_CONV}，"
            f"全局 {total}/{scheduler.MAX_JOBS_TOTAL}）：")
    return head + "\n" + "\n".join(_describe_job(job, now) for job in jobs)


def _remove(args: dict, conv: str, workspace: str) -> str | dict:
    res = scheduler.remove_job(args.get("id"), conv, workspace)
    if not res.get("ok"):
        return _fail_from(res)
    job = res["job"]
    text = f"已删除定时任务 id: {job['id']}（{job['name']}）。"
    if job.get("running"):
        text += "\n注意：删除时该任务正在执行，命令可能仍在运行；之后的输出/结果不再记录。"
    return text


def _pause(args: dict, conv: str, workspace: str) -> str | dict:
    res = scheduler.pause_job(args.get("id"), conv, workspace)
    if not res.get("ok"):
        return _fail_from(res)
    job = res["job"]
    if res.get("changed"):
        return (f"已暂停定时任务 id: {job['id']}（{job['name']}）；暂停期间到点不会执行，"
                "恢复用 action=resume（从恢复时刻重新计时）。")
    return f"定时任务 id: {job['id']}（{job['name']}）本来就是暂停状态。"


def _resume(args: dict, conv: str, workspace: str, now: float) -> str | dict:
    res = scheduler.resume_job(args.get("id"), conv, workspace, now=now)
    if not res.get("ok"):
        return _fail_from(res)
    job = res["job"]
    when = _fmt_when(job.get("next_run_at"), now)
    if res.get("changed"):
        return (f"已恢复定时任务 id: {job['id']}（{job['name']}）；"
                f"从恢复时刻重新计时，下次执行: {when}")
    return f"定时任务 id: {job['id']}（{job['name']}）本来就在调度中（无需恢复）；下次执行: {when}"


# --------------------------------------------------------------------------
# handler
# --------------------------------------------------------------------------
def _tool_schedule(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """schedule 工具 handler：action ∈ add|list|remove|pause|resume；不执行任何命令。"""
    del web_ok
    if level_of(level) < LEVELS["full"]:
        return _err(_TOOL, f"权限不足：schedule 需要 full 级别，当前 {level}",
                    "请操作者把控制台的工具权限调到「full」或更高")
    if not isinstance(args, dict):
        args = {}
    action = str(args.get("action") or "").strip().lower()
    if action not in _ACTIONS:
        return _err(_TOOL, "action 必须是 add / list / remove / pause / resume 之一",
                    "add 需 command + interval_sec；list 查看；remove/pause/resume 需 id")
    conv = str(args.get("_conv") or "").strip()
    if not conv:
        return _err(_TOOL, "缺少会话 id（_conv）：schedule 只能通过对话/面板调用",
                    "不要手动传 conv；会话 id 由面板注入")
    ws = str(workspace or "").strip()
    if not ws:
        return _err(_TOOL, "缺少工作区路径", "由面板传入当前工作区")
    if action == "add":
        return _add(args, conv, ws)
    if action == "list":
        return _list(conv, ws)
    if action == "remove":
        return _remove(args, conv, ws)
    if action == "pause":
        return _pause(args, conv, ws)
    return _resume(args, conv, ws, time.time())
