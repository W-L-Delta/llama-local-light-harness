# -*- coding: utf-8 -*-
"""clipboard 工具后端：读写系统文本剪贴板（host-side 工具）。

- 权限按设计为 write；入口复查最低权限。主代理需把 clipboard 标记为 host-side，
  并在沙箱外执行（剪贴板属于宿主会话资源，不能放进普通 worker）。
- 长度上限：写入拒绝超长文本；读取最多取 MAX_CLIPBOARD_CHARS + 1 个字符再截断。
- 内容只作为工具结果返回/写入系统剪贴板，本模块不写日志、不把内容拼进错误信息。
- 平台：Windows 用 ctypes（user32/kernel32）；Linux 按可用命令（Wayland 的 wl-paste/
  wl-copy，X11 的 xclip/xsel）；macOS 用 pbpaste/pbcopy；无图形环境明确失败。
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import time

from core.platform import IS_WIN
from tools_catalog import CREATE_NO_WINDOW
from tools_common import _err
from tools_extra2_util import require_level

MAX_CLIPBOARD_CHARS = 100_000
_COMMAND_TIMEOUT = 5.0
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


class ClipboardError(ValueError):
    """剪贴板操作的可预期失败（带下一步提示），不包含剪贴板内容。"""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


# ---------------------------------------------------------------------------
# Windows (ctypes)
# ---------------------------------------------------------------------------
def _win_clipboard_libs():
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
    kernel32.GlobalFree.restype = wintypes.HANDLE
    kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    return user32, kernel32


def _open_clipboard(user32) -> None:
    for attempt in range(10):
        if user32.OpenClipboard(None):
            return
        time.sleep(0.03 * (attempt + 1))
    raise ClipboardError("无法打开系统剪贴板（可能被其它程序占用）",
                         "稍后重试；若持续失败请检查当前会话是否可访问剪贴板")


def _clipboard_read_windows() -> str:
    user32, kernel32 = _win_clipboard_libs()
    _open_clipboard(user32)
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            raise ClipboardError("无法锁定剪贴板内容", "稍后重试")
        try:
            # 先按 GlobalSize 限制读取长度，避免短缓冲区被按固定上限越界读取。
            size = int(kernel32.GlobalSize(handle))
            max_chars = min(size // 2, MAX_CLIPBOARD_CHARS + 1)
            if max_chars <= 0:
                return ""
            text = ctypes.wstring_at(ptr, max_chars)
            return text.split("\x00", 1)[0]
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _clipboard_write_windows(text: str) -> None:
    user32, kernel32 = _win_clipboard_libs()
    data = (text + "\0").encode("utf-16-le")
    handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
    if not handle:
        raise ClipboardError("无法分配剪贴板内存", "稍后重试；大文本可分段复制")
    try:
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            raise ClipboardError("无法锁存剪贴板内存", "稍后重试")
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        _open_clipboard(user32)
        try:
            if not user32.EmptyClipboard():
                raise ClipboardError("清空系统剪贴板失败", "检查当前会话权限")
            if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
                raise ClipboardError("写入系统剪贴板失败", "检查当前会话权限")
            handle = None  # 所有权已交给系统
        finally:
            user32.CloseClipboard()
    finally:
        if handle:
            kernel32.GlobalFree(handle)


# ---------------------------------------------------------------------------
# Linux / macOS（外部命令；文本走 stdin，不上命令行）
# ---------------------------------------------------------------------------
def _linux_commands() -> dict:
    wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    x11 = bool(os.environ.get("DISPLAY"))
    if not wayland and not x11:
        raise ClipboardError("无图形环境（未设置 DISPLAY / WAYLAND_DISPLAY），剪贴板不可用",
                             "在桌面会话中运行面板")
    read_cmd = write_cmd = None
    if wayland and shutil.which("wl-paste") and shutil.which("wl-copy"):
        read_cmd = ["wl-paste", "--no-newline"]
        write_cmd = ["wl-copy"]
    if read_cmd is None and x11:
        if shutil.which("xclip"):
            read_cmd = ["xclip", "-selection", "clipboard", "-o"]
            write_cmd = ["xclip", "-selection", "clipboard", "-i"]
        elif shutil.which("xsel"):
            read_cmd = ["xsel", "--clipboard", "--output"]
            write_cmd = ["xsel", "--clipboard", "--input"]
    if read_cmd is None or write_cmd is None:
        raise ClipboardError("未找到可用的剪贴板命令（wl-paste/wl-copy、xclip 或 xsel）",
                             "安装其中一个工具后重试")
    return {"read": read_cmd, "write": write_cmd}


def _macos_commands() -> dict:
    read_exe = shutil.which("pbpaste")
    write_exe = shutil.which("pbcopy")
    if not read_exe or not write_exe:
        raise ClipboardError("未找到 pbpaste/pbcopy", "确认 macOS 命令行工具可用")
    return {"read": [read_exe], "write": [write_exe]}


def _read_command(argv: list[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=_COMMAND_TIMEOUT,
                              stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                              check=False)
    except subprocess.TimeoutExpired as exc:
        raise ClipboardError(f"读取剪贴板超时（{_COMMAND_TIMEOUT:g} 秒）",
                             "剪贴板服务无响应，稍后重试") from exc
    except OSError as exc:
        raise ClipboardError(f"读取剪贴板失败：{type(exc).__name__}: {exc}",
                             "确认剪贴板命令可执行") from exc
    if done.returncode != 0:
        raise ClipboardError(f"读取剪贴板失败（exit={done.returncode}）",
                             "确认图形会话与剪贴板服务可用")
    return (done.stdout or b"").decode("utf-8", "replace")


def _write_command(argv: list[str], text: str) -> None:
    try:
        done = subprocess.run(argv, input=text.encode("utf-8"), stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=_COMMAND_TIMEOUT,
                              creationflags=CREATE_NO_WINDOW, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ClipboardError(f"写入剪贴板超时（{_COMMAND_TIMEOUT:g} 秒）",
                             "剪贴板服务无响应，稍后重试") from exc
    except OSError as exc:
        raise ClipboardError(f"写入剪贴板失败：{type(exc).__name__}: {exc}",
                             "确认剪贴板命令可执行") from exc
    if done.returncode != 0:
        raise ClipboardError(f"写入剪贴板失败（exit={done.returncode}）",
                             "确认图形会话与剪贴板服务可用")


def _clipboard_read() -> str:
    if IS_WIN:
        return _clipboard_read_windows()
    if sys.platform == "darwin":
        return _read_command(_macos_commands()["read"])
    if os.name == "posix":
        return _read_command(_linux_commands()["read"])
    raise ClipboardError("当前平台不支持系统剪贴板", "仅支持 Windows / Linux 图形会话 / macOS")


def _clipboard_write(text: str) -> None:
    if IS_WIN:
        _clipboard_write_windows(text)
        return
    if sys.platform == "darwin":
        _write_command(_macos_commands()["write"], text)
        return
    if os.name == "posix":
        _write_command(_linux_commands()["write"], text)
        return
    raise ClipboardError("当前平台不支持系统剪贴板", "仅支持 Windows / Linux 图形会话 / macOS")


# ---------------------------------------------------------------------------
# handler
# ---------------------------------------------------------------------------
def _tool_clipboard(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """action=read 读取剪贴板文本；action=write 写入 text；返回 str 或 _err。"""
    bad = require_level("clipboard", level, "write")
    if bad:
        return bad
    action = str(args.get("action") or "read").strip().lower()
    if action in ("get", "read"):
        try:
            text = _clipboard_read()
        except ClipboardError as exc:
            return _err("clipboard", str(exc), exc.hint)
        except Exception as exc:  # noqa: BLE001 - 不回显可能含内容的异常文本
            return _err("clipboard", f"读取剪贴板失败：{type(exc).__name__}",
                        "确认当前是交互式图形会话并稍后重试")
        text = str(text or "")
        total = len(text)
        clipped = text[:MAX_CLIPBOARD_CHARS]
        if total > MAX_CLIPBOARD_CHARS:
            return (f"剪贴板文本超过上限（上限 {MAX_CLIPBOARD_CHARS} 字符），"
                    f"只显示前 {MAX_CLIPBOARD_CHARS} 字符：\n{clipped}\n…（内容已截断）")
        if not clipped:
            return "剪贴板为空（0 字符）"
        return f"剪贴板文本（{total} 字符）：\n{clipped}"
    if action in ("set", "write"):
        raw = args.get("text")
        if raw is None:
            raw = args.get("content")
        if raw is None:
            return _err("clipboard", "写入剪贴板缺少 text", '给出要写入的文本，例如 text="..."')
        if not isinstance(raw, str):
            return _err("clipboard", "text 必须是字符串", "数字/对象请先转成字符串")
        if len(raw) > MAX_CLIPBOARD_CHARS:
            return _err("clipboard", f"text 太长（{len(raw)} 字符，上限 {MAX_CLIPBOARD_CHARS}）",
                        "拆分后分次写入，或先写入文件")
        try:
            _clipboard_write(raw)
        except ClipboardError as exc:
            return _err("clipboard", str(exc), exc.hint)
        except Exception as exc:  # noqa: BLE001 - 不回显可能含内容的异常文本
            return _err("clipboard", f"写入剪贴板失败：{type(exc).__name__}",
                        "确认当前是交互式图形会话并稍后重试")
        return f"已写入系统剪贴板（{len(raw)} 字符）。"
    return _err("clipboard", f"未知 action：{action!r}",
                "action 只能是 read（读取）或 write（写入）")


__all__ = ["ClipboardError", "_tool_clipboard"]
