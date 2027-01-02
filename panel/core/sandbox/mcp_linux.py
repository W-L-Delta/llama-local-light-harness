# -*- coding: utf-8 -*-
"""Linux 下 MCP stdio server 的真实沙箱启动。

隔离在 supervisor 进程里、exec 目标命令之前完成：Landlock 限定文件范围，
seccomp 拒绝外网系统调用，之后 ``os.execvpe`` 让目标进程直接继承 stdin/stdout
和全部限制。因此 server 及其子进程都无法在宿主侧落盘或联网。

MCP 的 seccomp 仍拒绝网络，但放行 ``AF_UNIX`` 的 ``socketpair`` 以及连接/
已配对 socket 上的空地址 ``sendto``/``recvfrom``（只允许本地自管道，
``connect``/``bind``/带地址发送与 ``sendmsg``/``recvmsg`` 仍被拒绝），以便
asyncio 等运行时建立并读写自唤醒管道。这是 MCP 专用策略，不改变
HOST_TOOLS 的 L2 过滤器。
"""
from __future__ import annotations

import ctypes
import errno
import json
import os
import queue
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from . import linux as L
from .contract import SANDBOX_TMP_PREFIX, SandboxError

EXEC = Path(__file__).with_name("mcp_linux_exec.py").resolve()


def _within(child: str, root: str) -> bool:
    try:
        c = os.path.normcase(os.path.realpath(child))
        r = os.path.normcase(os.path.realpath(root))
        return c == r or c.startswith(r + os.sep)
    except (OSError, ValueError):
        return False


def probe() -> tuple[bool, str]:
    abi = L._landlock_abi()
    if abi < 1:
        return False, "当前内核没有 Landlock（需要 5.13+ 或未启用）"
    if not L._seccomp_available() or not L._SYSCALL_TABLE.get(L._TABLE_KEY):
        return False, "seccomp 不可用或当前架构尚无网络拒绝表，无法提供 MCP 禁网"
    return True, ""


def _workspace_access(profile: str, handled: int) -> int:
    """read 只给读+执行；write 给平台支持的全部工作区权限。"""
    return handled if profile == "write" else L._fs_read_exec()


def _apply_landlock(profile: str, roots: list[str], tmp: str,
                    python_dirs: list[str]) -> None:
    libc = L._libc()
    abi = L._landlock_abi()
    if abi < 1:
        raise OSError("Landlock 不可用")
    if L._prctl(libc, L._PR_SET_NO_NEW_PRIVS, 1) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    handled = L._fs_all(abi)
    if abi >= 4:
        attr = struct.pack("QQ", handled, 0)
    else:
        attr = struct.pack("Q", handled)
    attr_buf = ctypes.create_string_buffer(attr)
    fd = int(libc.syscall(
        ctypes.c_long(L._SYS_LANDLOCK_CREATE_RULESET),
        ctypes.cast(attr_buf, ctypes.c_void_p),
        ctypes.c_size_t(len(attr)), ctypes.c_uint32(0)))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        workspace_access = _workspace_access(profile, handled)
        for root in roots:
            L._add_path_rule(libc, fd, os.path.realpath(root), workspace_access,
                             permission=True)
        # 私有临时目录：read 档案下这是唯一可写位置，read/write 都不暴露宿主 TEMP。
        L._add_path_rule(libc, fd, os.path.realpath(tmp), handled, permission=True)
        dirs = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/usr/local", "/opt"]
        dirs.extend(python_dirs or [])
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


def _mcp_seccomp_program(table: Mapping[str, int], blocked: list[int]) -> list:
    """构建 MCP 专用过滤器：拒绝外网，但允许本地 AF_UNIX 自管道。"""
    ins = [
        L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 4),
        L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, L._AUDIT_ARCH or 0, jt=1, jf=0),
        L._bpf_insn(L._BPF_RET | L._BPF_K, L._SECCOMP_RET_ERRNO | errno.EPERM),
        L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 0),
        L._bpf_insn(L._BPF_JMP | L._BPF_JSET | L._BPF_K, L._X32_SYSCALL_BIT, jt=0, jf=0),
    ]
    x32_at = len(ins) - 1
    denied = sorted(set(blocked))
    specials = [table[name] for name in ("socket", "socketpair")
                if name in table and table[name] in denied]
    addr_specials = [table[name] for name in ("sendto", "recvfrom")
                     if name in table and table[name] in denied]
    local_meta = {table[name] for name in (
        "shutdown", "getsockname", "getpeername", "setsockopt", "getsockopt")
        if name in table and table[name] in denied}
    fixed = [nr for nr in denied if nr not in specials
             and nr not in addr_specials and nr not in local_meta]
    for nr in specials:
        # 命中 socket/socketpair：读 seccomp_data.args[0]（domain），仅 AF_UNIX=1 放行。
        ins.append(L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, nr, jt=0, jf=3))
        ins.append(L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 16))
        ins.append(L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, 1, jt=1, jf=0))
        ins.append(L._bpf_insn(L._BPF_RET | L._BPF_K, L._SECCOMP_RET_ERRNO | errno.EPERM))
    for nr in addr_specials:
        # 命中 sendto/recvfrom：只有地址参数为空指针（已连接/已配对 socket）才放行。
        ins.append(L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, nr, jt=0, jf=5))
        ins.append(L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 48))
        ins.append(L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, 0, jt=0, jf=2))
        ins.append(L._bpf_insn(L._BPF_LD | L._BPF_W | L._BPF_ABS, 52))
        ins.append(L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, 0, jt=1, jf=0))
        ins.append(L._bpf_insn(L._BPF_RET | L._BPF_K, L._SECCOMP_RET_ERRNO | errno.EPERM))
    compare_at = []
    for nr in fixed:
        ins.append(L._bpf_insn(L._BPF_JMP | L._BPF_JEQ | L._BPF_K, nr, jt=0, jf=0))
        compare_at.append(len(ins) - 1)
    ins.append(L._bpf_insn(L._BPF_RET | L._BPF_K, L._SECCOMP_RET_ALLOW))
    deny_at = len(ins)
    ins.append(L._bpf_insn(L._BPF_RET | L._BPF_K, L._SECCOMP_RET_ERRNO | errno.EPERM))
    if deny_at - x32_at - 1 > 0xFF:
        raise ValueError("blocked syscall 过多：经典 BPF 跳转偏移只有 8 位")
    ins[x32_at].jt = deny_at - x32_at - 1
    for idx in compare_at:
        ins[idx].jt = deny_at - idx - 1
    return ins


def _apply_mcp_seccomp() -> None:
    table = L._SYSCALL_TABLE.get(L._TABLE_KEY)
    if not table:
        raise OSError(f"seccomp 不支持当前架构：{L._ARCH}")
    libc = L._libc()
    insns = _mcp_seccomp_program(table, L._blocked_syscalls("L2"))
    if L._prctl(libc, L._PR_SET_NO_NEW_PRIVS, 1) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    arr = (L._SockFilter * len(insns))(*insns)
    fprog = L._SockFprog(len=len(insns), filter=arr)
    if L._prctl(libc, L._PR_SET_SECCOMP, L._SECCOMP_MODE_FILTER,
                ctypes.addressof(fprog)) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_SECCOMP)")


def apply_worker(spec: Mapping[str, Any]) -> None:
    profile = str(spec.get("profile") or "").strip().lower()
    if profile not in ("read", "write"):
        raise OSError(f"MCP 沙箱档案非法：{profile or '空'}")
    roots = [str(x) for x in (spec.get("workspace_roots") or ()) if str(x)]
    tmp = str(spec.get("tmp") or "")
    if not roots or not all(os.path.isdir(root) for root in roots):
        raise OSError("MCP 沙箱 workspace_roots 不存在")
    if not tmp or not os.path.isdir(tmp):
        raise OSError("MCP 沙箱私有临时目录不存在")
    if not L._seccomp_available():
        raise OSError("seccomp 不可用，无法提供 MCP 禁网")
    _apply_landlock(profile, roots, tmp,
                    [str(x) for x in (spec.get("python_dirs") or ()) if str(x)])
    _apply_mcp_seccomp()


def _python_dirs() -> list[str]:
    out: list[str] = []
    for item in (sys.base_prefix, sys.prefix, str(Path(sys.executable).parent)):
        if item and os.path.isdir(item) and os.path.abspath(item) not in out:
            out.append(os.path.abspath(item))
    return out


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            proc.kill()
        except OSError:
            pass


def _read_ready(proc: subprocess.Popen, timeout: float = 15.0) -> bytes:
    box: queue.Queue = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            box.put(proc.stdout.readline())
        except Exception as exc:  # noqa: BLE001
            box.put(exc)

    thread = threading.Thread(target=run, name="mcp-sandbox-ready", daemon=True)
    thread.start()
    try:
        item = box.get(timeout=timeout)
    except queue.Empty as exc:
        raise SandboxError("MCP 沙箱启动器未在限定时间内就绪") from exc
    if isinstance(item, BaseException):
        raise SandboxError(f"MCP 沙箱启动器读取失败：{type(item).__name__}: {item}") from item
    return bytes(item or b"")


class _LinuxSandboxProcess:
    """包装 Popen：保留不回收的 waitid 查询，收尾时先 killpg 再 wait。"""

    def __init__(self, proc: subprocess.Popen, tmp: str):
        self._proc = proc
        self._tmp = tmp
        self._exit_code: int | None = None
        self._reaped = False
        self._released = False
        self._lock = threading.RLock()

    @property
    def stdin(self):
        return self._proc.stdin

    @property
    def stdout(self):
        return self._proc.stdout

    @property
    def stderr(self):
        return self._proc.stderr

    @property
    def pid(self) -> int:
        return int(self._proc.pid)

    @property
    def returncode(self) -> int | None:
        if self._exit_code is not None:
            return self._exit_code
        return self._proc.returncode

    def poll(self) -> int | None:
        with self._lock:
            if self._exit_code is not None:
                return self._exit_code
            try:
                info = os.waitid(os.P_PID, self._proc.pid,
                                 os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                info = None
            if info is None:
                return None
            code = int(getattr(info, "si_status", 0) or 0)
            if getattr(info, "si_code", None) != os.CLD_EXITED:
                code = -code
            self._exit_code = code
            return code

    def wait(self, timeout: float | None = None) -> int:
        with self._lock:
            if self._reaped:
                return int(self._exit_code or 0)
            deadline = (None if timeout is None
                        else time.monotonic() + max(0.0, float(timeout)))
            while self.poll() is None:
                if deadline is not None and time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(self._proc.args, timeout)
                time.sleep(0.02)
            # 进程已退出但尚未回收（僵尸仍占进程组号）：先收掉同组残留进程再 wait。
            self.terminate_tree()
            code = int(self._proc.wait())
            self._exit_code = code
            self._reaped = True
            self.release()
            return code

    def terminate_tree(self) -> None:
        with self._lock:
            if self._reaped:
                return
            try:
                os.killpg(self._proc.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass

    def kill(self) -> None:
        try:
            self._proc.kill()
        except OSError:
            pass

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            shutil.rmtree(self._tmp, ignore_errors=True)


def spawn(plan: Any) -> _LinuxSandboxProcess:
    roots = [os.path.abspath(str(x)) for x in (plan.workspace_roots or ()) if str(x)]
    if not roots or not all(os.path.isdir(root) for root in roots):
        raise SandboxError("MCP 沙箱 workspace_roots 不存在")
    tmp = ""
    try:
        # 私有 temp 独立于工作区，避免 read 档案借 temp 获得工作区内子目录的写权限。
        tmp = tempfile.mkdtemp(prefix=SANDBOX_TMP_PREFIX)
        if any(_within(tmp, root) for root in roots):
            raise SandboxError(
                "MCP 私有临时目录必须位于工作区之外；当前 TMPDIR 落在 workspace_roots 内，拒绝启动")
        env = {str(k): str(v) for k, v in dict(plan.env or {}).items()}
        env["HOME"] = tmp
        env["TMPDIR"] = tmp
        env["TMP"] = tmp
        env["TEMP"] = tmp
        env.setdefault("PATH", os.pathsep.join([
            str(Path(sys.executable).parent), "/usr/local/bin", "/usr/bin", "/bin"]))
        env["PYTHONUTF8"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["TLH_MCP_SANDBOX_SPEC"] = json.dumps({
            "argv": [str(a) for a in (plan.argv or ())],
            "profile": plan.profile,
            "workspace_roots": roots,
            "tmp": tmp,
            "python_dirs": _python_dirs(),
        }, ensure_ascii=False)
        cwd = os.path.abspath(plan.cwd) if plan.cwd else roots[0]
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(EXEC)], cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0, start_new_session=True, close_fds=True)
    except Exception as exc:
        raise SandboxError(f"Linux MCP 沙箱启动失败：{type(exc).__name__}: {exc}") from exc
    try:
        line = _read_ready(proc)
        try:
            ready = json.loads(line.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise SandboxError("MCP 沙箱启动器返回了非法就绪信息") from exc
        if not isinstance(ready, dict) or not ready.get("tlh_mcp_ready"):
            detail = ""
            if isinstance(ready, dict):
                detail = str(ready.get("error") or "")
            raise SandboxError("MCP 沙箱未能建立隔离：" + (detail or "启动器拒绝就绪"))
        return _LinuxSandboxProcess(proc, tmp)
    except Exception:
        _kill_group(proc)
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
        raise
