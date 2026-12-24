# -*- coding: utf-8 -*-
"""定时固定命令调度器（``schedule`` 工具的后端）。

* 持久化：``panelpaths.DATA_DIR / "scheduler.json"``（每次动态读 DATA_DIR，测试可 patch 或设
  ``LLAMA_PANEL_DATA``）；结构 ``{"v": 1, "jobs": [...]}``。
* 命令固定：``command`` 只在 ``add_job`` 登记，``run_due`` 只把原样字符串交给 runner；
  没有改命令的接口（改命令只能 remove 后重新 add -> 重新审批），执行时不弹审批。
  add 时按当前 [shell] allow_commands/allow_cwd 准入校验；runner 执行前再按当前白名单
  复核（收紧后存量任务也被拒，见 core.scheduler_exec）。两项留空 = 不限制。
* runner 注入：``set_runner(fn)``，``fn(command, workspace) -> (exit_code, output_text, ok)``
  或 dict。默认 ``None``：未接线时只记失败 + 推进 next_run_at，**不会**偷跑宿主 shell，
  也不消耗 runs。lead 接线：app 启动 ``set_runner(沙箱 runner)`` -> ``start_scheduler()``，
  退出 ``stop_scheduler()``；建议 runner 经 ``core.sandbox.run_tool("run_command", ...)``。
* 线程：``start_scheduler()`` 幂等启动 daemon tick（每 TICK_SECONDS 秒 run_due）；
  ``stop_scheduler()`` 停止；``run_due(now=None)`` 可同步调用（单测直接传 now）。
* 到期：paused=False、running=False、runs < max_runs（0=不限）、next_run_at <= now。
  首次 next_run_at=created_at+interval（add 不立即执行）；每次尝试后 = tick_now+interval；
  max_runs 用完后 next_run_at=None（保留 job 可 list/remove）。resume 从恢复时刻重新计时。
* 并发/异常：模块锁 + 持久化 running 标记保证同 job 不并发（start_scheduler 清残留标记）；
  不同任务顺序执行（慢命令会推迟同 tick 其它任务，生产 runner 应有超时）。runs 只在真正
  调用 runner 时 +1（失败/抛异常也算）；未配 runner / workspace 不存在不消耗 runs。
  任何执行异常只记入该 job 的 last_exit/last_ok/last_tail/history，不杀调度线程。
"""
from __future__ import annotations

import json
import math
import os
import secrets
import threading
import time
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from core import atomicfile, panelpaths, scheduler_exec

SCHEDULER_VERSION = 1
SCHEDULER_FILE_NAME = "scheduler.json"

MIN_INTERVAL_SEC = 30
MAX_INTERVAL_SEC = 86400
MAX_RUNS_LIMIT = 1000
MAX_COMMAND_CHARS = 2000
MAX_NAME_CHARS = 80
NAME_FROM_COMMAND_CHARS = 40

MAX_JOBS_PER_CONV = 10
MAX_JOBS_TOTAL = 20

HISTORY_LIMIT = 5
HISTORY_TAIL_CHARS = 160
TAIL_LIMIT = 1000
TICK_SECONDS = 0.5

_SAVE_HINT = "检查 panel/data 目录写权限与磁盘空间后重试"
_ADD_HINT = "add 必填 command（固定命令原文）与 interval_sec（30–86400 秒）"

_LOCK = threading.RLock()
_RUNNER = None
_THREAD: threading.Thread | None = None
_STOP_EVENT: threading.Event | None = None

def scheduler_file() -> Path:
    """调度文件路径（动态读 panelpaths.DATA_DIR，测试 patch 后立即生效）。"""
    return Path(panelpaths.DATA_DIR) / SCHEDULER_FILE_NAME

def _warn(message: str) -> None:
    try:
        panelpaths.log("WARN scheduler: " + str(message))
    except Exception:  # noqa: BLE001 - 告警本身失败不能影响调度
        pass

def _parse_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None

def _parse_int(value) -> int | None:
    """宽松解析整数：int/float/数字字符串；bool、NaN、inf、空串一律 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            number = _parse_float(text)
            return int(number) if number is not None else None
    return None

def _parse_time(value) -> float:
    if value is None:
        return time.time()
    number = _parse_float(value)
    if number is None:
        raise ValueError("now 必须是有限的 unix 时间戳（秒）")
    return number

def _default_name(command: str) -> str:
    """默认任务名：命令前 40 字（保留原有空格/引号，仅把换行/制表符压成空格）。"""
    text = str(command or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return text.strip()[:NAME_FROM_COMMAND_CHARS] or "定时任务"

def _tail(text) -> str:
    """输出末尾最多 TAIL_LIMIT 字符（last_tail）。"""
    raw = str(text or "")
    return raw if len(raw) <= TAIL_LIMIT else "…" + raw[-(TAIL_LIMIT - 1):]

def _clamp(value: int, low: int, high: int) -> int: return max(low, min(high, value))  # noqa: E704

def _clean_conv(conv) -> str: return str(conv or "").strip()  # noqa: E704

def _ws_store(workspace) -> str:
    text = str(workspace or "").strip()
    return os.path.normpath(os.path.abspath(text)) if text else ""

def _ws_key(workspace) -> str:
    """工作区归属比较键：realpath + normcase（Windows 大小写/斜杠不敏感）。"""
    text = str(workspace or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(os.path.realpath(os.path.abspath(text))))

def _fail(error: str, hint: str = "") -> dict:
    out = {"ok": False, "error": error}
    if hint:
        out["hint"] = hint
    return out

def _not_found() -> dict:
    return _fail("找不到这个定时任务（id 不存在，或不属于当前会话/当前工作区）", "用 action=list 查看本会话在当前工作区下的任务 id")

# ---- 持久化 ----
def _empty_state() -> dict: return {"v": SCHEDULER_VERSION, "jobs": []}  # noqa: E704

def _quarantine(path: Path) -> None:
    """损坏的调度文件先改名留证，避免下次写直接把它覆盖掉。"""
    try:
        if path.exists():
            os.replace(path, path.with_name(f"{path.name}.bad-{int(time.time())}"))
    except OSError:
        pass

def _clean_history(raw) -> list[dict]:
    """history 只保留最近 HISTORY_LIMIT 条 dict 摘要（写入端已裁剪/净化）。"""
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw[-HISTORY_LIMIT:] if isinstance(item, dict)]

def _normalize_job(raw) -> dict | None:
    """把磁盘上的一条记录净化为完整 job；缺关键字段的丢弃。"""
    if not isinstance(raw, dict):
        return None
    jid, conv = str(raw.get("id") or "").strip(), _clean_conv(raw.get("conv"))
    workspace, command = str(raw.get("workspace") or "").strip(), raw.get("command")
    if not jid or not conv or not workspace or not isinstance(command, str) or not command.strip():
        return None
    last_ok = raw.get("last_ok")
    return {
        "id": jid, "conv": conv, "workspace": workspace, "command": command,
        "name": " ".join(str(raw.get("name") or "").split())[:MAX_NAME_CHARS] or _default_name(command),
        "interval_sec": _clamp(_parse_int(raw.get("interval_sec")) or MIN_INTERVAL_SEC, MIN_INTERVAL_SEC, MAX_INTERVAL_SEC),
        "max_runs": _clamp(_parse_int(raw.get("max_runs")) or 0, 0, MAX_RUNS_LIMIT),
        "runs": max(0, _parse_int(raw.get("runs")) or 0),
        "created_at": _parse_float(raw.get("created_at")) or 0.0,
        "next_run_at": _parse_float(raw.get("next_run_at")),
        "paused": bool(raw.get("paused")), "running": bool(raw.get("running")),
        "last_run_at": _parse_float(raw.get("last_run_at")), "last_exit": _parse_int(raw.get("last_exit")),
        "last_ok": last_ok if isinstance(last_ok, bool) else None,
        "last_duration_ms": _parse_int(raw.get("last_duration_ms")),
        "last_tail": str(raw.get("last_tail") or "")[:TAIL_LIMIT],
        "history": _clean_history(raw.get("history")),
    }

def _read_state() -> dict:
    """读调度文件；不存在/损坏/结构错都当空状态（损坏文件另存 .bad 备份）。"""
    path = scheduler_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty_state()
    except OSError as exc:
        _warn(f"读取调度文件失败：{exc}")
        return _empty_state()
    try:
        raw = json.loads(text)
    except ValueError as exc:
        _warn(f"调度文件损坏（{exc}），已忽略并另存备份")
        _quarantine(path)
        return _empty_state()
    if not isinstance(raw, dict) or not isinstance(raw.get("jobs"), list):
        _warn("调度文件结构不合法，已忽略并另存备份")
        _quarantine(path)
        return _empty_state()
    jobs: list[dict] = []
    seen: set[str] = set()
    for item in raw["jobs"]:
        job = _normalize_job(item)
        if job is not None and job["id"] not in seen:
            seen.add(job["id"])
            jobs.append(job)
    return {"v": SCHEDULER_VERSION, "jobs": jobs}

def _save_state(state: dict) -> None:
    state["v"] = SCHEDULER_VERSION
    atomicfile.write_json(scheduler_file(), state)

def _save_or_error(state: dict) -> str:
    try:
        _save_state(state)
        return ""
    except OSError as exc:
        return f"无法保存调度文件（{type(exc).__name__}: {exc}）"

def _copy_job(job: dict) -> dict:
    out = dict(job)
    out["history"] = [dict(h) for h in job.get("history") or []]
    return out

# ---- 查询 / 增删改 ----
def _find_job(jobs: list[dict], job_id, conv: str, workspace) -> dict | None:
    """只在本会话 + 本工作区内找 job；跨会话/跨工作区一律当“找不到”。"""
    jid, key = str(job_id or "").strip(), _ws_key(workspace)
    if not jid or not key:
        return None
    for job in jobs:
        if (str(job.get("id") or "") == jid and str(job.get("conv") or "") == conv
                and _ws_key(job.get("workspace")) == key):
            return job
    return None

def _precheck(conv, job_id) -> tuple[str, str, dict | None]:
    cid = _clean_conv(conv)
    if not cid:
        return "", "", _fail("缺少会话 id，schedule 只能在会话/面板里使用", "不要手动传 conv；会话 id 由面板注入")
    jid = str(job_id or "").strip()
    if not jid:
        return cid, "", _fail("缺少任务 id", "先用 action=list 查看任务 id，再传 id=...")
    return cid, jid, None

def list_jobs(conv, workspace) -> list[dict]:
    """列出本会话在本工作区的任务（副本，按创建时间排序）。"""
    cid, key = _clean_conv(conv), _ws_key(workspace)
    if not cid or not key:
        return []
    with _LOCK:
        found = [j for j in _read_state()["jobs"]
                 if str(j.get("conv") or "") == cid and _ws_key(j.get("workspace")) == key]
    found.sort(key=lambda j: (float(j.get("created_at") or 0.0), str(j.get("id") or "")))
    return [_copy_job(j) for j in found]

def job_counts() -> dict:
    """全局/按会话的 job 数量（给限额提示用，不返回命令内容）。"""
    with _LOCK:
        jobs = _read_state()["jobs"]
    return {"total": len(jobs),
            "by_conv": dict(Counter(str(job.get("conv") or "") for job in jobs))}

def add_job(conv, workspace, command, interval_sec=None, max_runs=0, name=None,
            now=None) -> dict:
    """登记固定命令任务；返回 ``{"ok": True, "job": {...}, "notes": [...]}`` 或错误 dict。

    数值越界会夹紧并在 notes 里说明；command 原样保存（只校验非空/长度/无 NUL）。
    配了 [shell] allow_commands/allow_cwd 时先按当前白名单准入（cwd=任务 workspace 根）。
    """
    cid = _clean_conv(conv)
    if not cid:
        return _fail("缺少会话 id，无法登记定时任务", "schedule 只能在会话里通过面板调用")
    ws_raw = str(workspace or "").strip()
    if not ws_raw or "\x00" in ws_raw:
        return _fail("缺少工作区路径" if not ws_raw else "工作区路径不合法", "由面板传入当前工作区")
    ws = _ws_store(ws_raw)
    if not os.path.isdir(ws):
        return _fail(f"工作区目录不存在或不可访问：{ws}", "确认工作区仍然存在后再登记")
    if not isinstance(command, str) or not command.strip():
        return _fail("command 必须是非空字符串（固定命令原文）", _ADD_HINT)
    if "\x00" in command:
        return _fail("command 不能包含 NUL 字符", "去掉命令里的空字符再试")
    if len(command) > MAX_COMMAND_CHARS:
        return _fail(f"command 太长（{len(command)} 字符，上限 {MAX_COMMAND_CHARS}）",
                     "把长逻辑写进工作区脚本，command 里只调用脚本")
    interval = _parse_int(interval_sec)
    if interval is None:
        return _fail("interval_sec 必填，且必须是 30–86400 之间的整数（秒）", "例如 interval_sec=300 表示每 5 分钟执行一次")
    notes: list[str] = []
    if interval < MIN_INTERVAL_SEC or interval > MAX_INTERVAL_SEC:
        clamped = _clamp(interval, MIN_INTERVAL_SEC, MAX_INTERVAL_SEC)
        notes.append(f"interval_sec={interval} 超出范围，已夹紧为 {clamped} 秒")
        interval = clamped
    raw_max = 0 if max_runs is None or (isinstance(max_runs, str) and not max_runs.strip()) else max_runs
    max_n = _parse_int(raw_max)
    if max_n is None:
        return _fail("max_runs 必须是 0–1000 的整数（0=不限次数）", "省略 max_runs 或传 0 表示不限次数")
    if max_n < 0 or max_n > MAX_RUNS_LIMIT:
        clamped_runs = _clamp(max_n, 0, MAX_RUNS_LIMIT)
        notes.append(f"max_runs={max_n} 超出范围，已夹紧为 {clamped_runs}")
        max_n = clamped_runs
    clean_name = " ".join(str(name or "").split())[:MAX_NAME_CHARS] or _default_name(command)
    when = _parse_time(now)
    blocked = scheduler_exec.check_shell_policy(command, ws)
    if blocked:
        return _fail(f"定时任务未登记：{blocked.get('error') or '不符合 [shell] 白名单'}",
                     blocked.get("hint", ""))
    with _LOCK:
        state = _read_state()
        jobs = state["jobs"]
        if sum(1 for j in jobs if str(j.get("conv") or "") == cid) >= MAX_JOBS_PER_CONV:
            return _fail(f"本会话的定时任务已达上限（{MAX_JOBS_PER_CONV} 个）", "先用 action=list 查看，并 action=remove 删掉不需要的任务后再 add")
        if len(jobs) >= MAX_JOBS_TOTAL:
            return _fail(f"定时任务总数已达上限（{MAX_JOBS_TOTAL} 个）", "先用 action=list 查看本会话任务，并 action=remove 删掉旧任务后再 add")
        existing = {j["id"] for j in jobs}
        job_id = "sch_" + secrets.token_hex(4)
        while job_id in existing:
            job_id = "sch_" + secrets.token_hex(4)
        job = {
            "id": job_id, "name": clean_name, "conv": cid, "workspace": ws, "command": command,
            "interval_sec": interval, "max_runs": max_n, "runs": 0, "created_at": when,
            "next_run_at": when + interval, "paused": False, "running": False,
            "last_run_at": None, "last_exit": None, "last_ok": None, "last_duration_ms": None,
            "last_tail": "", "history": [],
        }
        state["jobs"].append(job)
        err = _save_or_error(state)
        return _fail(err, _SAVE_HINT) if err else {"ok": True, "job": _copy_job(job), "notes": notes}

def _mutate_job(kind: str, job_id, conv, workspace, now=None) -> dict:
    """remove / pause / resume 的共同实现（只在本会话 + 本工作区内）。"""
    cid, jid, bad = _precheck(conv, job_id)
    if bad:
        return bad
    when = _parse_time(now)
    with _LOCK:
        state = _read_state()
        job = _find_job(state["jobs"], jid, cid, workspace)
        if job is None:
            return _not_found()
        if kind == "remove":
            removed = _copy_job(job)
            state["jobs"] = [j for j in state["jobs"] if j.get("id") != removed["id"]]
            err = _save_or_error(state)
            return _fail(err, _SAVE_HINT) if err else {"ok": True, "job": removed}
        if _is_exhausted(job):
            if kind == "pause":
                return _fail("任务已完成（已达 max_runs 最大执行次数），无需暂停", "可 action=remove 删除，或重新 action=add 登记新任务")
            return _fail("任务已完成（已达 max_runs 最大执行次数），不能恢复", "可 action=remove 删除；要再跑请重新 action=add（重新审批）")
        if kind == "pause":
            changed = not job.get("paused")
            job["paused"] = True
        else:
            changed = bool(job.get("paused")) or job.get("next_run_at") is None
            if changed:
                job["paused"] = False
                job["next_run_at"] = when + int(job.get("interval_sec") or MIN_INTERVAL_SEC)
        if changed:
            err = _save_or_error(state)
            if err:
                return _fail(err, _SAVE_HINT)
        return {"ok": True, "job": _copy_job(job), "changed": changed}

def remove_job(job_id, conv, workspace) -> dict:
    """删除本会话本工作区的任务；正在执行的任务结果之后不再记录。"""
    return _mutate_job("remove", job_id, conv, workspace)

def pause_job(job_id, conv, workspace) -> dict:
    """暂停本会话本工作区的任务（幂等）；已完成的任务不能暂停。"""
    return _mutate_job("pause", job_id, conv, workspace)

def resume_job(job_id, conv, workspace, now=None) -> dict:
    """恢复本会话本工作区的任务；从恢复时刻重新计时，不补跑暂停期间错过的次数。"""
    return _mutate_job("resume", job_id, conv, workspace, now=now)

# ---- 执行器 / 到期执行 ----
def set_runner(fn=None):
    """注入执行器 ``fn(command, workspace) -> (exit_code, output_text, ok) | dict``，返回旧值。

    ``fn=None`` 表示清空；默认不是宿主 shell——没接线时 run_due 只记录“未配置执行器”，不执行命令。
    """
    if fn is not None and not callable(fn):
        raise TypeError("runner 必须是可调用对象：fn(command, workspace) -> (exit_code, output_text, ok) 或 dict")
    global _RUNNER
    with _LOCK:
        old, _RUNNER = _RUNNER, fn
    return old

def get_runner(): return _RUNNER  # noqa: E704

def _is_exhausted(job: dict) -> bool:
    max_runs = int(job.get("max_runs") or 0)
    return max_runs > 0 and int(job.get("runs") or 0) >= max_runs

def _is_due(job: dict, tick: float) -> bool:
    if job.get("paused") or job.get("running") or _is_exhausted(job):
        return False
    nxt = job.get("next_run_at")
    if not isinstance(nxt, (int, float)) or isinstance(nxt, bool) or not math.isfinite(float(nxt)):
        return False
    return float(nxt) <= tick

def _elapsed_ms(started: float) -> int: return max(0, int((time.monotonic() - started) * 1000))  # noqa: E704

def _runner_result(result) -> tuple[int | None, str, bool]:
    """把 runner 的三元组 / dict 返回统一成 ``(exit_code, output_text, ok)``。"""
    if isinstance(result, Mapping):
        exit_code = next((_parse_int(result[k]) for k in ("exit_code", "exit", "returncode", "code")
                          if result.get(k) is not None), None)
        raw = next((result[k] for k in ("output", "output_text", "tail", "text", "stdout")
                    if result.get(k) is not None), "")
        output = raw if isinstance(raw, str) else ("" if raw is None else str(raw))
        if not output and isinstance(result.get("error"), str):
            output = result["error"]
        ok = result.get("ok")
        return exit_code, output, bool(ok) if ok is not None else exit_code == 0
    if isinstance(result, (tuple, list)):
        exit_code = _parse_int(result[0]) if result else None
        output = "" if len(result) < 2 or result[1] is None else str(result[1])
        if len(result) >= 3:
            return exit_code, output, bool(result[2])
        return exit_code, output, exit_code == 0
    if result is None:
        return None, "", False
    if isinstance(result, str):
        return 0, result, True
    return 0, str(result), True

def _execute_job(snap: dict, runner) -> dict:
    """调用 runner；不抛异常，返回 ``{exit, output, ok, counted, duration_ms}``。"""
    ws = str(snap.get("workspace") or "")
    if not ws or not os.path.isdir(ws):
        return {"exit": None, "output": f"工作区目录不存在，未执行：{ws}", "ok": False,
                "counted": False, "duration_ms": 0}
    if runner is None:
        return {"exit": None, "ok": False, "counted": False, "duration_ms": 0,
                "output": "未配置执行器（scheduler.set_runner 未接线），未执行；需要宿主注入沙箱执行器"}
    started = time.monotonic()
    try:
        raw = runner(str(snap.get("command") or ""), ws)
    except Exception as exc:  # noqa: BLE001 - runner 异常只记录，不能拖垮调度线程
        return {"exit": None, "output": f"执行器异常：{type(exc).__name__}: {exc}",
                "ok": False, "counted": True, "duration_ms": _elapsed_ms(started)}
    duration_ms = _elapsed_ms(started)
    try:
        exit_code, output, ok = _runner_result(raw)
    except Exception as exc:  # noqa: BLE001
        return {"exit": None, "output": f"执行器返回值无法解析：{type(exc).__name__}: {exc}",
                "ok": False, "counted": True, "duration_ms": duration_ms}
    return {"exit": exit_code, "output": output, "ok": ok, "counted": True, "duration_ms": duration_ms}

def _apply_attempt(job: dict, tick: float, outcome: dict) -> None:
    """把一次尝试（或预检跳过）写进 job 字段并推进 next_run_at。"""
    counted = bool(outcome.get("counted"))
    duration_ms = max(0, _parse_int(outcome.get("duration_ms")) or 0)
    exit_code = _parse_int(outcome.get("exit"))
    ok = bool(outcome.get("ok"))
    output = str(outcome.get("output") or "")
    if counted:
        job["runs"] = int(job.get("runs") or 0) + 1
    job.update(last_run_at=tick, last_exit=exit_code, last_ok=ok,
               last_duration_ms=duration_ms, last_tail=_tail(output))
    history = list(job.get("history") or [])
    history.append({"at": tick, "exit": exit_code, "ok": ok, "duration_ms": duration_ms,
                    "counted": counted, "tail": " ".join(output.split())[:HISTORY_TAIL_CHARS]})
    job["history"] = history[-HISTORY_LIMIT:]
    interval = _clamp(int(job.get("interval_sec") or MIN_INTERVAL_SEC), MIN_INTERVAL_SEC, MAX_INTERVAL_SEC)
    job["next_run_at"] = None if _is_exhausted(job) else tick + interval

def _run_one(job_id: str, tick: float) -> dict | None:
    """预留一个到期 job -> 锁外执行 -> 写回结果；预检不通过返回 None。"""
    with _LOCK:
        state = _read_state()
        job = next((j for j in state["jobs"] if j.get("id") == job_id), None)
        if job is None or not _is_due(job, tick):
            return None
        job["running"] = True
        err = _save_or_error(state)
        if err:
            _warn(err)
            return None
        snap, runner = _copy_job(job), _RUNNER
    outcome = _execute_job(snap, runner)
    with _LOCK:
        state = _read_state()
        job = next((j for j in state["jobs"] if j.get("id") == job_id), None)
        if job is None:
            return {"id": job_id, "name": snap.get("name", ""), "removed": True,
                    "ok": bool(outcome.get("ok")), "exit": _parse_int(outcome.get("exit")),
                    "counted": bool(outcome.get("counted")), "runs": int(snap.get("runs") or 0),
                    "duration_ms": max(0, _parse_int(outcome.get("duration_ms")) or 0),
                    "tail": _tail(outcome.get("output") or "")}
        job["running"] = False
        try:
            _apply_attempt(job, tick, outcome)
        except Exception as exc:  # noqa: BLE001 - 记录异常也必须清掉 running
            _warn(f"记录任务 {job_id} 结果失败：{type(exc).__name__}: {exc}")
            job["last_ok"] = False
            job["last_tail"] = _tail(f"记录结果异常：{type(exc).__name__}: {exc}")
            interval = _clamp(int(job.get("interval_sec") or MIN_INTERVAL_SEC),
                              MIN_INTERVAL_SEC, MAX_INTERVAL_SEC)
            job["next_run_at"] = None if _is_exhausted(job) else tick + interval
        err = _save_or_error(state)
        if err:
            _warn(err)
        return {"id": job_id, "name": job.get("name", ""), "removed": False,
                "ok": job.get("last_ok") is True, "exit": job.get("last_exit"),
                "counted": bool(outcome.get("counted")), "runs": int(job.get("runs") or 0),
                "duration_ms": job.get("last_duration_ms") or 0, "tail": job.get("last_tail") or ""}

def run_due(now: float | None = None) -> list[dict]:
    """同步执行所有到期任务并返回结果列表（每个到期 job 一条）。

    ``now`` 可注入 unix 时间戳（秒），默认当前时间；执行器由 ``set_runner`` 注入，
    单个任务失败/抛异常只影响它自己的记录，不会中断其它任务。
    """
    tick = _parse_time(now)
    with _LOCK:
        due_ids = [j["id"] for j in _read_state()["jobs"] if _is_due(j, tick)]
    results: list[dict] = []
    for job_id in due_ids:
        try:
            item = _run_one(job_id, tick)
        except Exception as exc:  # noqa: BLE001 - 单个 job 的未知异常不拖垮整次 tick
            _warn(f"任务 {job_id} 处理异常：{type(exc).__name__}: {exc}")
            item = None
        if item is not None:
            results.append(item)
    return results

# ---- daemon 线程 ----
def _loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            run_due()
        except Exception as exc:  # noqa: BLE001 - daemon 线程不能因单次 tick 异常退出
            _warn(f"tick 异常：{type(exc).__name__}: {exc}")
        stop_event.wait(TICK_SECONDS)

def is_running() -> bool: return _THREAD is not None and _THREAD.is_alive()  # noqa: E704

def start_scheduler() -> bool:
    """幂等启动 daemon tick 线程；已运行时返回 False，本次启动返回 True。

    启动时清掉上次进程残留的 ``running`` 标记（同进程只有一个调度线程，不要和同步
    run_due 同时调用）。
    """
    global _THREAD, _STOP_EVENT
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return False
        state = _read_state()
        changed = False
        for job in state["jobs"]:
            if job.get("running"):
                job["running"] = False
                changed = True
        if changed:
            err = _save_or_error(state)
            if err:
                _warn(err)
        stop_event = threading.Event()
        thread = threading.Thread(target=_loop, args=(stop_event,), daemon=True, name="tlh-scheduler")
        _STOP_EVENT, _THREAD = stop_event, thread
        try:
            thread.start()
        except Exception:
            _THREAD = _STOP_EVENT = None
            raise
        return True

def stop_scheduler(timeout: float = 5.0) -> bool:
    """停止 daemon 线程并等待它在 timeout 秒内收尾；已停止/从未启动返回 True。"""
    global _THREAD, _STOP_EVENT
    with _LOCK:
        thread, event = _THREAD, _STOP_EVENT
        if thread is None:
            return True
        if event is not None:
            event.set()
    if thread is threading.current_thread():
        return False
    try:
        thread.join(max(0.0, float(timeout or 0.0)))
    except RuntimeError:
        pass
    with _LOCK:
        alive = thread.is_alive()
        if _THREAD is thread and not alive:
            _THREAD = _STOP_EVENT = None
        return not alive
