# -*- coding: utf-8 -*-
"""Linux 原生沙箱适配器：Landlock（文件）+ seccomp-bpf（网络/系统调用）。

实现仍只有“调用内核原生隔离”的薄封装：文件边界由 Landlock 强制、网络与危险
系统调用由 seccomp 强制。没有自研沙箱引擎，也不引入 Docker/bwrap。
L1 只做 Landlock 文件隔离（seccomp 只拒绝 setsid/setpgid）；L2 = L1 + seccomp
网络拒绝 + io_uring/ptrace/process_vm 加固；L3 = L2 + 额外 seccomp 拒绝表。
已安装的 seccomp 过滤器统一拒绝 x32 ABI 系统调用号（__X32_SYSCALL_BIT）。
"""
from __future__ import annotations

import ctypes
import errno
import json
import os
import platform
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from .contract import ProbeResult, RunSpec, SandboxError, SANDBOX_TMP_PREFIX

WORKER = Path(__file__).with_name("worker.py").resolve()
PANEL_DIR = Path(__file__).resolve().parents[2]

_ARCH = platform.machine().lower()
_AUDIT_ARCH = {"x86_64": 0xC000003E, "amd64": 0xC000003E}.get(_ARCH)
_TABLE_KEY = "x86_64" if _ARCH in ("x86_64", "amd64") else _ARCH
_SYSCALL_TABLE = {
    "x86_64": {
        "socket": 41, "connect": 42, "accept": 43, "sendto": 44, "recvfrom": 45,
        "sendmsg": 46, "recvmsg": 47, "shutdown": 48, "bind": 49, "listen": 50,
        "getsockname": 51, "getpeername": 52, "socketpair": 53, "setsockopt": 54,
        "getsockopt": 55, "setsid": 112, "setpgid": 109, "ptrace": 101,
        "mount": 165, "umount2": 166, "pivot_root": 155, "chroot": 161,
        "unshare": 272, "setns": 308, "keyctl": 250, "add_key": 248,
        "request_key": 249, "bpf": 321, "perf_event_open": 298, "userfaultfd": 323,
        "reboot": 169, "kexec_load": 246, "kexec_file_load": 320,
        "init_module": 175, "finit_module": 313, "delete_module": 176,
        "open_by_handle_at": 304, "name_to_handle_at": 303,
        "process_vm_readv": 310, "process_vm_writev": 311,
        "setuid": 105, "setgid": 106, "setreuid": 113, "setregid": 114,
        "setresuid": 117, "setresgid": 119, "setfsuid": 122, "setfsgid": 123,
        "capset": 126, "acct": 163, "swapon": 167, "swapoff": 168,
        "sethostname": 170, "setdomainname": 171, "iopl": 172, "ioperm": 173,
        "personality": 135, "syslog": 103, "vhangup": 153, "uselib": 134,
        "modify_ldt": 154, "pidfd_send_signal": 424, "io_uring_setup": 425,
        "io_uring_enter": 426, "io_uring_register": 427, "open_tree": 428,
        "move_mount": 429, "fsopen": 430, "fsconfig": 431, "fsmount": 432,
        "fspick": 433, "pidfd_open": 434, "clone3": 435, "pidfd_getfd": 438,
        "process_madvise": 440, "process_mrelease": 448,
        "accept4": 288, "recvmmsg": 299, "sendmmsg": 307,
    },
}
_NET_SYSCALLS = (
    "socket", "socketpair", "connect", "accept", "accept4", "bind", "listen",
    "sendto", "recvfrom", "sendmsg", "recvmsg", "sendmmsg", "recvmmsg",
    "shutdown", "getsockname", "getpeername", "setsockopt", "getsockopt",
)
_GROUP_HARDENING = ("setsid", "setpgid")
# L2 起额外加固：io_uring 的 SQE 操作码对 seccomp 不可见（可绕过网络拒绝表）；
# ptrace / process_vm_* 可跨进程读写内存，绕过 Landlock 的路径边界。
_L2_HARDENING = (
    "io_uring_setup", "io_uring_enter", "io_uring_register",
    "ptrace", "process_vm_readv", "process_vm_writev",
)
# L3 额外拒绝表。注意：clone3(435) 有意不列入 —— glibc 的 fork/线程只在 clone3
# 返回 ENOSYS 时回退到 clone；seccomp 返回 EPERM 会直接让创建进程/线程失败。
# clone3 会继承已安装的 seccomp/Landlock，且 L3 已拦 unshare/setns/mount 等，
# 故 L3 有意保留 clone3 可用，作为已知残余面（不要在未评估 glibc 回退语义前禁用它）。
_L3_DANGEROUS = (
    "ptrace", "process_vm_readv", "process_vm_writev", "mount", "umount2",
    "pivot_root", "chroot", "unshare", "setns", "keyctl", "add_key",
    "request_key", "bpf", "perf_event_open", "userfaultfd", "reboot",
    "kexec_load", "kexec_file_load", "init_module", "finit_module",
    "delete_module", "open_by_handle_at", "name_to_handle_at", "setuid",
    "setgid", "setreuid", "setregid", "setresuid", "setresgid", "setfsuid",
    "setfsgid", "capset", "acct", "swapon", "swapoff", "sethostname",
    "setdomainname", "iopl", "ioperm", "personality", "syslog", "vhangup",
    "uselib", "modify_ldt", "io_uring_setup", "io_uring_enter",
    "io_uring_register", "open_tree", "move_mount", "fsopen", "fsconfig",
    "fsmount", "fspick", "process_mrelease", "pidfd_send_signal",
    "pidfd_open", "pidfd_getfd", "process_madvise",
)

# Landlock syscall numbers (generic Linux syscall numbers for the current arches)
_SYS_LANDLOCK_CREATE_RULESET = 444
_SYS_LANDLOCK_ADD_RULE = 445
_SYS_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_PR_GET_SECCOMP = 21
_SECCOMP_MODE_FILTER = 2
_O_PATH = getattr(os, "O_PATH", 0o10000000)

_FS_EXECUTE = 1 << 0
_FS_WRITE_FILE = 1 << 1
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_FS_REMOVE_DIR = 1 << 4
_FS_REMOVE_FILE = 1 << 5
_FS_MAKE_CHAR = 1 << 6
_FS_MAKE_DIR = 1 << 7
_FS_MAKE_REG = 1 << 8
_FS_MAKE_SOCK = 1 << 9
_FS_MAKE_FIFO = 1 << 10
_FS_MAKE_BLOCK = 1 << 11
_FS_MAKE_SYM = 1 << 12
_FS_REFER = 1 << 13
_FS_TRUNCATE = 1 << 14
_FS_READ = _FS_READ_FILE | _FS_READ_DIR
_FS_WRITE = (_FS_WRITE_FILE | _FS_REMOVE_DIR | _FS_REMOVE_FILE | _FS_MAKE_CHAR
             | _FS_MAKE_DIR | _FS_MAKE_REG | _FS_MAKE_SOCK | _FS_MAKE_FIFO
             | _FS_MAKE_BLOCK | _FS_MAKE_SYM)
_FS_ALL_V1 = _FS_READ | _FS_WRITE | _FS_EXECUTE

# seccomp / BPF constants
_BPF_LD = 0x00
_BPF_W = 0x00
_BPF_ABS = 0x20
_BPF_JMP = 0x05
_BPF_JEQ = 0x10
_BPF_JSET = 0x40
_BPF_K = 0x00
_BPF_RET = 0x06
_SECCOMP_RET_ALLOW = 0x7FFF0000
_SECCOMP_RET_ERRNO = 0x00050000
_X32_SYSCALL_BIT = 0x40000000


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8),
                ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    libc.prctl.restype = ctypes.c_int
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
                          ctypes.c_ulong, ctypes.c_ulong]
    return libc


def _prctl(libc, option: int, a2: int = 0, a3: int = 0, a4: int = 0, a5: int = 0) -> int:
    return int(libc.prctl(option, a2, a3, a4, a5))


def _landlock_abi() -> int:
    try:
        libc = _libc()
        abi = int(libc.syscall(ctypes.c_long(_SYS_LANDLOCK_CREATE_RULESET),
                               ctypes.c_void_p(0), ctypes.c_size_t(0),
                               ctypes.c_uint32(_LANDLOCK_CREATE_RULESET_VERSION)))
        return abi if abi > 0 else 0
    except Exception:  # noqa: BLE001
        return 0


def _seccomp_available() -> bool:
    try:
        libc = _libc()
        return _prctl(libc, _PR_GET_SECCOMP) >= 0
    except Exception:  # noqa: BLE001
        return False


def _fs_all(abi: int) -> int:
    access = _FS_ALL_V1
    if abi >= 2:
        access |= _FS_REFER
    if abi >= 3:
        access |= _FS_TRUNCATE
    return access


def _fs_read_exec() -> int:
    return _FS_READ | _FS_EXECUTE


def _path_beneath_attr(access: int, parent_fd: int) -> bytes:
    """打包 struct landlock_path_beneath_attr 的 16 字节对齐布局。

    字段：allowed_access（u64，偏移 0）、parent_fd（s32，偏移 8）、尾部 4 字节显式补零。
    内核 UAPI 声明为 packed（只读前 12 字节），两种视图的字段偏移一致；补齐到
    自然对齐的 16 字节后，尾部是确定的零值而不是未定义内存。
    """
    return struct.pack("Qi4x", access, parent_fd)


def _add_path_rule(libc, ruleset_fd: int, path: str, access: int,
                   *, permission: bool = True) -> None:
    if not path or not os.path.exists(path):
        return
    pfd = None
    try:
        pfd = os.open(path, _O_PATH | getattr(os, "O_CLOEXEC", 0))
        attr = _path_beneath_attr(access, pfd)
        buf = ctypes.create_string_buffer(attr)
        rc = int(libc.syscall(
            ctypes.c_long(_SYS_LANDLOCK_ADD_RULE),
            ctypes.c_int(ruleset_fd),
            ctypes.c_int(_LANDLOCK_RULE_PATH_BENEATH),
            ctypes.cast(buf, ctypes.c_void_p),
            ctypes.c_uint32(0),
        ))
        if rc < 0:
            exc = OSError(ctypes.get_errno(), f"landlock_add_rule({path})")
            if permission:
                raise exc
    finally:
        if pfd is not None:
            os.close(pfd)


def _apply_landlock(level: str, workspace: str, panel_dir: Path,
                    python_dirs: list[str]) -> None:
    libc = _libc()
    abi = _landlock_abi()
    if abi < 1:
        raise OSError("Landlock 不可用")
    if _prctl(libc, _PR_SET_NO_NEW_PRIVS, 1) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    handled = _fs_all(abi)
    if abi >= 4:
        attr = struct.pack("QQ", handled, 0)
    else:
        attr = struct.pack("Q", handled)
    attr_buf = ctypes.create_string_buffer(attr)
    fd = int(libc.syscall(ctypes.c_long(_SYS_LANDLOCK_CREATE_RULESET),
                          ctypes.cast(attr_buf, ctypes.c_void_p),
                          ctypes.c_size_t(len(attr)), ctypes.c_uint32(0)))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    ws = os.path.realpath(workspace)
    try:
        # 工作区：全部支持的 FS 权限（read/write/execute/truncate/refer...）
        _add_path_rule(libc, fd, ws, handled, permission=True)
        # 运行库/系统二进制：只读+可执行；/usr 通常覆盖 /bin、/lib 的符号链接目标。
        dirs = ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32",
                "/usr/local"]
        dirs.extend(python_dirs or [])
        # 注：panel/core 只允许只读，供 worker 运行期再 import core.patch/core.todo；
        # panel 的 data/backups/配置不在这里，默认拒绝。
        core_dir = Path(panel_dir) / "core"
        if core_dir.is_dir():
            dirs.append(str(core_dir))
        for d in dict.fromkeys(dirs):
            _add_path_rule(libc, fd, d, _fs_read_exec(), permission=False)
        # 运行所需的最小 /etc 文件（不要整个 /etc，避免读到凭据）。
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
        for f in files:
            if not os.path.exists(f):
                continue
            if os.path.isdir(f):
                _add_path_rule(libc, fd, f, _fs_read_exec(), permission=False)
            else:
                # /dev/null 等需要写；其余文件只读。
                acc = _FS_READ_FILE | (_FS_WRITE_FILE if f.startswith("/dev/") else 0)
                _add_path_rule(libc, fd, f, acc, permission=False)
        rc = int(libc.syscall(ctypes.c_long(_SYS_LANDLOCK_RESTRICT_SELF),
                              ctypes.c_int(fd), ctypes.c_uint32(0)))
        if rc != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
        # 规则集 fd 只在创建/限制时使用；限制生效后关掉不撤销规则。
        os.close(fd)
        fd = None
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        raise


def _bpf_insn(code: int, k: int, jt: int = 0, jf: int = 0) -> _SockFilter:
    return _SockFilter(code=code, jt=jt, jf=jf, k=k)


def _seccomp_program(blocked: list[int]) -> list[_SockFilter]:
    """sock_filter 程序：校验 arch、拒绝 x32 ABI、命中 blocked 返回 EPERM，其余允许。

    指令布局（下标从 0 起）：
      0: LD W ABS 4                  ; seccomp_data.arch
      1: JEQ AUDIT_ARCH jt=1 jf=0    ; 正确 arch 跳到 3，否则落到 2
      2: RET ERRNO|EPERM             ; 非本架构一律拒绝
      3: LD W ABS 0                  ; seccomp_data.nr
      4: JSET __X32_SYSCALL_BIT jt=deny ; x32 ABI 号（bit 30）直接拒绝
      5..: JEQ nr_i jt=deny jf=0     ; 黑名单比较（补丁回填到 deny）
      allow_at: RET ALLOW
      deny_at:  RET ERRNO|EPERM
    """
    ins = [
        _bpf_insn(_BPF_LD | _BPF_W | _BPF_ABS, 4),
        _bpf_insn(_BPF_JMP | _BPF_JEQ | _BPF_K, _AUDIT_ARCH or 0, jt=1, jf=0),
        _bpf_insn(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | errno.EPERM),
        _bpf_insn(_BPF_LD | _BPF_W | _BPF_ABS, 0),
        _bpf_insn(_BPF_JMP | _BPF_JSET | _BPF_K, _X32_SYSCALL_BIT, jt=0, jf=0),
    ]
    x32_at = len(ins) - 1
    compare_at = []
    for nr in sorted(set(blocked)):
        ins.append(_bpf_insn(_BPF_JMP | _BPF_JEQ | _BPF_K, nr, jt=0, jf=0))
        compare_at.append(len(ins) - 1)
    ins.append(_bpf_insn(_BPF_RET | _BPF_K, _SECCOMP_RET_ALLOW))
    deny_at = len(ins)
    ins.append(_bpf_insn(_BPF_RET | _BPF_K, _SECCOMP_RET_ERRNO | errno.EPERM))
    # jt/jf 是 uint8；黑名单增长到 250+ 时共享 deny 目标会溢出，显式报错而不是静默截断。
    if deny_at - x32_at - 1 > 0xFF:
        raise ValueError("blocked syscall 过多：经典 BPF 跳转偏移只有 8 位")
    ins[x32_at].jt = deny_at - x32_at - 1
    for idx in compare_at:
        ins[idx].jt = deny_at - idx - 1
    return ins


def _blocked_syscalls(level: str) -> list[int]:
    """按级别返回原生 x86_64 拒绝号；x32 号由 _seccomp_program 按位统一拒绝。"""
    table = _SYSCALL_TABLE.get(_TABLE_KEY, {})
    names: list[str] = []
    if level in ("L2", "L3"):
        names.extend(_NET_SYSCALLS)
        names.extend(_L2_HARDENING)
    if level in ("L1", "L2", "L3"):
        names.extend(_GROUP_HARDENING)
    if level == "L3":
        names.extend(_L3_DANGEROUS)
    return [table[n] for n in dict.fromkeys(names) if n in table]


def _apply_seccomp(level: str) -> None:
    table = _SYSCALL_TABLE.get(_TABLE_KEY)
    if not table:
        if level in ("L2", "L3"):
            raise OSError(f"seccomp 不支持当前架构：{_ARCH}")
        return
    libc = _libc()
    blocked = _blocked_syscalls(level)
    if not blocked:
        return
    if _prctl(libc, _PR_SET_NO_NEW_PRIVS, 1) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
    insns = _seccomp_program(blocked)
    arr = (_SockFilter * len(insns))(*insns)
    fprog = _SockFprog(len=len(insns), filter=arr)
    if _prctl(libc, _PR_SET_SECCOMP, _SECCOMP_MODE_FILTER,
              ctypes.addressof(fprog)) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_SECCOMP)")


def _apply_worker(spec: Mapping[str, Any]) -> None:
    level = str(spec.get("level") or "L1")
    workspace = str(spec.get("workspace") or "")
    if not workspace or not os.path.isdir(workspace):
        raise OSError(f"workspace 不存在：{workspace}")
    seccomp_ok = _seccomp_available()
    if level in ("L2", "L3") and not seccomp_ok:
        raise OSError("seccomp 不可用，无法提供网络隔离")
    # 先 Landlock 文件边界（内部会设 no_new_privs），再 seccomp。
    _apply_landlock(level, workspace, Path(spec.get("panel_dir") or PANEL_DIR),
                    list(spec.get("python_dirs") or []))
    if seccomp_ok:
        _apply_seccomp(level)
    elif level == "L1":
        # L1 不要求 seccomp；没有它仍然只做文件隔离。
        pass


def apply_worker(spec: Mapping[str, Any]) -> None:
    """worker 在导入 tools、读取请求前调用（由 worker 的 TLH_SANDBOX_PLUGIN 指定）。"""
    _apply_worker(spec)


def _worker_env(tmp: str, spec: RunSpec) -> dict[str, str]:
    python_bin = str(Path(sys.executable).parent)
    path = os.pathsep.join([python_bin, "/usr/local/bin", "/usr/bin", "/bin",
                            "/usr/local/sbin", "/usr/sbin", "/sbin"])
    return {
        "PATH": path,
        "HOME": tmp,
        "TMPDIR": tmp,
        "TMP": tmp,
        "TEMP": tmp,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TLH_SANDBOX_PLUGIN": "core.sandbox.linux",
        "TLH_SANDBOX_SPEC": json.dumps({
            "level": spec.sandbox_level,
            "workspace": os.path.abspath(spec.workspace),
            "panel_dir": str(PANEL_DIR),
            "python_dirs": [str(Path(sys.base_prefix)), str(Path(sys.prefix)),
                            str(Path(sys.executable).parent)],
        }, ensure_ascii=False),
    }


def _parse_result(stdout: bytes) -> dict[str, Any] | None:
    text = stdout.decode("utf-8", errors="replace")
    for line in reversed([x for x in text.splitlines() if x.strip()]):
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def wait_exited_unreaped(proc: subprocess.Popen, timeout: float) -> bool | None:
    """等子进程退出但暂不回收（waitid + WNOWAIT），让 PID/进程组号在 killpg 前不复用。

    返回 True=已退出且仍未被回收（调用方可先 killpg 再 wait）；False=等待超时；
    None=已被别处回收（PID 可能已复用，不得再 killpg）。
    """
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            info = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return None
        if info is not None:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(remaining, 0.02))


def wait_code(proc: subprocess.Popen, timeout: float = 5.0) -> int:
    """wait 回收子进程并返回退出码；等待超时回 -9（与原调用点的兜底一致）。"""
    try:
        return int(proc.wait(timeout=timeout))
    except subprocess.TimeoutExpired:
        return -9


class LinuxBackend:
    name = "linux_landlock_seccomp"

    def probe(self) -> ProbeResult:
        abi = _landlock_abi()
        seccomp_ok = _seccomp_available() and bool(_SYSCALL_TABLE.get(_TABLE_KEY))
        reasons: dict[str, str] = {}
        features = {
            "fs_isolation": abi >= 1,
            "net_isolation": seccomp_ok,
            "privilege_hardening": seccomp_ok,
        }
        if not features["fs_isolation"]:
            reasons["fs_isolation"] = "当前内核没有 Landlock（需要 5.13+ 或未启用）"
        if not features["net_isolation"]:
            reasons["net_isolation"] = "seccomp 不可用或当前架构尚无过滤表"
        if not features["privilege_hardening"]:
            reasons["privilege_hardening"] = "seccomp 不可用或当前架构尚无过滤表"
        return ProbeResult(
            backend=self.name, features=features, reasons=reasons,
            details={"landlock_abi": str(abi), "arch": _ARCH,
                     "mechanism": "Landlock FS + seccomp network/syscall"},
        )

    def run(self, spec: RunSpec) -> Mapping[str, Any]:
        if spec.sandbox_level not in ("L1", "L2", "L3"):
            raise SandboxError(f"Linux 沙箱不支持级别 {spec.sandbox_level}")
        if spec.profile == "readonly" or int(getattr(spec, "memory_mb", 0) or 0) > 0:
            from .custom_linux import run as run_custom
            return run_custom(spec)
        if spec.sandbox_level != "L1" and not _seccomp_available():
            raise SandboxError("本机没有 seccomp，无法按 L2/L3 运行")
        ws = os.path.abspath(spec.workspace)
        if not os.path.isdir(ws):
            raise SandboxError(f"沙箱工作区不存在：{spec.workspace}")
        tmp = tempfile.mkdtemp(prefix=SANDBOX_TMP_PREFIX, dir=ws)
        env = _worker_env(tmp, spec)
        proc = None
        stdio: list[Any] = []
        try:
            req = json.dumps({
                "name": spec.tool, "args": dict(spec.args or {}),
                "permission": spec.permission, "workspace": ws,
            }, ensure_ascii=False).encode("utf-8") + b"\n"
            # stdio 用临时文件而不是 communicate()：communicate 返回前就会 wait 回收 worker，
            # 之后的 killpg 存在 PID 复用竞态。这里先 waitid(WNOWAIT) 确认 worker 退出
            # （僵尸仍占着进程组号），killpg 收尾残留孙进程后再 wait 回收；临时文件也
            # 避免了写大请求 / 读大输出时的管道死锁。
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
            exited = wait_exited_unreaped(proc, max(1.0, float(spec.timeout)))
            if exited is False:
                _kill_group(proc)
                wait_code(proc)
                raise SandboxError(f"沙箱执行超时（{spec.timeout:.0f}s）")
            if exited is True:
                # worker 已退出但尚未回收（僵尸仍占着进程组号）：先终止进程组再 wait。
                _kill_group(proc)
            wait_code(proc)
            fout.seek(0)
            ferr.seek(0)
            out = fout.read()
            err = ferr.read()
            parsed = _parse_result(out or b"")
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
                # 未回收就还占着 PID/进程组号：先 killpg 再回收（不要先 poll()，它会回收）。
                _kill_group(proc)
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
