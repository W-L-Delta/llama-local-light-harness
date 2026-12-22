# -*- coding: utf-8 -*-
"""后台命令任务：run_in_background 启动，read_output 增量读取。

任务由面板线程托管：线程让 ``run_command_bg`` 跑在现有沙箱 worker 里，命令的
stdout/stderr 写到工作区内被 ``.tlh-sandbox-*`` 前缀隐藏的日志目录。任务跨聊天
回合、跨页面刷新存活，但只在面板进程存活期间有效（面板重启不恢复任务）。
每次调用返回 job_id；输出/退出码由 read_output 按字符游标读取。
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


class BackgroundJobs:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, BackgroundJob] = {}

    def reset(self) -> None:
        """测试用：只清记录，不杀仍运行的线程（测试用短任务等其结束）。"""
        with self._lock:
            self._jobs.clear()

    def _prune_locked(self, now: float) -> None:
        dead = [k for k, j in self._jobs.items()
                if j.status != "running" and now - j.finished_at > KEEP_FINISHED_SECONDS]
        for k in dead:
            job = self._jobs.pop(k, None)
            if job:
                shutil.rmtree(job.log_dir, ignore_errors=True)

    def _cleanup_old_dirs(self, workspace: str, now_wall: float) -> None:
        try:
            items = list(Path(workspace).iterdir())
        except OSError:
            return
        active = {j.log_dir for j in self._jobs.values() if j.status == "running"}
        for item in items:
            if not item.is_dir() or not item.name.startswith(LOG_DIR_PREFIX):
                continue
            if str(item) in active:
                continue
            try:
                if now_wall - item.stat().st_mtime > KEEP_FINISHED_SECONDS:
                    shutil.rmtree(item, ignore_errors=True)
            except OSError:
                continue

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

    def _run(self, job: BackgroundJob) -> None:
        result: Any = None
        error = ""
        try:
            from core import sandbox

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

        status = "failed"
        exit_code: int | None = None
        if error:
            job.error = error[:1000]
        elif isinstance(result, dict):
            if result.get("timed_out"):
                status = "timeout"
                job.error = str(result.get("error") or "命令运行超时")[:1000]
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

            shellguard.audit({
                "event": "shell-run", "command": job.command[:2000], "exit": exit_code,
                "ok": status == "exited", "job": job.id, "background": True,
                "elapsed": round(time.time() - job.started_at, 2),
                "risks": shellguard.risk_reasons(job.command),
            })
        except Exception:  # noqa: BLE001 - 审计失败不能把已完成的后台任务弄坏
            pass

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


def _read_capped_pipe(proc: subprocess.Popen, log_path: Path) -> dict[str, str]:
    """把子进程 stdout/stderr 持续写入日志，超过上限就杀进程。"""
    state = {"truncated": "0"}
    total = 0
    over = False
    try:
        with open(log_path, "wb") as fh:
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
                        proc.kill()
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
    target = (Path(workspace) / rel).resolve()
    root = Path(workspace).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return {"ok": False, "tool": "run_command_bg", "error": "日志路径越界"}
    try:
        timeout = float(args.get("_timeout") or JOB_TIMEOUT)
    except (TypeError, ValueError):
        timeout = JOB_TIMEOUT
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            local_tools._shell_argv(cmd), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=local_tools.CREATE_NO_WINDOW if IS_WIN else 0,
            cwd=workspace or None,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "tool": "run_command_bg", "error": f"{type(exc).__name__}: {exc}"}
    import threading
    pump = threading.Thread(target=lambda: _read_capped_pipe(proc, target), daemon=True)
    pump.start()
    timed_out = False
    try:
        code = proc.wait(timeout=max(1.0, timeout))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            proc.kill()
        except OSError:
            pass
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = -9
    pump.join(5)
    # 输出超限时 reader 会杀进程，进程通常以非零退出；用标记返回给 manager。
    truncated = False
    try:
        tail = target.read_bytes()[-200:]
        truncated = b"output limit reached" in tail
    except OSError:
        pass
    if timed_out:
        return {"ok": False, "tool": "run_command_bg", "timed_out": True,
                "error": f"后台命令运行超过 {int(timeout)} 秒，已终止",
                "exit_code": code}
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
        f"输出不会随本次调用返回；用 read_output(job_id=\"{job.id}\") 读取状态与增量输出。")}


def tool_read_output(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    conv = str(args.get("_conv") or "").strip()
    job_id = str(args.get("job_id") or "").strip()
    if not job_id:
        return {"ok": False, "tool": "read_output", "error": "job_id 不能为空",
                "hint": "使用 run_in_background 返回的 job_id"}
    out = JOBS.read(job_id, conv, args.get("offset") or 0, args.get("wait_ms") or 0)
    if not out.get("ok"):
        return {"ok": False, "tool": "read_output", "error": out.get("error") or "读取失败",
                "hint": out.get("hint") or ""}
    return {"ok": True, "tool": "read_output", "output": out["output"]}
