# -*- coding: utf-8 -*-
"""工作区别名：用 Win32 reparse point API 建/删目录 junction，不经过命令行。"""
from __future__ import annotations

import ctypes
import hashlib
import os
import stat
import struct
from ctypes import wintypes
from pathlib import Path

from .contract import SandboxError
from .win_api import (
    FILE_FLAG_BACKUP_SEMANTICS,
    FILE_FLAG_OPEN_REPARSE_POINT,
    FSCTL_SET_REPARSE_POINT,
    GENERIC_WRITE,
    INVALID_HANDLE_VALUE,
    IO_REPARSE_TAG_MOUNT_POINT,
    OPEN_EXISTING,
    _grant,
    _kernel32,
)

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
