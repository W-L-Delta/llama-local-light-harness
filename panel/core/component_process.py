# -*- coding: utf-8 -*-
"""受控外部进程：只接受 argv 列表，超时/取消可终止，Windows 隐藏控制台。

容器与运行时探测共用。输出写入临时文件或指定日志，避免管道缓冲死锁；
非零退出由调用方决定是否视为错误。
"""
from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .component_errors import ComponentError, InstallCancelled
from .component_model import is_cancelled


class ProcessTimeout(ComponentError):
    code = "process_timeout"


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    output: str = ""


def _validate(argv, timeout) -> tuple[list[str], float]:
    if not isinstance(argv, (list, tuple)) or not argv:
        raise ValueError("argv 必须是非空列表")
    if not all(isinstance(token, str) and token for token in argv):
        raise ValueError("argv 条目必须是非空字符串")
    try:
        seconds = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ValueError("timeout 必须是正数") from exc
    if seconds <= 0:
        raise ValueError("timeout 必须是正数")
    return [str(token) for token in argv], seconds


def _terminate(process) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass
    deadline = time.monotonic() + 2.0
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    if process.poll() is None:
        try:
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    try:
        process.wait(timeout=2.0)
    except Exception:  # noqa: BLE001 - 清理阶段不再覆盖原始超时/取消
        pass


def _tail(path: Path, limit: int) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            if size > limit:
                handle.seek(size - limit)
            return handle.read().decode("utf-8", "replace")
    except OSError:
        return ""


def run_process(argv, *, timeout, cancel=None, log_path=None, capture=True,
                cwd=None) -> ProcessResult:
    """运行一个 argv 进程；取消抛 InstallCancelled，超时抛 ProcessTimeout。

    ``log_path`` 给定时子进程输出直接追加到该文件；``capture=True`` 时返回
    （日志尾部或临时捕获的）输出文本，``capture=False`` 时返回空字符串。
    """
    args, seconds = _validate(argv, timeout)
    handle = None
    temp = None
    target = Path(log_path) if log_path is not None else None
    try:
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            handle = open(target, "a", encoding="utf-8", newline="\n")
        else:
            temp = tempfile.TemporaryFile(mode="w+b")
            handle = temp
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            process = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.STDOUT,
                cwd=cwd, shell=False, creationflags=flags,
                start_new_session=(os.name != "nt"))
        except OSError as exc:
            raise ComponentError(
                f"无法启动进程 {args[0]}：{type(exc).__name__}: {exc}") from exc
        deadline = time.monotonic() + seconds
        while True:
            if is_cancelled(cancel):
                _terminate(process)
                raise InstallCancelled("操作已取消")
            if process.poll() is not None:
                break
            if time.monotonic() >= deadline:
                _terminate(process)
                raise ProcessTimeout(
                    f"进程超时（{seconds:g}s）：{args[0]}",
                    details={"timeout": seconds, "executable": args[0]})
            time.sleep(0.05)
        output = ""
        if capture:
            try:
                handle.flush()
            except (OSError, ValueError):
                pass
            if target is not None:
                output = _tail(target, 65536)
            else:
                temp.seek(0)
                output = temp.read().decode("utf-8", "replace")
        return ProcessResult(returncode=int(process.returncode or 0), output=output)
    finally:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


__all__ = ["ProcessResult", "ProcessTimeout", "run_process"]
