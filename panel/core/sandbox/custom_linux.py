# -*- coding: utf-8 -*-
"""自定义工具档案的 Linux 沙箱启动与 worker 内隔离（Landlock + seccomp + RLIMIT_AS）。

- ``workspace`` 档案：沿用 L1/L2/L3 的现有 Landlock/seccomp 策略，额外在 worker 内设置
  RLIMIT_AS 内存配额；
- ``readonly`` 档案：工作区只读、工作区外私有 TEMP 可写、始终拒绝网络（seccomp L2
  表），不暴露宿主 TEMP；隔离或内存限制失败时 worker 返回 setup error，父进程按沙箱
  失败处理，绝不回落到面板进程。
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

from . import linux as L
from .contract import SANDBOX_TMP_PREFIX, SandboxError

WORKER = L.WORKER


def _within(child: Any, root: Any) -> bool:
    try:
        c = os.path.normcase(os.path.realpath(str(child)))
        r = os.path.normcase(os.path.realpath(str(root)))
        return c == r or c.startswith(r + os.sep)
    except (OSError, ValueError):
        return False


def _apply_memory_limit(memory_mb: int) -> None:
    if not memory_mb:
        return
    try:
        import resource
    except ImportError as exc:  # pragma: no cover - Linux 一定有 resource
        raise OSError("当前平台不支持 resource 内存限制") from exc
    if not hasattr(resource, "RLIMIT_AS"):
        raise OSError("当前平台没有 RLIMIT_AS，无法执行内存配额")
    limit = int(memory_mb) * 1024 * 1024
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    new_hard = limit if hard == resource.RLIM_INFINITY else min(int(hard), limit)
    resource.setrlimit(resource.RLIMIT_AS, (min(limit, new_hard), new_hard))


def _apply_readonly_landlock(workspace: str, tmp: str, panel_dir: str,
                             python_dirs: list[str]) -> None:
    """只读档案：工作区 read+exec；私有 TEMP 可写；运行库/panel core 只读。"""
    libc = L._libc()
    abi = L._landlock_abi()
    if abi < 1:
        raise OSError("Landlock 不可用")
    if L._prctl(libc, L._PR_SET_NO_NEW_PRIVS, 1) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    handled = L._fs_all(abi)
    attr = struct.pack("QQ", handled, 0) if abi >= 4 else struct.pack("Q", handled)
    attr_buf = ctypes.create_string_buffer(attr)
    fd = int(libc.syscall(
        ctypes.c_long(L._SYS_LANDLOCK_CREATE_RULESET),
        ctypes.cast(attr_buf, ctypes.c_void_p),
        ctypes.c_size_t(len(attr)), ctypes.c_uint32(0)))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        L._add_path_rule(libc, fd, os.path.realpath(workspace), L._fs_read_exec(),
                         permission=True)
        L._add_path_rule(libc, fd, os.path.realpath(tmp), handled, permission=True)
        dirs = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/usr/local", "/opt"]
        dirs.extend(python_dirs or [])
        core_dir = Path(panel_dir) / "core" if panel_dir else None
        if core_dir is not None and core_dir.is_dir():
            dirs.append(str(core_dir))
        for directory in dict.fromkeys(dirs):
            L._add_path_rule(libc, fd, directory, L._fs_read_exec(), permission=False)
        files = [
            "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
            "/etc/localtime", "/etc/passwd", "/etc/group", "/etc/nsswitch.conf",
            "/etc/hosts", "/etc/resolv.conf", "/etc/gai.conf", "/etc/services",
            "/etc/protocols", "/etc/ssl/certs", "/etc/ssl/openssl.cnf",
            "/etc/ca-certificates.conf", "/etc/alternatives", "/etc/terminfo",
            "/etc/timezone", "/etc/hostname",
            "/dev/null", "/dev/zero", "/dev/urandom", "/dev/random",
            "/usr/share/zoneinfo", "/usr/share/terminfo",
        ]
        for item in files:
            if not os.path.exists(item):
                continue
            if os.path.isdir(item):
                L._add_path_rule(libc, fd, item, L._fs_read_exec(), permission=False)
            else:
                access = L._FS_READ_FILE
                if item.startswith("/dev/"):
                    access |= L._FS_WRITE_FILE
                L._add_path_rule(libc, fd, item, access, permission=False)
        rc = int(libc.syscall(ctypes.c_long(L._SYS_LANDLOCK_RESTRICT_SELF),
                              ctypes.c_int(fd), ctypes.c_uint32(0)))
        if rc != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
        os.close(fd)
        fd = None
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        raise


def apply_worker(spec: Mapping[str, Any]) -> None:
    """worker 在导入 tools、读取请求前调用（TLH_SANDBOX_PLUGIN=core.sandbox.custom_linux）。"""
    profile = str(spec.get("profile") or "workspace").strip().lower()
    if profile not in ("workspace", "readonly"):
        raise OSError(f"自定义工具沙箱档案非法：{profile or '空'}")
    if profile == "readonly":
        workspace = str(spec.get("workspace") or "")
        tmp = str(spec.get("tmp") or "")
        if not workspace or not os.path.isdir(workspace):
            raise OSError("只读档案工作区不存在")
        if not tmp or not os.path.isdir(tmp):
            raise OSError("只读档案私有临时目录不存在")
        if not L._seccomp_available() or not L._SYSCALL_TABLE.get(L._TABLE_KEY):
            raise OSError("seccomp 不可用，无法提供只读档案的网络隔离")
        _apply_readonly_landlock(
            workspace, tmp, str(spec.get("panel_dir") or ""),
            [str(item) for item in (spec.get("python_dirs") or ()) if str(item)])
        L._apply_seccomp("L2")
    else:
        L._apply_worker(spec)
    _apply_memory_limit(int(spec.get("memory_mb") or 0))


def _plugin_env(tmp: str, spec: Any, readonly: bool) -> dict[str, str]:
    env = L._worker_env(tmp, spec)
    raw = json.loads(env.get("TLH_SANDBOX_SPEC") or "{}")
    raw["memory_mb"] = int(getattr(spec, "memory_mb", 0) or 0)
    if readonly:
        raw["profile"] = "readonly"
        raw["tmp"] = tmp
    env["TLH_SANDBOX_PLUGIN"] = "core.sandbox.custom_linux"
    env["TLH_SANDBOX_SPEC"] = json.dumps(raw, ensure_ascii=False)
    return env


def run(spec: Any) -> Mapping[str, Any]:
    """在 Linux 沙箱里运行一次 worker（只读档案或带内存配额的 workspace 档案）。"""
    level = str(spec.sandbox_level or "")
    if level not in ("L1", "L2", "L3"):
        raise SandboxError(f"Linux 沙箱不支持级别 {level}")
    ws = os.path.abspath(spec.workspace)
    if not os.path.isdir(ws):
        raise SandboxError(f"沙箱工作区不存在：{spec.workspace}")
    readonly = spec.profile == "readonly"
    if not readonly and level != "L1" and not L._seccomp_available():
        raise SandboxError("本机没有 seccomp，无法按 L2/L3 运行")
    if readonly:
        tmp = tempfile.mkdtemp(prefix=SANDBOX_TMP_PREFIX)
        if _within(tmp, ws):
            shutil.rmtree(tmp, ignore_errors=True)
            raise SandboxError(
                "只读档案私有临时目录必须位于工作区之外；当前 TEMP 落在工作区内，拒绝执行")
    else:
        tmp = tempfile.mkdtemp(prefix=SANDBOX_TMP_PREFIX, dir=ws)
    env = _plugin_env(tmp, spec, readonly)
    proc = None
    stdio: list[Any] = []
    try:
        req = json.dumps({
            "name": spec.tool, "args": dict(spec.args or {}),
            "permission": spec.permission, "workspace": ws,
        }, ensure_ascii=False).encode("utf-8") + b"\n"
        for _ in range(3):
            stdio.append(tempfile.TemporaryFile(dir=tmp))
        fin, fout, ferr = stdio
        fin.write(req)
        fin.seek(0)
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(WORKER)],
            cwd=ws, env=env, stdin=fin, stdout=fout, stderr=ferr,
            start_new_session=True, close_fds=True,
        )
        exited = L.wait_exited_unreaped(proc, max(1.0, float(spec.timeout)))
        if exited is False:
            L._kill_group(proc)
            L.wait_code(proc)
            raise SandboxError(f"沙箱执行超时（{spec.timeout:.0f}s）")
        if exited is True:
            L._kill_group(proc)
        L.wait_code(proc)
        fout.seek(0)
        ferr.seek(0)
        out = fout.read()
        err = ferr.read()
        parsed = L._parse_result(out or b"")
        if parsed is None:
            raise SandboxError(
                f"沙箱 worker 没有返回结果（exit={proc.returncode}）："
                + (err or b"").decode("utf-8", errors="replace")[-300:])
        if parsed.get("_sandbox_setup_error"):
            raise SandboxError(str(parsed.get("error") or "sandbox setup failed"))
        return parsed
    except SandboxError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SandboxError(f"Linux 沙箱启动失败：{type(exc).__name__}: {exc}") from exc
    finally:
        if proc is not None and proc.returncode is None:
            L._kill_group(proc)
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        for fh in stdio:
            try:
                fh.close()
            except OSError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


__all__ = ["apply_worker", "run"]
