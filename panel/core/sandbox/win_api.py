# -*- coding: utf-8 -*-
"""Windows 沙箱低层 Win32 绑定：常量、ctypes 结构/原型、SID/ACL 与句柄/进程辅助。"""
from __future__ import annotations

import ctypes
import msvcrt
import os
import shutil
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any, Mapping

from .contract import SandboxError

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_userenv = ctypes.WinDLL("userenv", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_ole32 = ctypes.WinDLL("ole32")

WORKER = Path(__file__).with_name("worker.py").resolve()
PANEL_DIR = Path(__file__).resolve().parents[2]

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
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
ACTIVE_PROCESS_LIMIT = 64
# 目录 junction（mount point reparse point）：直接用 Win32 API 建/删，不经过 cmd.exe。
# 工作区路径是外部可控变量；把它拼进 `cmd /c mklink` 时，无空格路径里的 `&` 会被
# cmd 当成命令分隔符（S-06）。Win32 API 按字节写 reparse data，元字符不参与解析。
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FSCTL_SET_REPARSE_POINT = 0x000900A4
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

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
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.DeviceIoControl.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
]
_kernel32.DeviceIoControl.restype = wintypes.BOOL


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


def _set_job_memory(job: Any, memory_bytes: int) -> bool:
    """给已创建/已分配进程的 Job 加内存上限。

    AppContainer 进程不能直接加入带内存限制的 Job（AssignProcessToJobObject 返回 87），
    因此先按原限制建 Job 并分配（进程仍是 CREATE_SUSPENDED），再在恢复线程前补上
    每进程/整作业内存上限；设置失败由调用方终止进程并 fail-closed。
    """
    if not job or not memory_bytes or memory_bytes <= 0:
        return False
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_JOB_MEMORY)
    info.BasicLimitInformation.ActiveProcessLimit = ACTIVE_PROCESS_LIMIT
    info.ProcessMemoryLimit = int(memory_bytes)
    info.JobMemoryLimit = int(memory_bytes)
    return bool(_kernel32.SetInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info), ctypes.sizeof(info)))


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
        # 沙箱里 LOCALAPPDATA 被改成私有 TEMP；把宿主 LOCALAPPDATA 传给 tools._powershell_candidates，
        # 让它能找到操作者安装的便携 PowerShell 7（WindowsApps/MSIX 包目录沙箱读不到）。
        "TLH_HOST_LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
        "TLH_HOST_PROGRAMFILES": os.environ.get("ProgramFiles", ""),
    }
    return env
