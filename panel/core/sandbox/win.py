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
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import uuid
import winreg
from dataclasses import dataclass
from datetime import datetime, timezone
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


@dataclass(frozen=True)
class _Profile:
    name: str
    sid: str
    workspace: str
    alias: str


_PROFILE_LOCK = threading.Lock()
_PROFILES: dict[str, _Profile] = {}

# 本安装自己的沙箱资源账本（记录本安装创建过的 profile/SID/别名/工作区）。
# 用来在启动/退出/测试 teardown 时只回收「本安装」的资源，不碰注册表里其它
# 安装的 TLH profile，也不碰 DSH 或其它 AppContainer profile。
# 写入失败只是丢记录（由进程内 _PROFILES 兜底），绝不阻塞沙箱运行。
STATE_VERSION = 1
_PROFILE_PREFIX = "TLHSandbox"
_PROBE_PREFIX = "TLHProbe"
_TLH_PREFIXES = ("tlhsandbox", "tlhprobe")
_REG_MAPPINGS = (
    r"Software\Classes\Local Settings\Software\Microsoft\Windows"
    r"\CurrentVersion\AppContainer\Mappings"
)


def _state_path() -> Path:
    data = os.environ.get("LLAMA_PANEL_DATA") or str(PANEL_DIR / "data")
    return Path(data) / "sandbox-profiles.json"


# 测试可临时覆盖 STATE_FILE 到临时目录，避免读写真实安装的状态文件。
STATE_FILE = _state_path()
_STATE_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_state_file(path: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    """读状态文件；不存在/损坏一律当作空记录（不抛异常）。"""
    p = Path(path) if path is not None else Path(STATE_FILE)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    profiles = raw.get("profiles") if isinstance(raw, dict) else None
    if not isinstance(profiles, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, value in profiles.items():
        if not isinstance(value, dict) or not value.get("sid"):
            continue
        rec = dict(value)
        name = str(rec.get("name") or key)
        rec["name"] = name
        out[name] = rec
    return out


def _write_state_file(profiles: Mapping[str, Mapping[str, Any]],
                      path: str | os.PathLike[str] | None = None) -> bool:
    """原子写状态文件（同目录临时文件 + os.replace）；失败只返回 False。"""
    p = Path(path) if path is not None else Path(STATE_FILE)
    tmp = ""
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(
                {"version": STATE_VERSION, "updated": _now(),
                 "profiles": {str(k): dict(v) for k, v in profiles.items()}},
                fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
        return True
    except Exception:  # noqa: BLE001 - 状态记录失败不能阻塞沙箱
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def _state_add(prof: _Profile) -> bool:
    with _STATE_LOCK:
        records = _read_state_file()
        old = records.get(prof.name) or {}
        records[prof.name] = {
            "name": prof.name,
            "sid": prof.sid,
            "workspace": prof.workspace,
            "alias": prof.alias,
            "created": old.get("created") or _now(),
        }
        return _write_state_file(records)


def _state_remove_matching(*, names: set[str], sids: set[str],
                           path: str | os.PathLike[str] | None = None) -> int:
    """只从状态文件删掉 name/SID 命中的记录；其它记录原样保留。"""
    if not names and not sids:
        return 0
    lower = {str(n).lower() for n in names if n}
    with _STATE_LOCK:
        records = _read_state_file(path)
        keep: dict[str, dict[str, Any]] = {}
        removed = 0
        for key, rec in records.items():
            rname = str(rec.get("name") or key)
            rsid = str(rec.get("sid") or "")
            if rname.lower() in lower or (rsid and rsid in sids):
                removed += 1
            else:
                keep[key] = rec
        if removed:
            _write_state_file(keep, path)
        return removed


def _mapping_monikers() -> dict[str, str]:
    """读 HKCU AppContainer Mappings：SID -> Moniker。失败返回空 dict。"""
    out: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_MAPPINGS, 0, winreg.KEY_READ) as root:
            index = 0
            while True:
                try:
                    sid = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                moniker = ""
                try:
                    with winreg.OpenKey(root, sid) as sub:
                        moniker, _kind = winreg.QueryValueEx(sub, "Moniker")
                except OSError:
                    pass
                out[str(sid)] = str(moniker or "")
    except OSError:
        pass
    return out


def _tlh_registry_profiles() -> list[dict[str, str]]:
    """注册表里 Moniker 以 tlhsandbox/tlhprobe 开头的 TLH profile（只读）。"""
    out: list[dict[str, str]] = []
    for sid, moniker in sorted(_mapping_monikers().items()):
        if str(moniker).lower().startswith(_TLH_PREFIXES):
            out.append({"name": moniker, "sid": sid, "workspace": "", "alias": ""})
    return out


def _is_tlh_record(rec: Mapping[str, Any], mappings: Mapping[str, str] | None = None) -> bool:
    if str(rec.get("name") or "").lower().startswith(_TLH_PREFIXES):
        return True
    sid = str(rec.get("sid") or "")
    if not sid:
        return False
    if mappings is None:
        mappings = _mapping_monikers()
    return str(mappings.get(sid) or "").lower().startswith(_TLH_PREFIXES)


def _alias_root() -> Path:
    # AppContainer 对 C: 根有系统级能力，但对 D:/E: 等数据盘根没有；别名必须放
    # 在系统盘根下（ProgramData 根同样没有 traverse，放那里 PowerShell 仍进不去）。
    drive = os.environ.get("SystemDrive") or "C:"
    return Path(drive + "\\") / "TLH-Sandbox"


def _alias_path(ws: str) -> Path:
    return _alias_root() / hashlib.sha256(ws.encode("utf-8")).hexdigest()[:24]


def _is_junction(path: str | os.PathLike[str]) -> bool:
    """判断路径是不是目录 junction（3.12+ 用 os.path.isjunction，旧版走 lstat）。"""
    try:
        if hasattr(os.path, "isjunction"):
            return bool(os.path.isjunction(path))
        st = os.lstat(path)
    except OSError:
        return False
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    return (bool(getattr(st, "st_file_attributes", 0) & flag)
            and getattr(st, "st_reparse_tag", 0) == tag)


def _junction_target(path: str | os.PathLike[str]) -> str:
    try:
        raw = os.readlink(path)
    except OSError:
        return ""
    for prefix in ("\\\\?\\", "\\??\\"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
            break
    return raw


def _mount_point_reparse_data(target: str) -> bytes:
    """构造 IO_REPARSE_TAG_MOUNT_POINT 的 reparse data（UTF-16LE）。

    布局（REPARSE_DATA_BUFFER）：
      ReparseTag(4) ReparseDataLength(2) Reserved(2)
      SubstituteNameOffset(2) SubstituteNameLength(2) PrintNameOffset(2) PrintNameLength(2)
      PathBuffer: substitute NUL print NUL
    两个名字的长度按字节计、**不含**结尾 NUL；PrintNameOffset 相对 PathBuffer 起点。
    substitute 用 NT 对象路径（``\\??\\D:\\...``），print name 用普通绝对路径。
    """
    path = os.path.abspath(str(target))
    if path.startswith("\\\\"):
        substitute = "\\??\\UNC\\" + path[2:]
    else:
        substitute = "\\??\\" + path
    sub = substitute.encode("utf-16-le")
    prn = path.encode("utf-16-le")
    pathbuf = sub + b"\0\0" + prn + b"\0\0"
    data = struct.pack("<HHHH", 0, len(sub), len(sub) + 2, len(prn)) + pathbuf
    return struct.pack("<IHH", IO_REPARSE_TAG_MOUNT_POINT, len(data), 0) + data


def _set_mount_point(alias: str, target: str) -> None:
    """把已存在的空目录 alias 设成指向 target 的目录 junction。"""
    data = _mount_point_reparse_data(target)
    buf = ctypes.create_string_buffer(data, len(data))
    long_alias = alias if alias.startswith("\\\\?\\") else "\\\\?\\" + alias
    handle = _kernel32.CreateFileW(
        long_alias, GENERIC_WRITE, 0, None, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle in (None, 0, INVALID_HANDLE_VALUE):
        raise OSError(f"CreateFileW 失败（Win32 error {ctypes.get_last_error()}）")
    try:
        returned = wintypes.DWORD(0)
        ok = _kernel32.DeviceIoControl(
            handle, FSCTL_SET_REPARSE_POINT, buf, len(data), None, 0,
            ctypes.byref(returned), None)
        if not ok:
            raise OSError("DeviceIoControl(FSCTL_SET_REPARSE_POINT) 失败"
                          f"（Win32 error {ctypes.get_last_error()}）")
    finally:
        _kernel32.CloseHandle(handle)


def _discard_alias_dir(alias: str) -> None:
    """创建失败时清掉刚建的目录/junction（只删链接本身，不跟随目标）。"""
    try:
        if os.path.lexists(alias):
            os.rmdir(alias)
    except OSError:
        pass


def _create_junction(alias: str, target: str) -> None:
    """用 Win32 reparse point API 建 alias -> target 的目录 junction。

    绝不调用 cmd.exe：工作区路径含 ``&``、``%``、``^``、``!``、空格、中文时都按
    字面路径写入 reparse data，不做命令行拼接/展开/转义。创建后校验 junction
    确实指向完整 target，失败即回收并报 SandboxError（fail-closed）。
    """
    alias_path = os.path.abspath(str(alias))
    target_path = os.path.abspath(str(target))
    if not os.path.isdir(target_path):
        raise SandboxError(f"创建沙箱别名失败（{alias_path}）：工作区不存在：{target_path}")
    try:
        os.mkdir(alias_path)
    except OSError as exc:
        raise SandboxError(f"创建沙箱别名失败（{alias_path}）：{exc}") from exc
    try:
        _set_mount_point(alias_path, target_path)
        if not _is_junction(alias_path):
            raise SandboxError(f"创建沙箱别名失败（{alias_path}）：结果不是 junction")
        got = _junction_target(alias_path)
        if (not got
                or os.path.normcase(os.path.abspath(got)) != os.path.normcase(target_path)):
            raise SandboxError(
                f"创建沙箱别名失败（{alias_path}）：junction 目标不符（{got or '空'}）")
    except SandboxError:
        _discard_alias_dir(alias_path)
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转 SandboxError，不回落
        _discard_alias_dir(alias_path)
        raise SandboxError(f"创建沙箱别名失败（{alias_path}）：{exc}") from exc


def _ensure_alias(ws: str, sid: str) -> str:
    """为工作区做一个 C: 盘别名。

    AppContainer 对数据盘根目录（例如 D:\\）没有挂载权限，PowerShell 的
    FileSystem provider 在 cwd 位于该盘时会报 “找不到驱动器”。把工作区
    通过 junction 放到可访问的 C: 路径下作为 shell cwd：相对路径/绝对路径
    都能继续用，文件仍然落在原工作区；sandbox 不因此多放行任何文件。

    建/删 junction 都用 Win32 API + os.rmdir，不经过 cmd.exe（S-06：工作区
    路径里的 ``&`` 等元字符不得有机会被 cmd 解析成命令）。
    """
    root = _alias_root()
    root.mkdir(parents=True, exist_ok=True)
    # 根目录只给不继承的读/遍历（import 与 PowerShell provider 需要），不能再加
    # (OI)(CI)，否则会沿 junction 传播到别的 workspace 目标，互相放行。
    _grant(root, sid, "(RX)")
    alias = _alias_path(ws)
    if os.path.lexists(alias):
        try:
            if os.path.samefile(alias, ws):
                _grant(alias, sid, "(RX)")
                return str(alias)
        except OSError:
            pass
        # 只清理本命名空间下的旧 junction：_remove_alias 校验在别名根内、且只对
        # junction 做 os.rmdir（不跟随目标、不删真实目录，也绝不用 cmd rmdir）。
        removed, err = _remove_alias(str(alias))
        if not removed and os.path.lexists(alias):
            raise SandboxError(f"清理沙箱别名失败（{alias}）：{err or '路径仍存在'}")
    _create_junction(str(alias), ws)
    # junction 本身不复制目标 ACL；这里确保可遍历/读取。真正的写入仍按原工作区 ACL。
    _grant(alias, sid, "(RX)")
    return str(alias)


def _profile_name(workspace: str) -> str:
    key = os.path.normcase(os.path.abspath(workspace))
    return _PROFILE_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _python_dirs() -> list[str]:
    """运行 worker 所需只读/执行的 Python 目录（去重）。"""
    out: list[str] = []
    seen: set[str] = set()
    for item in (sys.base_prefix, sys.prefix, str(Path(sys.executable).parent)):
        if not item or not os.path.isdir(item):
            continue
        path = os.path.abspath(item)
        key = os.path.normcase(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def _dedup_paths(paths: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if not raw:
            continue
        key = os.path.normcase(os.path.abspath(str(raw)))
        if key not in seen:
            seen.add(key)
            out.append(str(raw))
    return out


def _panel_acl_targets(panel: Path) -> list[str]:
    """面板安装目录的授权点：panel 根、panel/core、panel/*.py（icacls 自行展开通配符）。"""
    out: list[str] = []
    if os.path.lexists(panel):
        out.append(str(panel))
    core = panel / "core"
    if core.is_dir():
        out.append(str(core))
    try:
        if any(panel.glob("*.py")):
            out.append(str(panel / "*.py"))
    except OSError:
        pass
    return out


def _shared_acl_targets(*, include_alias_root: bool = True) -> list[str]:
    """本安装共享的授权点：面板代码目录、Python 运行时、别名根。"""
    targets = _panel_acl_targets(PANEL_DIR)
    targets.extend(_python_dirs())
    if include_alias_root and os.path.lexists(_alias_root()):
        targets.append(str(_alias_root()))
    return _dedup_paths(targets)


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
        prof = _Profile(name=name, sid=sid, workspace=ws, alias=str(_alias_path(ws)))
        try:
            # 先记账再授权：授权/别名中途失败、或进程崩溃时都还能按记录回收。
            _state_add(prof)
            _grant(Path(ws), sid, "(OI)(CI)M")
            # Python 运行时只读/执行；旧版 Windows 的 AppContainer 只认 SID ACL。
            for py in _python_dirs():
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
        except Exception:
            # 半成品回收：撤掉这次已建的 profile/别名/ACE，避免失败一次就永久泄漏。
            try:
                _cleanup_record({"name": name, "sid": sid, "workspace": ws,
                                 "alias": str(prof.alias)}, prune_state=True,
                                delete_alias=True)
            except Exception:  # noqa: BLE001
                pass
            raise
        _PROFILES[ws] = prof
        return prof


def _remove_sid_ace(path: str, sid: str) -> tuple[bool, str]:
    """从单个路径移除该 SID 的显式 ACE（icacls /remove:g，不带 /T）。

    对显式 (OI)(CI) 授权的目录，去掉父目录的 ACE 后 Windows 会自动重算子项
    继承 ACE；ACE 本来不存在时 icacls 也返回 0。成功返回 (True, "")。
    """
    try:
        r = subprocess.run(
            [_icacls(), str(path), "/remove:g", f"*{sid}", "/C", "/Q"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, creationflags=CREATE_NO_WINDOW)
    except Exception as exc:  # noqa: BLE001
        return False, f"移除 ACL 失败（{path} / {sid}）：{exc}"
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[-200:]
        return False, (f"移除 ACL 失败（{path} / {sid}，exit {r.returncode}）："
                       f"{detail or 'icacls failed'}")
    return True, ""


def _remove_alias(alias: str) -> tuple[bool, str]:
    """删除 C:\\TLH-Sandbox 下的 alias junction；只删 junction，不碰目标与其它文件。"""
    if not alias:
        return False, ""
    root = os.path.abspath(str(_alias_root()))
    target = os.path.abspath(str(alias))
    if os.path.normcase(os.path.dirname(target)) != os.path.normcase(root):
        return False, f"拒绝删除别名根之外的路径：{alias}"
    if not os.path.lexists(target):
        return False, ""
    if not _is_junction(target):
        return False, f"别名不是 junction，拒绝删除：{alias}"
    try:
        os.rmdir(target)
    except OSError as exc:
        return False, f"删除别名失败（{alias}）：{exc}"
    if os.path.lexists(target):
        return False, f"删除别名后仍存在：{alias}"
    return True, ""


def _list_alias_junctions() -> list[tuple[str, str]]:
    """列出别名根下所有 junction：(link_path, target_path)；不跟随/不删目标。"""
    root = _alias_root()
    out: list[tuple[str, str]] = []
    try:
        if not root.is_dir():
            return out
        for child in sorted(root.iterdir(), key=lambda p: p.name):
            if _is_junction(child):
                out.append((str(child), _junction_target(child)))
    except OSError:
        pass
    return out


def _delete_profile(name: str, sid: str) -> tuple[bool, str]:
    """删除 AppContainer profile；以注册表映射是否消失为准（本来就不存在算成功）。"""
    err = ""
    try:
        hr = _userenv.DeleteAppContainerProfile(name)
        unsigned = int(hr) & 0xFFFFFFFF
        if unsigned != 0:
            err = f"DeleteAppContainerProfile({name}) 失败：HRESULT=0x{unsigned:08x}"
    except Exception as exc:  # noqa: BLE001
        err = f"DeleteAppContainerProfile({name}) 异常：{exc}"
    present = bool(sid) and sid in _mapping_monikers()
    if present:
        return False, err or f"profile 仍在注册表映射中：{sid}"
    return True, ""


def _record_acl_targets(rec: Mapping[str, Any],
                        extra_targets: list[str] | None = None) -> list[str]:
    """一条 profile 记录要撤 ACE 的路径：workspace、alias、共享目录、额外路径。"""
    ws = str(rec.get("workspace") or "")
    alias = str(rec.get("alias") or "")
    if not alias and ws:
        try:
            alias = str(_alias_path(os.path.normcase(os.path.abspath(ws))))
        except Exception:  # noqa: BLE001
            alias = ""
    targets: list[str] = []
    for raw in (ws, alias):
        if raw and os.path.lexists(raw):
            targets.append(raw)
    for raw in (extra_targets or []):
        if raw and (os.path.lexists(raw) or "*" in str(raw)):
            targets.append(str(raw))
    targets.extend(_shared_acl_targets())
    return _dedup_paths(targets)


def _cleanup_record(rec: Mapping[str, Any], *, extra_targets: list[str] | None = None,
                    prune_state: bool = True, delete_alias: bool = True,
                    state_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """回收一条 profile：显式 ACE -> 别名 junction -> AppContainer profile -> 状态记录。"""
    name = str(rec.get("name") or "")
    sid = str(rec.get("sid") or "")
    ws = str(rec.get("workspace") or "")
    alias = str(rec.get("alias") or "")
    if not alias and ws:
        try:
            alias = str(_alias_path(os.path.normcase(os.path.abspath(ws))))
        except Exception:  # noqa: BLE001
            alias = ""
    targets = _record_acl_targets(rec, extra_targets)

    errors: list[str] = []
    ace_ok = 0
    ace_errors = 0
    if sid:
        for target in targets:
            ok, err = _remove_sid_ace(target, sid)
            if ok:
                ace_ok += 1
            else:
                ace_errors += 1
                errors.append(err)

    alias_existed = bool(alias) and os.path.lexists(alias)
    alias_removed = False
    if delete_alias and alias:
        try:
            alias_removed, err = _remove_alias(alias)
        except Exception as exc:  # noqa: BLE001
            alias_removed = False
            err = f"删除别名异常（{alias}）：{type(exc).__name__}: {exc}"
        if err:
            errors.append(err)

    profile_deleted = True
    if name:
        try:
            profile_deleted, err = _delete_profile(name, sid)
        except Exception as exc:  # noqa: BLE001
            profile_deleted = False
            err = f"删除 profile 异常（{name}）：{type(exc).__name__}: {exc}"
        if err:
            errors.append(err)

    state_removed = 0
    if prune_state and profile_deleted and (name or sid):
        try:
            state_removed = _state_remove_matching(
                names={name} if name else set(), sids={sid} if sid else set(),
                path=state_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"更新状态文件失败：{type(exc).__name__}: {exc}")

    return {
        "name": name, "sid": sid,
        "acl_targets": len(targets), "ace_ok": ace_ok, "ace_errors": ace_errors,
        "alias_existed": alias_existed, "alias_removed": alias_removed,
        "profile_deleted": bool(profile_deleted), "state_removed": state_removed,
        "errors": errors,
    }


_SUMMARY_KEYS = ("profiles", "profiles_deleted", "profiles_failed", "aliases",
                 "aliases_removed", "ace_targets", "ace_ok", "ace_errors",
                 "state_entries_removed")


def _empty_summary() -> dict[str, Any]:
    out: dict[str, Any] = {key: 0 for key in _SUMMARY_KEYS}
    out["errors"] = []
    return out


def _summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    out = _empty_summary()
    out["profiles"] = len(results)
    for rec in results:
        if rec.get("profile_deleted"):
            out["profiles_deleted"] += 1
        else:
            out["profiles_failed"] += 1
        if rec.get("alias_existed"):
            out["aliases"] += 1
        if rec.get("alias_removed"):
            out["aliases_removed"] += 1
        out["ace_targets"] += int(rec.get("acl_targets") or 0)
        out["ace_ok"] += int(rec.get("ace_ok") or 0)
        out["ace_errors"] += int(rec.get("ace_errors") or 0)
        out["state_entries_removed"] += int(rec.get("state_removed") or 0)
        out["errors"].extend(rec.get("errors") or [])
    return out


def _merge_summaries(*items: Mapping[str, Any]) -> dict[str, Any]:
    out = _empty_summary()
    for item in items:
        for key in _SUMMARY_KEYS:
            out[key] += int(item.get(key) or 0)
        out["errors"].extend(item.get("errors") or [])
    return out


def _failed_record(rec: Mapping[str, Any], exc: BaseException) -> dict[str, Any]:
    return {
        "name": str(rec.get("name") or ""), "sid": str(rec.get("sid") or ""),
        "acl_targets": 0, "ace_ok": 0, "ace_errors": 0,
        "alias_existed": False, "alias_removed": False,
        "profile_deleted": False, "state_removed": 0,
        "errors": [f"清理 profile 失败（{rec.get('name')}）：{type(exc).__name__}: {exc}"],
    }


def _as_paths(value: Any) -> list[str]:
    """把单个路径或可迭代路径统一成字符串列表；空值返回 []。"""
    if not value:
        return []
    if isinstance(value, (str, os.PathLike)):
        value = [value]
    out: list[str] = []
    try:
        for item in value:
            if item:
                out.append(str(item))
    except TypeError:
        return []
    return out


def _empty_all_stats(dry_run: bool) -> dict[str, Any]:
    return {
        "dry_run": bool(dry_run),
        "profiles": 0, "sids": 0,
        "profiles_deleted": 0, "profiles_failed": 0,
        "junctions": 0, "junctions_removed": 0, "junctions_failed": 0,
        "ace_targets": 0, "ace_ok": 0, "ace_errors": 0,
        "state_entries_removed": 0,
        "alias_root_removed": False,
        "profile_names": [], "junction_names": [],
        "remaining_tlh_profiles": None, "remaining_junctions": None,
        "errors": [],
    }


def cleanup_all(extra_dirs: Any = None, extra_workspaces: Any = None, *,
                extra_panels: Any = None, extra_state_files: Any = None,
                dry_run: bool = False) -> dict[str, Any]:
    """一次性清理本机所有历史 TLH AppContainer 资源（部署/运维用，不自动调用）。

    识别口径：只认注册表 Mappings 里 Moniker 以 tlhsandbox/tlhprobe 开头的
    profile，以及本安装状态文件里的 TLH 记录。只移除这些 TLH SID 的显式 ACE
    并删除它们的 profile / ``C:\\TLH-Sandbox`` 下的 junction；不触碰其它
    AppContainer SID、DSH 的 ``S-1-4-*`` 或 Everyone deny。

    - ``extra_dirs`` / ``extra_workspaces``：额外需要移除 TLH SID ACE 的路径
      （不递归；路径不存在则跳过），用于覆盖 DSH 工作区链等历史授权点。
    - ``extra_panels``：其它安装的 panel 目录（自动展开 panel 根、panel/core、
      panel/*.py）；清理 live 安装时传入 ``D:\\llama.cpp\\panel``。
    - ``extra_state_files``：其它安装的状态文件（例如 live 的
      ``panel/data/sandbox-profiles.json``），用于同步删掉其中的记录。
    - ``dry_run=True``：只读扫描并返回统计，不删任何 ACL/别名/profile/状态记录。
    """
    stats = _empty_all_stats(dry_run)
    errors: list[str] = stats["errors"]
    try:
        mappings = _mapping_monikers()
        records: dict[str, dict[str, str]] = {}
        all_names: set[str] = set()
        for sid, moniker in sorted(mappings.items()):
            if str(moniker).lower().startswith(_TLH_PREFIXES):
                records[sid] = {"name": moniker, "sid": sid, "workspace": "", "alias": ""}
                all_names.add(moniker)

        state_paths: list[Path] = [Path(STATE_FILE)]
        for raw in _as_paths(extra_state_files):
            candidate = Path(raw)
            if all(os.path.normcase(os.path.abspath(str(candidate))) !=
                   os.path.normcase(os.path.abspath(str(existing)))
                   for existing in state_paths):
                state_paths.append(candidate)
        state_records: list[dict[str, Any]] = []
        for path in state_paths:
            for key, rec in _read_state_file(path).items():
                item = dict(rec)
                item.setdefault("name", key)
                if not _is_tlh_record(item, mappings):
                    continue
                state_records.append(item)
                rname = str(item.get("name") or key)
                if rname:
                    all_names.add(rname)
                sid = str(item.get("sid") or "")
                if not sid:
                    continue
                current = records.get(sid)
                if current is None:
                    records[sid] = {
                        "name": rname or sid, "sid": sid,
                        "workspace": str(item.get("workspace") or ""),
                        "alias": str(item.get("alias") or ""),
                    }
                else:
                    if not current.get("workspace"):
                        current["workspace"] = str(item.get("workspace") or "")
                    if not current.get("alias"):
                        current["alias"] = str(item.get("alias") or "")

        junctions = _list_alias_junctions()
        common_extra: list[str] = []
        for _link, target in junctions:
            if target and os.path.lexists(target):
                common_extra.append(target)
        for item in state_records:
            for key in ("workspace", "alias"):
                raw = str(item.get(key) or "")
                if raw and os.path.lexists(raw):
                    common_extra.append(raw)
        for panel in _as_paths(extra_panels):
            common_extra.extend(_panel_acl_targets(Path(panel)))
        for raw in _as_paths(extra_dirs):
            if os.path.lexists(raw):
                common_extra.append(raw)
        for raw in _as_paths(extra_workspaces):
            if os.path.lexists(raw):
                common_extra.append(raw)
        common_extra = _dedup_paths(common_extra)

        stats["profiles"] = len(records)
        stats["sids"] = len(records)
        stats["junctions"] = len(junctions)
        stats["profile_names"] = sorted({r["name"] for r in records.values() if r.get("name")})
        stats["junction_names"] = [Path(link).name for link, _target in junctions]

        if dry_run:
            # 只读：只预算每条记录要处理的 ACE 目标数，不调用 icacls、不删除。
            stats["ace_targets"] = sum(
                len(_record_acl_targets(rec, common_extra)) for rec in records.values())
            stats["remaining_tlh_profiles"] = sum(
                1 for moniker in _mapping_monikers().values()
                if str(moniker).lower().startswith(_TLH_PREFIXES))
            stats["remaining_junctions"] = len(_list_alias_junctions())
            return stats

        results: list[dict[str, Any]] = []
        for rec in records.values():
            try:
                results.append(_cleanup_record(
                    rec, extra_targets=common_extra, prune_state=False,
                    delete_alias=False))
            except Exception as exc:  # noqa: BLE001
                failed = _failed_record(rec, exc)
                results.append(failed)
                errors.extend(failed["errors"])
        stats["profiles_deleted"] = sum(1 for r in results if r.get("profile_deleted"))
        stats["profiles_failed"] = sum(1 for r in results if not r.get("profile_deleted"))
        stats["ace_targets"] = sum(int(r.get("acl_targets") or 0) for r in results)
        stats["ace_ok"] = sum(int(r.get("ace_ok") or 0) for r in results)
        stats["ace_errors"] = sum(int(r.get("ace_errors") or 0) for r in results)
        for rec_result in results:
            errors.extend(rec_result.get("errors") or [])

        for link, _target in junctions:
            try:
                removed, err = _remove_alias(link)
            except Exception as exc:  # noqa: BLE001
                removed = False
                err = f"删除别名异常（{link}）：{type(exc).__name__}: {exc}"
            if err:
                errors.append(err)
            if removed:
                stats["junctions_removed"] += 1
            elif os.path.lexists(link):
                stats["junctions_failed"] += 1

        root = _alias_root()
        try:
            if root.is_dir() and not any(root.iterdir()):
                os.rmdir(root)
                stats["alias_root_removed"] = True
        except OSError as exc:
            errors.append(f"删除空别名根失败（{root}）：{exc}")

        removed_state = 0
        for path in state_paths:
            if path.exists():
                removed_state += _state_remove_matching(
                    names=all_names, sids=set(records), path=path)
        stats["state_entries_removed"] = removed_state

        with _PROFILE_LOCK:
            _PROFILES.clear()

        stats["remaining_tlh_profiles"] = sum(
            1 for moniker in _mapping_monikers().values()
            if str(moniker).lower().startswith(_TLH_PREFIXES))
        stats["remaining_junctions"] = len(_list_alias_junctions())
        return stats
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cleanup_all 失败：{type(exc).__name__}: {exc}")
        return stats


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

    def cleanup(self) -> dict[str, Any]:
        """回收本进程 `_PROFILES` 里创建的 profile/SID/别名/ACE。

        幂等、best-effort、不抛异常；清空本进程缓存。若 profile 删除失败（例如
        仍有 worker 占着），状态记录会保留，供下次 cleanup/启动清理重试；下次
        run 会按同一 profile/SID 重新授权，不会复用已被撤掉 ACL 的缓存。
        状态文件里不属于本进程的记录不动。
        """
        try:
            with _PROFILE_LOCK:
                records = [{"name": prof.name, "sid": prof.sid,
                            "workspace": prof.workspace, "alias": prof.alias}
                           for prof in _PROFILES.values()]
                _PROFILES.clear()
                results: list[dict[str, Any]] = []
                for rec in records:
                    try:
                        results.append(_cleanup_record(rec, prune_state=True,
                                                       delete_alias=True))
                    except Exception as exc:  # noqa: BLE001
                        results.append(_failed_record(rec, exc))
                return _summarize(results)
        except Exception as exc:  # noqa: BLE001
            out = _empty_summary()
            out["errors"].append(f"cleanup 失败：{type(exc).__name__}: {exc}")
            return out

    def cleanup_stale(self) -> dict[str, Any]:
        """按本安装状态文件回收上次遗留的 profile/SID/别名/ACE（启动清理用）。

        只认状态文件里、名字或注册表 Moniker 属于 TLH 的记录；不扫描注册表里
        其它安装的 TLH profile，也不碰非 TLH profile。幂等、不抛异常。
        """
        try:
            records = _read_state_file()
            active_names = {p.name for p in _PROFILES.values()}
            active_sids = {p.sid for p in _PROFILES.values()}
            mappings = _mapping_monikers()
            results: list[dict[str, Any]] = []
            skipped = 0
            for name, rec in records.items():
                sid = str(rec.get("sid") or "")
                if name in active_names or (sid and sid in active_sids):
                    skipped += 1
                    continue
                if not _is_tlh_record(rec, mappings):
                    skipped += 1
                    continue
                item = dict(rec)
                item.setdefault("name", name)
                try:
                    results.append(_cleanup_record(item, prune_state=True, delete_alias=True))
                except Exception as exc:  # noqa: BLE001
                    results.append(_failed_record(item, exc))
            out = _summarize(results)
            out["skipped"] = skipped
            return out
        except Exception as exc:  # noqa: BLE001
            out = _empty_summary()
            out["errors"].append(f"cleanup_stale 失败：{type(exc).__name__}: {exc}")
            return out

    def cleanup_on_exit(self) -> dict[str, Any]:
        """退出清理：本进程创建的 + 状态文件里仍记着的本安装资源；不抛异常。"""
        return _merge_summaries(self.cleanup(), self.cleanup_stale())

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
