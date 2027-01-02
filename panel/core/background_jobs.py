# -*- coding: utf-8 -*-
"""后台命令任务：run_in_background 启动，read_output 增量读取，stop_background 停止。

任务由面板线程托管：线程让 ``run_command_bg`` 跑在现有沙箱 worker 里，命令的
stdout/stderr 写到工作区内被 ``.tlh-sandbox-*`` 前缀隐藏的日志目录。任务跨聊天
回合、跨页面刷新存活，但只在面板进程存活期间有效（面板重启不恢复任务）。
每次调用返回 job_id；输出/退出码由 read_output 按字符游标读取；list_jobs 列出
当前会话仍在/近期结束的任务。停止通过工作区日志目录里的 cancel.flag 通知
worker（同目录已被沙箱授权可读写），worker 轮询到后终止整棵进程树并返回
cancelled，宿主线程据此收尾——不是只改状态或等 30 分钟超时。
"""
from __future__ import annotations

import os
import secrets
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core import background_limits
from core import resource_runtime
from core.background_limits import (MAX_FINISHED_PER_CONV, MAX_FINISHED_TOTAL,  # noqa: F401
                                    warn_audit as _warn_audit)
from core.panelhwinfo import decode_bytes
from core.sandbox.contract import SANDBOX_TMP_PREFIX

JOB_TIMEOUT = 1800.0
MAX_ACTIVE_PER_CONV = 2
MAX_ACTIVE_TOTAL = 8
KEEP_FINISHED_SECONDS = 3600.0
MAX_LOG_BYTES = 1_000_000
READ_CHUNK_CHARS = 6000
READ_WAIT_MAX_MS = 30000
LOG_DIR_PREFIX = SANDBOX_TMP_PREFIX + "bg-"
LOG_FILE_NAME = "output.log"
CANCEL_FILE_NAME = "cancel.flag"
CANCEL_POLL_SECONDS = 0.1
STOP_WAIT_SECONDS = 8.0
LIST_LIMIT = 20


@dataclass
class BackgroundJob:
    id: str
    conv: str
    command: str
    workspace: str
    log_path: str
    log_dir: str
    status: str = "running"
    exit_code: int | None = None
    error: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0
    output_truncated: bool = False
    cancel_requested: bool = False
    cancel_signal_started: bool = False


class BackgroundJobs:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, BackgroundJob] = {}
    def reset(self) -> None:
        """测试用：只清记录，不杀仍运行的线程（测试用短任务等其结束）。"""
        with self._lock:
            self._jobs.clear()
    def _prune_locked(self, now: float) -> None:
        for key in background_limits.finished_to_drop(self._jobs, now, KEEP_FINISHED_SECONDS):
            job = self._jobs.pop(key, None)
            if job:
                background_limits.remove_job_dir(job.log_dir)
    def _cleanup_old_dirs(self, workspace: str, now_wall: float) -> None:
        """只回收 TLH 自己建的后台任务目录（严格命名 + 仅含日志/取消标记）。"""
        active = {j.log_dir for j in self._jobs.values() if j.status == "running"}
        background_limits.cleanup_old_dirs(workspace, now_wall, KEEP_FINISHED_SECONDS, active)

    def start(self, conv: str, command: str, workspace: str) -> dict[str, Any]:
        cid = str(conv or "").strip()
        cmd = str(command or "").strip()
        if not cid:
            return {"ok": False, "error": "缺少会话 id，无法启动后台任务"}
        if not cmd:
            return {"ok": False, "error": "command 不能为空", "hint": "给出要执行的 shell 命令"}
        if len(cmd) > 20000:
            return {"ok": False, "error": "command 太长（上限 20000 字符）"}
        ws = Path(str(workspace or ""))
        if not ws.is_dir():
            return {"ok": False, "error": f"工作区目录不存在：{workspace}"}
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            active = [j for j in self._jobs.values() if j.status == "running"]
            if sum(1 for j in active if j.conv == cid) >= MAX_ACTIVE_PER_CONV:
                return {"ok": False, "error": f"这个会话的后台任务已达上限（{MAX_ACTIVE_PER_CONV} 个）",
                        "hint": "等已有后台任务结束，或等 read_output 看到退出码后再启动新的"}
            if len(active) >= MAX_ACTIVE_TOTAL:
                return {"ok": False, "error": f"后台任务总数已达上限（{MAX_ACTIVE_TOTAL} 个）",
                        "hint": "等已有后台任务结束后再试"}
            self._cleanup_old_dirs(str(ws), now)
            job_id = "bg_" + secrets.token_hex(4)
            while job_id in self._jobs:
                job_id = "bg_" + secrets.token_hex(4)
            # 日志目录由 worker 自己创建（AppContainer 对宿主预建目录可能没有写 ACL）；
            # 宿主只计算路径，read_output 在文件出现前按空输出处理。
            log_dir = os.path.join(str(ws), LOG_DIR_PREFIX + job_id)
            log_path = os.path.join(log_dir, LOG_FILE_NAME)
            job = BackgroundJob(job_id, cid, cmd, str(ws), log_path, log_dir, started_at=now)
            self._jobs[job_id] = job
        thread = threading.Thread(target=self._run, args=(job,), daemon=True,
                                  name="tlh-bg-" + job_id)
        thread.start()
        return {"ok": True, "job": job}

    def _deliver_cancel(self, job: BackgroundJob) -> None:
        """把停止请求落到 worker 会看的文件；worker 尚在启动时短暂重试。"""
        flag = Path(job.log_dir) / CANCEL_FILE_NAME
        deadline = time.monotonic() + JOB_TIMEOUT + 60.0
        while time.monotonic() < deadline:
            with self._lock:
                if job.status != "running":
                    return
            try:
                if background_limits.is_link_path(job.log_dir):
                    return
                fd = os.open(str(flag), os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
                with os.fdopen(fd, "w", encoding="ascii") as fh:
                    fh.write(f"{time.time():.3f}\n")
                return
            except FileExistsError:
                return
            except (FileNotFoundError, OSError):
                time.sleep(CANCEL_POLL_SECONDS)

    def stop(self, job_id: str, conv: str, wait_seconds: float = STOP_WAIT_SECONDS) -> dict[str, Any]:
        cid = str(conv or "").strip()
        key = str(job_id or "").strip()
        requested = False
        with self._lock:
            job = self._jobs.get(key)
            if job is None or job.conv != cid:
                return {"ok": False, "error": "找不到这个后台任务（job_id 不存在或不属于当前会话）",
                        "hint": "只能停止本会话由 run_in_background 启动的 job_id；可用 list_jobs 查看"}
            if job.status == "running":
                requested = not job.cancel_requested
                job.cancel_requested = True
                if not job.cancel_signal_started:
                    job.cancel_signal_started = True
                    threading.Thread(target=self._deliver_cancel, args=(job,), daemon=True,
                                     name="tlh-bg-cancel-" + job.id).start()
        deadline = time.monotonic() + max(0.0, float(wait_seconds or 0.0))
        while True:
            with self._lock:
                status = job.status
                exit_code = job.exit_code
                error = job.error
            if status != "running" or time.monotonic() >= deadline:
                break
            resource_runtime.cancel_request(resource_runtime.background_request_id(key))
            time.sleep(0.05)
        if requested:
            try:
                from core import shellguard

                result = shellguard.audit({"event": "background-stop", "job": job.id,
                                           "command": job.command[:2000], "status": status})
                if isinstance(result, dict) and not result.get("ok"):
                    _warn_audit(str(result.get("error") or "background-stop"))
            except Exception as exc:  # noqa: BLE001 - 审计失败不能阻止收尾，但要可见
                _warn_audit(f"background-stop（{type(exc).__name__}: {exc}）")
        return {"ok": True, "status": status, "exit_code": exit_code, "error": error,
                "pending": status == "running", "job": job}

    def list_for_conv(self, conv: str, limit: int = LIST_LIMIT) -> list[dict[str, Any]]:
        cid = str(conv or "").strip()
        if not cid:
            return []
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            jobs = [j for j in self._jobs.values() if j.conv == cid]
            jobs.sort(key=lambda j: (0 if j.status == "running" else 1, -(j.started_at or 0.0)))
            out: list[dict[str, Any]] = []
            for j in jobs[:max(1, int(limit))]:
                end = j.finished_at if j.finished_at else now
                out.append({
                    "id": j.id, "status": j.status, "exit_code": j.exit_code,
                    "command": j.command, "elapsed": max(0.0, end - j.started_at),
                    "cancel_requested": j.cancel_requested, "error": j.error,
                })
            return out

    def _run(self, job: BackgroundJob) -> None:
        result: Any = None
        error = ""
        try:
            from core import resource_estimates, sandbox
            plan = resource_estimates.estimate_background_job(job.command, log_limit_bytes=MAX_LOG_BYTES)
            with resource_runtime.background_lease(job.id, ram_bytes=plan["ram_bytes"], disk_bytes=plan["disk_bytes"]):
                rel_log = os.path.relpath(job.log_path, job.workspace).replace("\\", "/")
                args = {"command": job.command, "_log_file": rel_log, "_timeout": JOB_TIMEOUT}

                def fallback() -> Any:
                    import tools

                    return tools.run("run_command_bg", args, "full", job.workspace)

                try:
                    result = sandbox.run_tool(
                        "run_command_bg", args, job.workspace, "full",
                        fallback=fallback, timeout=JOB_TIMEOUT + 30.0)
                except sandbox.SandboxError as exc:
                    error = str(exc)
                except Exception as exc:  # noqa: BLE001 - 线程必须收尾，状态给 read_output
                    error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            if getattr(exc, "code", "") == "cancelled":
                job.cancel_requested = True

        status = "cancelled" if job.cancel_requested and error and result is None else "failed"
        exit_code: int | None = None
        if error:
            job.error = error[:1000]
        elif isinstance(result, dict):
            if result.get("cancelled"):
                status = "cancelled"
                raw = result.get("exit_code")
                exit_code = raw if isinstance(raw, int) else None
            elif result.get("timed_out"):
                status = "timeout"
                job.error = str(result.get("error") or "命令运行超时")[:1000]
                raw = result.get("exit_code")
                exit_code = raw if isinstance(raw, int) else None
            elif result.get("output_limit"):
                status = "failed"
                job.error = str(result.get("error") or "输出超过上限，任务已终止")[:1000]
                exit_code = result.get("exit_code") if isinstance(result.get("exit_code"), int) else None
            elif not result.get("ok"):
                job.error = str(result.get("error") or result.get("output") or "后台任务执行失败")[:1000]
            else:
                status = "exited"
                raw = result.get("exit_code")
                exit_code = raw if isinstance(raw, int) else None
                if result.get("output_truncated"):
                    job.output_truncated = True
        else:
            job.error = "沙箱返回了非法结果"
        with self._lock:
            job.status = status
            job.exit_code = exit_code
            job.finished_at = time.time()
        try:
            from core import shellguard

            audit_result = shellguard.audit({
                "event": "shell-run", "command": job.command[:2000], "exit": exit_code,
                "ok": status == "exited", "job": job.id, "background": True,
                "elapsed": round(time.time() - job.started_at, 2),
                "risks": shellguard.risk_reasons(job.command),
            })
            if isinstance(audit_result, dict) and not audit_result.get("ok"):
                _warn_audit(str(audit_result.get("error") or "background shell-run"))
        except Exception as exc:  # noqa: BLE001 - 审计失败不能把已完成的后台任务弄坏，但要可见
            _warn_audit(f"background shell-run（{type(exc).__name__}: {exc}）")

    def read(self, job_id: str, conv: str, offset: int = 0, wait_ms: int = 0) -> dict[str, Any]:
        cid = str(conv or "").strip()
        key = str(job_id or "").strip()
        with self._lock:
            job = self._jobs.get(key)
            if job is None or job.conv != cid:
                # 返回同一句，不泄露其它会话是否存在这个 id
                return {"ok": False, "error": "找不到这个后台任务（job_id 不存在或不属于当前会话）",
                        "hint": "只能读取本会话由 run_in_background 返回的 job_id"}
            job = self._jobs[key]
        try:
            off = max(0, int(offset or 0))
        except (TypeError, ValueError):
            return {"ok": False, "error": "offset 必须是非负整数"}
        try:
            wait_ms = max(0, min(READ_WAIT_MAX_MS, int(wait_ms or 0)))
        except (TypeError, ValueError):
            return {"ok": False, "error": "wait_ms 必须是整数"}

        def read_text() -> str:
            try:
                return decode_bytes(Path(job.log_path).read_bytes())
            except OSError:
                return ""

        text = read_text()
        if wait_ms and off >= len(text) and job.status == "running":
            deadline = time.monotonic() + wait_ms / 1000.0
            while time.monotonic() < deadline and job.status == "running":
                time.sleep(0.1)
                text = read_text()
                if len(text) > off:
                    break
        text = read_text()
        total = len(text)
        chunk = text[off:off + READ_CHUNK_CHARS]
        next_offset = off + len(chunk) if chunk else min(off, total)
        has_more = next_offset < total
        lines = [
            f"job_id: {job.id}",
            f"status: {job.status}",
            f"exit_code: {job.exit_code if job.exit_code is not None else '-'}",
            f"output_chars: {total}",
            f"next_offset: {next_offset}",
        ]
        if job.status == "running":
            lines.append(f"elapsed_seconds: {round(time.time() - job.started_at, 1)}")
        if job.error:
            lines.append("error: " + job.error)
        lines.append("---- output from offset %d ----" % off)
        if chunk:
            lines.append(chunk)
        else:
            lines.append("（暂无新输出）")
        lines.append("---- end ----")
        if has_more:
            lines.append("提示：还有更多输出，继续用同一 job_id 和 offset=%d 读取。" % next_offset)
        if job.status == "running":
            lines.append("任务仍在运行；可稍后用 read_output（可带 wait_ms）继续查看。")
        return {"ok": True, "output": "\n".join(lines)}


JOBS = BackgroundJobs()


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """尽力杀掉 shell 及其后代；沙箱后端退出时还会再收容一次 job。"""
    from core.platform import IS_WIN

    if IS_WIN:
        try:
            import tools as local_tools

            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, creationflags=local_tools.CREATE_NO_WINDOW,
            )
        except Exception:  # noqa: BLE001 - AppContainer/旧系统可能没有 taskkill，由 Job Object 兜底
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    if proc.returncode is not None:
        # 已被 wait 回收：PID 可能已被复用，不能再按 pid killpg（会误杀新的进程组）。
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def _read_capped_pipe(proc: subprocess.Popen, log_path: Path, terminate=None,
                      log_file=None) -> dict[str, str]:
    """把子进程 stdout/stderr 持续写入日志（优先用已校验的 log_file 句柄），超限杀进程树。"""
    state = {"truncated": "0"}
    total = 0
    over = False
    try:
        fh = log_file if log_file is not None else open(log_path, "wb")
        with fh:
            while True:
                try:
                    data = os.read(proc.stdout.fileno(), 65536)
                except (OSError, ValueError):
                    break
                if not data:
                    break
                room = MAX_LOG_BYTES - total
                if room > 0:
                    keep = data[:room]
                    fh.write(keep)
                    fh.flush()
                    total += len(keep)
                    if len(keep) < len(data):
                        over = True
                else:
                    over = True
                if over:
                    state["truncated"] = "1"
                    try:
                        fh.write(b"\n...[output limit reached; process killed]...\n")
                    except OSError:
                        pass
                    try:
                        (terminate or proc.kill)()
                    except OSError:
                        pass
                    break
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except OSError:
            pass
    return state


def tool_run_command_bg(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """沙箱内部真正跑命令的 handler；命令行格式与 run_command 完全相同。"""
    import tools as local_tools
    from core.platform import IS_WIN

    cmd = str(args.get("command") or "")
    rel = str(args.get("_log_file") or "").strip()
    if not rel or os.path.isabs(rel) or ".." in Path(rel).parts:
        return {"ok": False, "tool": "run_command_bg", "error": "非法日志路径"}
    root = Path(workspace).resolve()
    if background_limits.log_path_has_link(root, rel):
        return {"ok": False, "tool": "run_command_bg",
                "error": "日志目录是符号链接/junction，拒绝写入"}
    target = (Path(workspace) / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return {"ok": False, "tool": "run_command_bg", "error": "日志路径越界"}
    if background_limits.log_path_has_link(root, target.relative_to(root).as_posix()):
        return {"ok": False, "tool": "run_command_bg",
                "error": "日志目录是符号链接/junction，拒绝写入"}
    try:
        timeout = float(args.get("_timeout") or JOB_TIMEOUT)
    except (TypeError, ValueError):
        timeout = JOB_TIMEOUT
    cancel_flag = target.parent / CANCEL_FILE_NAME
    log_fh = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if cancel_flag.exists():
            return {"ok": False, "tool": "run_command_bg", "cancelled": True,
                    "exit_code": None, "error": "已按要求停止后台任务"}
        log_fh = background_limits.open_log_no_follow(target, root)
        proc = subprocess.Popen(
            local_tools._shell_argv(cmd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=local_tools.CREATE_NO_WINDOW if IS_WIN else 0,
            start_new_session=(not IS_WIN),
            cwd=workspace or None,
        )
    except Exception as exc:  # noqa: BLE001
        if log_fh is not None:
            log_fh.close()
        return {"ok": False, "tool": "run_command_bg", "error": f"{type(exc).__name__}: {exc}"}
    state: dict[str, str] = {}
    pump = threading.Thread(
        target=lambda: state.update(_read_capped_pipe(
            proc, target, lambda: _kill_process_tree(proc), log_fh)),
        daemon=True,
    )
    pump.start()
    cancelled = timed_out = False
    code = -1
    deadline = time.monotonic() + max(0.001, timeout)
    # POSIX 先用 waitid(WNOWAIT) 等 shell 退出但不回收：wait() 前 killpg 收尾残留孙进程，避免 PID 复用。
    defer_reap = not IS_WIN
    # POSIX 用 waitid 延后回收；Windows 只借用 wait_code 做取消/超时后的 wait 兜底。
    from core.sandbox.linux import wait_code, wait_exited_unreaped
    exited_unreaped = False
    while True:
        if cancel_flag.exists():
            cancelled = True
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        if defer_reap:
            wait_state = wait_exited_unreaped(proc, min(CANCEL_POLL_SECONDS, remaining))
            if wait_state is None:
                break
            if wait_state:
                exited_unreaped = True
                break
            continue
        try:
            code = proc.wait(timeout=min(CANCEL_POLL_SECONDS, remaining))
            break
        except subprocess.TimeoutExpired:
            continue
    if cancelled or timed_out:
        _kill_process_tree(proc)
    elif exited_unreaped:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    pump.join(1.0 if (cancelled or timed_out) else 5.0)
    if cancelled or timed_out or defer_reap:
        code = wait_code(proc)
    if cancelled:
        return {"ok": False, "tool": "run_command_bg", "cancelled": True,
                "exit_code": code, "error": "已按要求停止后台任务"}
    if timed_out:
        return {"ok": False, "tool": "run_command_bg", "timed_out": True,
                "error": f"后台命令运行超过 {timeout:g} 秒，已终止",
                "exit_code": code}
    # 输出超限由 reader 直接报告（不再回读可能已被替换的日志路径）。
    truncated = state.get("truncated") == "1"
    if truncated:
        return {"ok": False, "tool": "run_command_bg", "output_limit": True,
                "error": f"后台命令输出超过 {MAX_LOG_BYTES} 字节，已终止",
                "exit_code": code}
    return {"ok": True, "tool": "run_command_bg", "exit_code": int(code), "timed_out": False,
            "output_limit": False}


def tool_run_in_background(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    conv = str(args.get("_conv") or "").strip()
    command = str(args.get("command") or "").strip()
    started = JOBS.start(conv, command, workspace)
    if not started.get("ok"):
        return {"ok": False, "tool": "run_in_background", "error": started.get("error") or "无法启动后台任务",
                "hint": started.get("hint") or ""}
    job = started["job"]
    return {"ok": True, "tool": "run_in_background", "output": (
        f"已启动后台任务 job_id: {job.id}\n"
        f"status: running\ntimeout_seconds: {int(JOB_TIMEOUT)}\n"
        f"command: {job.command[:300]}\n"
        f"输出不会随本次调用返回；用 read_output(job_id=\"{job.id}\") 读取状态与增量输出；"
        "要中止用 stop_background(job_id)，忘记 id 用 list_jobs。")}


def tool_read_output(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    conv = str(args.get("_conv") or "").strip()
    job_id = str(args.get("job_id") or "").strip()
    if not job_id:
        return {"ok": False, "tool": "read_output", "error": "job_id 不能为空",
                "hint": "使用 run_in_background 返回的 job_id；忘记 id 可用 list_jobs 查看当前会话的任务"}
    out = JOBS.read(job_id, conv, args.get("offset") or 0, args.get("wait_ms") or 0)
    if not out.get("ok"):
        return {"ok": False, "tool": "read_output", "error": out.get("error") or "读取失败",
                "hint": out.get("hint") or ""}
    return {"ok": True, "tool": "read_output", "output": out["output"]}


def tool_stop_background(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    conv = str(args.get("_conv") or "").strip()
    job_id = str(args.get("job_id") or "").strip()
    if not job_id:
        return {"ok": False, "tool": "stop_background", "error": "job_id 不能为空",
                "hint": "用 list_jobs 查看当前会话的 job_id"}
    out = JOBS.stop(job_id, conv)
    if not out.get("ok"):
        return {"ok": False, "tool": "stop_background", "error": out.get("error") or "停止失败",
                "hint": out.get("hint") or ""}
    lines = [f"job_id: {job_id}", f"status: {out['status']}"]
    if out.get("exit_code") is not None:
        lines.append(f"exit_code: {out['exit_code']}")
    if out.get("pending"):
        lines.append("停止请求已发出，任务正在收尾；稍后用 read_output(job_id, offset=0) 确认最终状态。")
    elif out["status"] == "cancelled":
        lines.append("后台任务已停止（整棵进程树已终止）；已有日志仍可用 read_output 读取。")
    elif out["status"] == "running":
        lines.append("仍在运行。")
    else:
        lines.append("任务已经结束，无需停止。")
    if out.get("error") and out["status"] not in ("cancelled",):
        lines.append("error: " + str(out["error"]))
    return {"ok": True, "tool": "stop_background", "output": "\n".join(lines)}


def tool_list_jobs(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    conv = str(args.get("_conv") or "").strip()
    items = JOBS.list_for_conv(conv)
    if not items:
        return {"ok": True, "tool": "list_jobs", "output": "当前会话没有后台任务（不会列出其它会话的任务）。"}
    running = sum(1 for item in items if item["status"] == "running")
    lines = [f"当前会话后台任务（{len(items)} 个；running {running}，已结束记录保留约 1 小时）："]
    for item in items:
        cmd = normalize_preview(item.get("command"), 240)
        code = item.get("exit_code") if item.get("exit_code") is not None else "-"
        line = (f"- job_id: {item['id']} | status: {item['status']} | exit_code: {code}"
                f" | elapsed_seconds: {item['elapsed']:.1f}")
        if item.get("cancel_requested") and item["status"] == "running":
            line += " | cancel_requested"
        line += f" | command: {cmd}"
        lines.append(line)
    lines.append("用 read_output(job_id, offset=0) 读状态/输出；用 stop_background(job_id) 停止仍 running 的任务。")
    return {"ok": True, "tool": "list_jobs", "output": "\n".join(lines)}


def normalize_preview(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")
