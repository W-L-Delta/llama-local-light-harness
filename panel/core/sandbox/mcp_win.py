# -*- coding: utf-8 -*-
"""Windows 下 MCP stdio server 的真实沙箱启动（AppContainer + Job Object）。

每个受沙箱承载的 server 使用独立 AppContainer profile：工作区按档案只读/读写，
私有临时目录可写，Python 运行时只读，不授予网络能力。Job Object 持有进程树
并设置 KILL_ON_JOB_CLOSE；取消、超时或客户端关闭时终止整个 Job。
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any, Mapping

from .contract import SANDBOX_TMP_PREFIX, SandboxError
from . import win_api as W
from .win_api import (
    CREATE_NO_WINDOW, CREATE_SUSPENDED, CREATE_UNICODE_ENVIRONMENT,
    EXTENDED_STARTUPINFO_PRESENT, STARTF_USESTDHANDLES, WAIT_TIMEOUT,
    _PROCESS_INFORMATION, _STARTUPINFOEXW,
)
from .win_profiles import _PROFILE_PREFIX, _python_dirs, _state_add_record
from .win_cleanup import _cleanup_record

_PROFILES = ("read", "write")


def _within(child: str, root: str) -> bool:
    try:
        c = os.path.normcase(os.path.realpath(child))
        r = os.path.normcase(os.path.realpath(root))
        return c == r or c.startswith(r + os.sep)
    except (OSError, ValueError):
        return False


def probe() -> tuple[bool, str]:
    name = "TLHProbeMCP" + uuid.uuid4().hex[:12]
    try:
        W._profile_sid(name)
    except Exception as exc:  # noqa: BLE001 - API 被策略拒绝即不可用
        return False, f"AppContainer 不可用：{type(exc).__name__}: {exc}"
    finally:
        try:
            W._userenv.DeleteAppContainerProfile(name)
        except Exception:  # noqa: BLE001
            pass
    return True, ""


def _workspace_mask(profile: str) -> str:
    return "(OI)(CI)M" if profile == "write" else "(OI)(CI)(RX)"


def _make_profile_name() -> str:
    return _PROFILE_PREFIX + "MCP" + uuid.uuid4().hex[:24]


def _record_for(name: str, sid: str, roots: list[str], tmp: str,
                runtime_targets: list[str] | None = None) -> dict[str, Any]:
    # 只撤本条记录实际授权过的位置（不授权 panel 目录，也不碰别名根/PowerShell）。
    extra = list(dict.fromkeys([*_python_dirs(), *(runtime_targets or [])]))
    return {
        "name": name, "sid": sid, "workspace": roots[0],
        "workspace_roots": list(roots), "alias": "", "no_alias": True,
        "acl_targets": [*roots, tmp, *extra],
    }


def _child_env(tmp: str, plan_env: Mapping[str, Any] | None) -> dict[str, str]:
    env = W._worker_env(tmp)
    for key, value in dict(plan_env or {}).items():
        name = str(key)
        text = str(value)
        if not name or "=" in name or "\0" in name or "\0" in text:
            raise SandboxError("MCP 沙箱环境变量名或值非法")
        env[name] = text
    env.update({
        "TEMP": tmp, "TMP": tmp, "USERPROFILE": tmp, "HOME": tmp,
        "LOCALAPPDATA": tmp, "APPDATA": tmp,
        "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
    })
    for key in ("HOMEDRIVE", "HOMEPATH", "TLH_MCP_SANDBOX_SPEC"):
        env.pop(key, None)
    return env


def _command_line(argv: list[str], env: Mapping[str, str]) -> str:
    if not argv:
        raise SandboxError("MCP 沙箱目标命令为空")
    exe = shutil.which(argv[0], path=env.get("PATH")) or argv[0]
    if os.path.splitext(exe)[1].lower() in (".cmd", ".bat"):
        root = env.get("SystemRoot") or r"C:\Windows"
        comspec = env.get("COMSPEC") or str(Path(root) / "System32" / "cmd.exe")
        inner = subprocess.list2cmdline(argv)
        return subprocess.list2cmdline([comspec, "/d", "/s", "/c", inner])
    return subprocess.list2cmdline(argv)


def _runtime_targets(argv: list[str], env: Mapping[str, str]) -> list[str]:
    """解析到的命令位于 Program Files 时，只读授权它所在的运行时目录。"""
    if not argv:
        return []
    exe = shutil.which(argv[0], path=env.get("PATH")) or argv[0]
    try:
        target = Path(os.path.abspath(exe))
    except (OSError, ValueError):
        return []
    roots: list[Path] = []
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "ProgramFiles", "ProgramFiles(x86)"):
        value = env.get(key) or os.environ.get(key)
        if value:
            try:
                roots.append(Path(os.path.abspath(value)))
            except (OSError, ValueError):
                continue
    for root in roots:
        try:
            if target == root or root in target.parents:
                return [str(target.parent)] if target.parent != root else [str(root)]
        except (OSError, ValueError):
            continue
    return []


def _query_exit(handle: Any) -> int:
    code = wintypes.DWORD()
    if handle and W._kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
        return int(code.value)
    return -1


class _WindowsSandboxProcess:
    """Popen 兼容的受限进程句柄；Job Object 负责整棵进程树。"""

    def __init__(self, *, hprocess: Any, job: Any, pid: int, stdin: Any,
                 stdout: Any, stderr: Any, tmp: str, record: dict[str, Any]):
        self._hprocess = hprocess
        self._job = job
        self._pid = int(pid)
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self._tmp = tmp
        self._record = record
        self._exit_code: int | None = None
        self._released = False
        self._lock = threading.RLock()

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def returncode(self) -> int | None:
        return self._exit_code

    def poll(self) -> int | None:
        with self._lock:
            if self._exit_code is None and self._hprocess:
                if W._kernel32.WaitForSingleObject(self._hprocess, 0) == 0:
                    self._exit_code = _query_exit(self._hprocess)
                    self.release()
        return self._exit_code

    def wait(self, timeout: float | None = None) -> int:
        with self._lock:
            if self._exit_code is None and self._hprocess:
                millis = (0xFFFFFFFF if timeout is None
                          else max(0, int(float(timeout) * 1000)))
                result = W._kernel32.WaitForSingleObject(self._hprocess, millis)
                if result == WAIT_TIMEOUT:
                    raise subprocess.TimeoutExpired("mcp-sandbox", timeout)
                if result != 0:
                    raise SandboxError(f"等待 MCP 沙箱进程失败：{ctypes.get_last_error()}")
                self._exit_code = _query_exit(self._hprocess)
            self.release()
            return int(self._exit_code or 0)

    def terminate_tree(self) -> None:
        with self._lock:
            if self._released:
                return
            if self._job:
                W._kernel32.TerminateJobObject(self._job, 1)
            elif self._hprocess:
                W._kernel32.TerminateProcess(self._hprocess, 1)

    def kill(self) -> None:
        self.terminate_tree()

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            if self._job:
                try:
                    W._kernel32.TerminateJobObject(self._job, 1)
                except Exception:  # noqa: BLE001
                    pass
                W._close_handle(self._job)
                self._job = None
            if self._hprocess:
                W._close_handle(self._hprocess)
                self._hprocess = None
            try:
                _cleanup_record(self._record, prune_state=True, delete_alias=False)
            except Exception:  # noqa: BLE001 - 回收失败保留状态记录供启动清理重试
                pass
            shutil.rmtree(self._tmp, ignore_errors=True)


def spawn(plan: Any) -> _WindowsSandboxProcess:
    profile = str(plan.profile or "").strip().lower()
    if profile not in _PROFILES:
        raise SandboxError(f"MCP 沙箱不承载执行档案：{profile or '空'}")
    roots = [os.path.abspath(str(x)) for x in (plan.workspace_roots or ()) if str(x)]
    if not roots or not all(os.path.isdir(root) for root in roots):
        raise SandboxError("MCP 沙箱 workspace_roots 不存在")
    cwd = os.path.abspath(plan.cwd) if plan.cwd else roots[0]
    if not os.path.isdir(cwd):
        raise SandboxError(f"MCP 沙箱 cwd 不存在：{cwd}")

    try:
        # 私有 temp 独立于工作区：工作区只按档案授权，read 档案下工作区内任何子目录都不可写。
        tmp = tempfile.mkdtemp(prefix=SANDBOX_TMP_PREFIX)
    except OSError as exc:
        raise SandboxError(f"MCP 沙箱私有临时目录创建失败：{exc}") from exc
    if any(_within(tmp, root) for root in roots):
        shutil.rmtree(tmp, ignore_errors=True)
        raise SandboxError(
            "MCP 私有临时目录必须位于工作区之外；当前 TEMP 落在 workspace_roots 内，拒绝启动")
    name = _make_profile_name()
    sid = ""
    record: dict[str, Any] = {}
    stdin_r = stdin_w = stdout_r = stdout_w = stderr_r = stderr_w = None
    app_psid = None
    cap_psids: list[Any] = []
    attr = None
    arr = None
    job = None
    pi = _PROCESS_INFORMATION()
    in_file = out_file = err_file = None
    try:
        env = _child_env(tmp, plan.env)
        argv = [str(a) for a in (plan.argv or ())]
        cmdline = _command_line(argv, env)
        runtime_targets = _runtime_targets(argv, env)
        try:
            (Path(tmp) / "Packages" / name / "AC" / "Temp").mkdir(
                parents=True, exist_ok=True)
        except OSError:
            pass
        sid = W._profile_sid(name)
        record = _record_for(name, sid, roots, tmp, runtime_targets)
        _state_add_record(record, mark_created=True)
        mask = _workspace_mask(profile)
        for root in roots:
            W._grant(Path(root), sid, mask)
        W._grant(Path(tmp), sid, "(OI)(CI)M")
        for directory in dict.fromkeys([*_python_dirs(), *runtime_targets]):
            W._grant(Path(directory), sid, "(OI)(CI)(RX)")
        stdin_r, stdin_w = W._make_pipe()
        stdout_r, stdout_w = W._make_pipe()
        stderr_r, stderr_w = W._make_pipe()
        child_handles = (stdin_r, stdout_w, stderr_w)
        app_psid, cap_psids, sec, cap_arr = W._build_sec_cap(sid, [])
        si = _STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(si)
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput = stdin_r
        si.StartupInfo.hStdOutput = stdout_w
        si.StartupInfo.hStdError = stderr_w
        attr, attr_buf, arr, policy = W._make_attr_list(
            W._kernel32, sec, child_handles, lpac=False)
        si.lpAttributeList = attr
        cmd_buf = ctypes.create_unicode_buffer(cmdline)
        envp = W._env_block(env)
        flags = (EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
                 | CREATE_NO_WINDOW | CREATE_SUSPENDED)
        ok = W._kernel32.CreateProcessW(
            None, cmd_buf, None, None, True, flags,
            ctypes.cast(envp, ctypes.c_void_p), cwd, ctypes.byref(si),
            ctypes.byref(pi))
        if not ok:
            raise SandboxError(
                f"CreateProcessW(AppContainer/MCP) 失败：{ctypes.get_last_error()}")
        # 进程创建后安全能力/属性表不再需要；尽早释放，避免成功路径泄漏。
        if app_psid:
            W._free_sid(app_psid)
            app_psid = None
        for psid in cap_psids:
            W._free_sid(psid)
        cap_psids = []
        if attr:
            W._kernel32.DeleteProcThreadAttributeList(attr)
            attr = None
        for handle in child_handles:
            W._close_handle(handle)
        stdin_r = stdout_w = stderr_w = None
        job = W._create_job()
        if not job or not W._kernel32.AssignProcessToJobObject(job, pi.hProcess):
            err = ctypes.get_last_error()
            W._kernel32.TerminateProcess(pi.hProcess, 1)
            raise SandboxError(f"AssignProcessToJobObject 失败：{err}")
        if W._kernel32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
            err = ctypes.get_last_error()
            W._kernel32.TerminateJobObject(job, 1)
            raise SandboxError(f"ResumeThread 失败：{err}")
        W._close_handle(pi.hThread)
        pi.hThread = None

        raw_in, stdin_w = stdin_w, None
        in_file = W._writer_file(raw_in)
        raw_out, stdout_r = stdout_r, None
        out_file = W._reader_file(raw_out)
        raw_err, stderr_r = stderr_r, None
        err_file = W._reader_file(raw_err)
        proc = _WindowsSandboxProcess(
            hprocess=pi.hProcess, job=job, pid=int(pi.dwProcessId),
            stdin=in_file, stdout=out_file, stderr=err_file, tmp=tmp, record=record)
        pi.hProcess = None
        job = None
        in_file = out_file = err_file = None
        return proc
    except Exception as exc:
        if job:
            try:
                W._kernel32.TerminateJobObject(job, 1)
            except Exception:  # noqa: BLE001
                pass
            W._close_handle(job)
        if pi.hProcess:
            try:
                W._kernel32.TerminateProcess(pi.hProcess, 1)
            except Exception:  # noqa: BLE001
                pass
            W._close_handle(pi.hProcess)
        if pi.hThread:
            W._close_handle(pi.hThread)
        if attr:
            try:
                W._kernel32.DeleteProcThreadAttributeList(attr)
            except Exception:  # noqa: BLE001
                pass
        for handle in (stdin_r, stdin_w, stdout_r, stdout_w, stderr_r, stderr_w):
            if handle is not None:
                W._close_handle(handle)
        for fh in (in_file, out_file, err_file):
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
        if app_psid:
            W._free_sid(app_psid)
        for psid in cap_psids:
            W._free_sid(psid)
        if sid and record:
            try:
                _cleanup_record(record, prune_state=True, delete_alias=False)
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(tmp, ignore_errors=True)
        if isinstance(exc, SandboxError):
            raise
        raise SandboxError(f"Windows MCP 沙箱启动失败：{type(exc).__name__}: {exc}") from exc
