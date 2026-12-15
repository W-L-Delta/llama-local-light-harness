# -*- coding: utf-8 -*-
"""Windows 原生沙箱适配器：AppContainer + 工作区 ACL + 受限 worker。

只做原生实现：Windows AppContainer 是安全边界；Job Object 只负责收尸/资源，
不当作隔离。L3（更严格的 LPAC）待接入前只报告 fs/net 能力，由 core 降级提示。
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import msvcrt
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from ctypes import wintypes
from typing import Any, Mapping

from .contract import ProbeResult, RunSpec, SandboxError

WORKER = Path(__file__).with_name("worker.py").resolve()
PANEL_DIR = Path(__file__).resolve().parents[2]

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_userenv = ctypes.WinDLL("userenv", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_ole32 = ctypes.WinDLL("ole32")

# ---- Win32 constants ----
HRESULT_ALREADY_EXISTS = 0x800700B7
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NO_WINDOW = 0x08000000
CREATE_SUSPENDED = 0x00000004
STARTF_USESTDHANDLES = 0x00000100
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY = 0x0002000F
PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT = 0x00000001
WAIT_TIMEOUT = 0x00000102
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
ACTIVE_PROCESS_LIMIT = 64

_CAPABILITY_SIDS = {
    "internetClient": "S-1-15-3-1",
    "internetClientServer": "S-1-15-3-2",
    "privateNetworkClientServer": "S-1-15-3-3",
}
_NETWORK_CAPS = ("internetClient", "internetClientServer", "privateNetworkClientServer")


class _SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.POINTER(_SID_AND_ATTRIBUTES)),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPCWSTR),
        ("lpDesktop", wintypes.LPCWSTR), ("lpTitle", wintypes.LPCWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


# ---- prototypes ----
_userenv.CreateAppContainerProfile.argtypes = [
    wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
    wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
]
_userenv.CreateAppContainerProfile.restype = ctypes.c_long
_userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
_userenv.DeleteAppContainerProfile.restype = ctypes.c_long
_userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
    wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
]
_userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
_advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
_advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
_advapi32.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
_advapi32.ConvertStringSidToSidW.restype = wintypes.BOOL
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None
_kernel32.LocalFree.argtypes = [ctypes.c_void_p]
_kernel32.LocalFree.restype = ctypes.c_void_p
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_kernel32.GetExitCodeProcess.restype = wintypes.BOOL
_kernel32.InitializeProcThreadAttributeList.argtypes = [
    ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t),
]
_kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
_kernel32.UpdateProcThreadAttribute.argtypes = [
    ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
]
_kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
_kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
_kernel32.DeleteProcThreadAttributeList.restype = None
_kernel32.CreateProcessW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
    wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
    ctypes.c_void_p, ctypes.POINTER(_PROCESS_INFORMATION),
]
_kernel32.CreateProcessW.restype = wintypes.BOOL
_kernel32.CreatePipe.argtypes = [
    ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
    ctypes.POINTER(_SECURITY_ATTRIBUTES), wintypes.DWORD,
]
_kernel32.CreatePipe.restype = wintypes.BOOL
_kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
_kernel32.CreateJobObjectW.restype = wintypes.HANDLE
_kernel32.SetInformationJobObject.argtypes = [
    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
]
_kernel32.SetInformationJobObject.restype = wintypes.BOOL
_kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
_kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
_kernel32.ResumeThread.restype = wintypes.DWORD
_kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.TerminateJobObject.restype = wintypes.BOOL
_kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.TerminateProcess.restype = wintypes.BOOL


def _sid_to_string(psid: ctypes.c_void_p) -> str:
    text = wintypes.LPWSTR()
    if not _advapi32.ConvertSidToStringSidW(psid, ctypes.byref(text)):
        raise OSError(f"ConvertSidToStringSidW failed: {ctypes.get_last_error()}")
    try:
        return str(text.value)
    finally:
        _kernel32.LocalFree(text)


def _string_to_sid(sid: str) -> ctypes.c_void_p:
    psid = ctypes.c_void_p()
    if not _advapi32.ConvertStringSidToSidW(sid, ctypes.byref(psid)):
        raise OSError(f"ConvertStringSidToSidW failed for {sid}: {ctypes.get_last_error()}")
    return psid


def _profile_sid(name: str, *, create: bool = True) -> str:
    psid = ctypes.c_void_p()
    if create:
        hr = _userenv.CreateAppContainerProfile(
            name, name, "TLH sandbox", None, 0, ctypes.byref(psid))
        unsigned = hr & 0xFFFFFFFF
        if unsigned not in (0, HRESULT_ALREADY_EXISTS):
            raise OSError(f"CreateAppContainerProfile failed: HRESULT=0x{unsigned:08x}")
        if unsigned == 0:
            try:
                return _sid_to_string(psid)
            finally:
                _ole32.CoTaskMemFree(psid)
        # 已存在：继续 derive
    psid = ctypes.c_void_p()
    hr = _userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(psid))
    if hr != 0:
        raise OSError(f"DeriveAppContainerSidFromAppContainerName failed: HRESULT=0x{hr & 0xFFFFFFFF:08x}")
    try:
        return _sid_to_string(psid)
    finally:
        _ole32.CoTaskMemFree(psid)


def _icacls() -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    cand = Path(root) / "System32" / "icacls.exe"
    return str(cand) if cand.is_file() else (shutil.which("icacls") or "icacls")


def _grant(path: Path, sid: str, mask: str) -> None:
    if not path.exists():
        return
    args = [_icacls(), str(path), "/grant", f"*{sid}:{mask}", "/C", "/Q"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, creationflags=CREATE_NO_WINDOW)
    except Exception as exc:  # noqa: BLE001
        raise SandboxError(f"设置沙箱 ACL 失败（{path}）：{exc}") from exc
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[-300:]
        raise SandboxError(f"设置沙箱 ACL 失败（{path}）：{detail or 'icacls exit ' + str(r.returncode)}")


@dataclass(frozen=True)
class _Profile:
    name: str
    sid: str
    workspace: str
    alias: str


_PROFILE_LOCK = threading.Lock()
_PROFILES: dict[str, _Profile] = {}


def _alias_root() -> Path:
    # AppContainer 对 C: 根有系统级能力，但对 D:/E: 等数据盘根没有；别名必须放
    # 在系统盘根下（ProgramData 根同样没有 traverse，放那里 PowerShell 仍进不去）。
    drive = os.environ.get("SystemDrive") or "C:"
    return Path(drive + "\\") / "TLH-Sandbox"


def _ensure_alias(ws: str, sid: str) -> str:
    """为工作区做一个 C: 盘别名。

    AppContainer 对数据盘根目录（例如 D:\\）没有挂载权限，PowerShell 的
    FileSystem provider 在 cwd 位于该盘时会报 “找不到驱动器”。把工作区
    通过 junction 放到可访问的 C: 路径下作为 shell cwd：相对路径/绝对路径
    都能继续用，文件仍然落在原工作区；sandbox 不因此多放行任何文件。
    """
    root = _alias_root()
    root.mkdir(parents=True, exist_ok=True)
    # 根目录只给不继承的读/遍历（import 与 PowerShell provider 需要），不能再加
    # (OI)(CI)，否则会沿 junction 传播到别的 workspace 目标，互相放行。
    _grant(root, sid, "(RX)")
    alias = root / hashlib.sha256(ws.encode("utf-8")).hexdigest()[:24]
    if os.path.lexists(alias):
        try:
            if os.path.samefile(alias, ws):
                _grant(alias, sid, "(RX)")
                return str(alias)
        except OSError:
            pass
        # 只清理本命名空间下的旧 junction/空目录；/s 会误删目录，绝不用。
        r = subprocess.run(
            [os.environ.get("COMSPEC") or "cmd.exe", "/c", "rmdir", str(alias)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or "").strip()[-300:]
            raise SandboxError(f"清理沙箱别名失败（{alias}）：{detail}")
    r = subprocess.run(
        [os.environ.get("COMSPEC") or "cmd.exe", "/c", "mklink", "/J", str(alias), ws],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30, creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[-300:]
        raise SandboxError(f"创建沙箱别名失败（{alias}）：{detail}")
    # junction 本身不复制目标 ACL；这里确保可遍历/读取。真正的写入仍按原工作区 ACL。
    _grant(alias, sid, "(RX)")
    return str(alias)


def _profile_name(workspace: str) -> str:
    key = os.path.normcase(os.path.abspath(workspace))
    return "TLHSandbox" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _ensure_profile(workspace: str) -> _Profile:
    ws = os.path.normcase(os.path.abspath(workspace))
    if not os.path.isdir(ws):
        raise SandboxError(f"沙箱工作区不存在：{workspace}")
    with _PROFILE_LOCK:
        cached = _PROFILES.get(ws)
        if cached is not None:
            return cached
        name = _profile_name(ws)
        sid = _profile_sid(name)
        _grant(Path(ws), sid, "(OI)(CI)M")
        # Python 运行时只读/执行；旧版 Windows 的 AppContainer 只认 SID ACL。
        py_dirs = {sys.base_prefix, sys.prefix, str(Path(sys.executable).parent)}
        for py in py_dirs:
            if py and os.path.isdir(py):
                _grant(Path(py), sid, "(OI)(CI)(RX)")
        # 只读代码：core 目录 + panel 顶层 .py（不授权 data / backups / 配置文件）
        # 顶层 panel 目录只给非继承的读/遍历（import 查找需要），不授权其子项；
        # data / backups / 配置仍然是默认拒绝。
        _grant(PANEL_DIR, sid, "(RX)")
        core_dir = PANEL_DIR / "core"
        if core_dir.is_dir():
            _grant(core_dir, sid, "(OI)(CI)(RX)")
        for py_file in sorted(PANEL_DIR.glob("*.py")):
            _grant(py_file, sid, "(RX)")
        alias = _ensure_alias(ws, sid)
        prof = _Profile(name=name, sid=sid, workspace=ws, alias=alias)
        _PROFILES[ws] = prof
        return prof


def _free_sid(psid: ctypes.c_void_p | None) -> None:
    if psid:
        _kernel32.LocalFree(psid)


def _make_pipe() -> tuple[wintypes.HANDLE, wintypes.HANDLE]:
    sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
    rd = wintypes.HANDLE()
    wr = wintypes.HANDLE()
    if not _kernel32.CreatePipe(ctypes.byref(rd), ctypes.byref(wr), ctypes.byref(sa), 0):
        raise SandboxError(f"CreatePipe 失败：{ctypes.get_last_error()}")
    # 两端都先设为可继承；真正传给子进程的只有 HANDLE_LIST 里的三个句柄。
    return rd, wr


def _close_handle(handle: Any) -> None:
    if handle and int(getattr(handle, "value", handle) or 0):
        try:
            _kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass


def _reader_file(handle: wintypes.HANDLE):
    fd = None
    try:
        fd = msvcrt.open_osfhandle(int(handle.value), os.O_RDONLY | os.O_BINARY)
        fh = os.fdopen(fd, "rb", buffering=0)
        fd = None
        return fh
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        _close_handle(handle)
        raise


def _writer_file(handle: wintypes.HANDLE):
    fd = None
    try:
        fd = msvcrt.open_osfhandle(int(handle.value), os.O_WRONLY | os.O_BINARY)
        fh = os.fdopen(fd, "wb", buffering=0)
        fd = None
        return fh
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        _close_handle(handle)
        raise


def _read_file(fh) -> bytes:
    try:
        return fh.read()
    except OSError:
        return b""


def _write_file(fh, data: bytes) -> None:
    try:
        fh.write(data)
    except OSError:
        pass


def _env_block(values: Mapping[str, str]) -> ctypes.Array:
    body = "\0".join(f"{k}={v}" for k, v in sorted(values.items())) + "\0\0"
    return ctypes.create_unicode_buffer(body)


def _make_attr_list(kernel32: Any, sec: _SECURITY_CAPABILITIES,
                    handles: tuple[wintypes.HANDLE, ...], *, lpac: bool = False):
    count = 3 if lpac else 2
    size = ctypes.c_size_t(0)
    kernel32.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(size))
    buf = (ctypes.c_byte * size.value)()
    attr = ctypes.cast(buf, ctypes.c_void_p)
    if not kernel32.InitializeProcThreadAttributeList(attr, count, 0, ctypes.byref(size)):
        raise SandboxError(f"InitializeProcThreadAttributeList 失败：{ctypes.get_last_error()}")
    policy = wintypes.DWORD(PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT) if lpac else None
    try:
        if not kernel32.UpdateProcThreadAttribute(
                attr, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(sec), ctypes.sizeof(sec), None, None):
            raise SandboxError(f"UpdateProcThreadAttribute(sec) 失败：{ctypes.get_last_error()}")
        arr = (wintypes.HANDLE * len(handles))(*handles)
        if not kernel32.UpdateProcThreadAttribute(
                attr, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.cast(arr, ctypes.c_void_p), ctypes.sizeof(arr), None, None):
            raise SandboxError(f"UpdateProcThreadAttribute(handles) 失败：{ctypes.get_last_error()}")
        if lpac:
            if not kernel32.UpdateProcThreadAttribute(
                    attr, 0, PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY,
                    ctypes.byref(policy), ctypes.sizeof(policy), None, None):
                raise SandboxError(
                    f"UpdateProcThreadAttribute(LPAC) 失败：{ctypes.get_last_error()}")
    except Exception:
        kernel32.DeleteProcThreadAttributeList(attr)
        raise
    return attr, buf, arr, policy


def _build_sec_cap(sid: str, cap_names: list[str]):
    app_psid = _string_to_sid(sid)
    cap_psids: list[ctypes.c_void_p] = []
    items: list[_SID_AND_ATTRIBUTES] = []
    for name in cap_names:
        cap_sid = _CAPABILITY_SIDS.get(name)
        if not cap_sid:
            continue
        psid = _string_to_sid(cap_sid)
        cap_psids.append(psid)
        items.append(_SID_AND_ATTRIBUTES(Sid=psid, Attributes=0x00000004))
    sec = _SECURITY_CAPABILITIES()
    sec.AppContainerSid = app_psid
    sec.CapabilityCount = len(items)
    sec.Reserved = 0
    if items:
        arr = (_SID_AND_ATTRIBUTES * len(items))(*items)
        sec.Capabilities = ctypes.cast(arr, ctypes.POINTER(_SID_AND_ATTRIBUTES))
    else:
        arr = None
        sec.Capabilities = None
    return app_psid, cap_psids, sec, arr


class WindowsBackend:
    name = "windows_appcontainer"

    def probe(self) -> ProbeResult:
        reasons: dict[str, str] = {}
        features = {
            "fs_isolation": False,
            "net_isolation": False,
            "privilege_hardening": False,
        }
        # 做一次真实的 profile 创建/删除探测；API 不存在/被策略拒绝就如实降级。
        probe_name = "TLHProbe" + uuid.uuid4().hex[:12]
        try:
            _profile_sid(probe_name)
            features["fs_isolation"] = True
            features["net_isolation"] = True
        except Exception as exc:  # noqa: BLE001
            reason = str(exc)
            reasons["fs_isolation"] = reason
            reasons["net_isolation"] = reason
        finally:
            try:
                _userenv.DeleteAppContainerProfile(probe_name)
            except Exception:  # noqa: BLE001
                pass
        reasons["privilege_hardening"] = (
            "LPAC 下 Python worker 当前会启动失败（加载阶段 ACCESS_DENIED）；L3 暂不可用")
        details = {"mechanism": "AppContainer + workspace ACL"}
        try:
            build = int(sys.getwindowsversion().build)
            details["windows_build"] = str(build)
            if build < 26300:
                # PowerShell #27253: Windows PowerShell 5.1 在 AppContainer 里
                # 把 C:\ 根不可读当成盘不存在，跳过模块自动加载；文件/网络隔离
                # 和 cmd.exe 等外部命令仍正常。Windows 11 26H2 (26300+) 已不再有
                # 这个 PowerShell 初始化问题。
                details["shell_note"] = (
                    "Windows 构建较旧：沙箱内 PowerShell 模块可能无法加载、"
                    "部分 cmdlet 不可用（文件/网络隔离与 cmd.exe 外部命令仍可用；"
                    "Windows 11 26H2/build 26300+ 已修复）")
        except Exception:  # noqa: BLE001
            pass
        return ProbeResult(backend=self.name, features=features, reasons=reasons,
                           details=details)

    def run(self, spec: RunSpec) -> Mapping[str, Any]:
        if spec.sandbox_level not in ("L1", "L2", "L3"):
            raise SandboxError(f"Windows 沙箱不支持级别 {spec.sandbox_level}")
        ws = os.path.abspath(spec.workspace)
        profile = _ensure_profile(ws)
        caps = list(_NETWORK_CAPS) if spec.sandbox_level == "L1" else []
        tmp = tempfile.mkdtemp(prefix=".tlh-sandbox-", dir=ws)
        result: dict[str, Any] = {}
        self._launch(profile, spec, caps, tmp, result,
                     lpac=spec.sandbox_level == "L3", shell_workspace=profile.alias)
        return result

    def _launch(self, profile: _Profile, spec: RunSpec, caps: list[str],
                tmp: str, result: dict[str, Any], *, lpac: bool = False,
                shell_workspace: str = "") -> None:
        env = _worker_env(tmp)
        stdin_r = stdin_w = stdout_r = stdout_w = stderr_r = stderr_w = None
        app_psid = None
        cap_psids: list[ctypes.c_void_p] = []
        cap_arr = None
        attr = None
        attr_buf = None
        arr = None
        policy = None
        pi = _PROCESS_INFORMATION()
        job = None
        in_file = out_file = err_file = None
        try:
            stdin_r, stdin_w = _make_pipe()
            stdout_r, stdout_w = _make_pipe()
            stderr_r, stderr_w = _make_pipe()
            child_handles = (stdin_r, stdout_w, stderr_w)
            app_psid, cap_psids, sec, cap_arr = _build_sec_cap(profile.sid, caps)
            si = _STARTUPINFOEXW()
            si.StartupInfo.cb = ctypes.sizeof(si)
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            si.StartupInfo.hStdInput = stdin_r
            si.StartupInfo.hStdOutput = stdout_w
            si.StartupInfo.hStdError = stderr_w
            attr, attr_buf, arr, policy = _make_attr_list(
                _kernel32, sec, child_handles, lpac=lpac)
            si.lpAttributeList = attr
            cmdline = ctypes.create_unicode_buffer(
                f'"{sys.executable}" -I -B "{WORKER}"')
            envp = _env_block(env)
            flags = (EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
                     | CREATE_NO_WINDOW | CREATE_SUSPENDED)
            ok = _kernel32.CreateProcessW(
                sys.executable, cmdline, None, None, True, flags,
                ctypes.cast(envp, ctypes.c_void_p), spec.workspace, ctypes.byref(si),
                ctypes.byref(pi))
            if not ok:
                raise SandboxError(f"CreateProcessW(AppContainer) 失败：{ctypes.get_last_error()}")
            # 子端只在子进程里用，父进程立即关闭。
            for h in child_handles:
                _close_handle(h)
            stdin_r = stdout_w = stderr_w = None
            job = _create_job()
            if not job or not _kernel32.AssignProcessToJobObject(job, pi.hProcess):
                err = ctypes.get_last_error()
                _kernel32.TerminateProcess(pi.hProcess, 1)
                raise SandboxError(f"AssignProcessToJobObject 失败：{err}")
            if _kernel32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                err = ctypes.get_last_error()
                _kernel32.TerminateJobObject(job, 1)
                raise SandboxError(f"ResumeThread 失败：{err}")
            _close_handle(pi.hThread)
            pi.hThread = None

            # 转成 Python 文件对象后句柄所有权归文件对象；finally 里不再重复 CloseHandle。
            raw_in, stdin_w = stdin_w, None
            in_file = _writer_file(raw_in)
            raw_out, stdout_r = stdout_r, None
            out_file = _reader_file(raw_out)
            raw_err, stderr_r = stderr_r, None
            err_file = _reader_file(raw_err)

            req = json.dumps({
                "name": spec.tool, "args": dict(spec.args or {}),
                "permission": spec.permission, "workspace": spec.workspace,
                "shell_workspace": shell_workspace,
            }, ensure_ascii=False).encode("utf-8") + b"\n"
            out_box: list[bytes] = []
            err_box: list[bytes] = []
            threads = []
            for fh, box in ((out_file, out_box), (err_file, err_box)):
                t = threading.Thread(target=lambda h=fh, b=box: b.append(_read_file(h)),
                                     daemon=True)
                t.start()
                threads.append(t)
            wt = threading.Thread(target=_write_file, args=(in_file, req), daemon=True)
            wt.start()

            timeout_ms = max(1000, int(float(spec.timeout) * 1000))
            wait = _kernel32.WaitForSingleObject(pi.hProcess, timeout_ms)
            timed_out = wait == WAIT_TIMEOUT
            # 即使 worker 正常退出，也终止整个 job，收掉它留下的后台子进程。
            _kernel32.TerminateJobObject(job, 1)
            if timed_out:
                _kernel32.WaitForSingleObject(pi.hProcess, 5000)
            wt.join(3)
            for t in threads:
                t.join(5)
            code = wintypes.DWORD()
            _kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
            stdout = b"".join(out_box).decode("utf-8", errors="replace")
            stderr = b"".join(err_box).decode("utf-8", errors="replace")
            parsed = _parse_result(stdout)
            if timed_out:
                raise SandboxError(f"沙箱执行超时（{spec.timeout:.0f}s）")
            if parsed is None:
                raise SandboxError(
                    f"沙箱 worker 没有返回结果（exit={code.value}）：{stderr[-300:]}")
            if parsed.get("_sandbox_setup_error"):
                raise SandboxError(str(parsed.get("error") or "sandbox setup failed"))
            result.update(parsed)
        finally:
            if job:
                _kernel32.TerminateJobObject(job, 1)
                _close_handle(job)
            if attr:
                _kernel32.DeleteProcThreadAttributeList(attr)
            for h in (stdin_r, stdin_w, stdout_r, stdout_w, stderr_r, stderr_w):
                if h is not None:
                    _close_handle(h)
            for fh in (in_file, out_file, err_file):
                if fh is not None:
                    try:
                        fh.close()
                    except OSError:
                        pass
            if pi.hProcess:
                _close_handle(pi.hProcess)
            if pi.hThread:
                _close_handle(pi.hThread)
            _free_sid(app_psid)
            for p in cap_psids:
                _free_sid(p)
            shutil.rmtree(tmp, ignore_errors=True)


def _parse_result(stdout: str) -> dict[str, Any] | None:
    for line in reversed([x for x in stdout.splitlines() if x.strip()]):
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _create_job() -> Any:
    job = _kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS)
    info.BasicLimitInformation.ActiveProcessLimit = ACTIVE_PROCESS_LIMIT
    if not _kernel32.SetInformationJobObject(
            job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info)):
        _close_handle(job)
        return None
    return job


def _worker_env(tmp: str) -> dict[str, str]:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    env = {
        "SystemRoot": root,
        "WINDIR": root,
        "SystemDrive": os.environ.get("SystemDrive", "C:"),
        "COMSPEC": os.environ.get("COMSPEC", str(Path(root) / "System32" / "cmd.exe")),
        "PATHEXT": os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD"),
        "PATH": os.pathsep.join([
            str(Path(root) / "System32"),
            root,
            str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0"),
            str(Path(sys.executable).parent),
        ]),
        "TEMP": tmp,
        "TMP": tmp,
        "USERPROFILE": tmp,
        "HOME": tmp,
        "LOCALAPPDATA": tmp,
        "APPDATA": tmp,
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return env
