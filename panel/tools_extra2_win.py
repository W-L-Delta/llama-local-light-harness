# -*- coding: utf-8 -*-
"""capture_window 后端：Windows 优先用 ctypes PrintWindow 截取指定窗口。

- 平台：仅 Windows 实现；Linux/Wayland 等明确返回“不支持”，不假装成功。
- 窗口选择：hwnd 精确指定，或 title 子串匹配（仅可见、非空标题的顶层窗口）；多个匹配时
  返回候选列表并提示改用 hwnd，不猜测。
- 捕获：ctypes + PrintWindow(PW_RENDERFULLCONTENT)，失败时（窗口可见且未最小化）回退到
  PIL ImageGrab 截取窗口屏幕区域；找不到窗口/无权限/最小化都转成明确错误。
- 限制：DPI 缩放、硬件加速画面、UAC 提权窗口可能截不到真实内容；Windows 之外不支持。
"""
from __future__ import annotations

import ctypes

from core.platform import IS_WIN
from tools_common import _err
from tools_extra2_util import (
    ensure_new_target,
    output_png_path,
    require_level,
    save_image_atomic,
)

MAX_WINDOW_DIM = 16384
MAX_WINDOW_PIXELS = 100_000_000
PW_RENDERFULLCONTENT = 0x00000002
_HINT = "让窗口保持可见、未最小化后重试；跨权限（UAC 提权）窗口或硬件加速画面可能无法截取"


class WindowCaptureError(ValueError):
    """capture_window 的可预期失败（带下一步提示）。"""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


def _raise(message: str, hint: str = ""):
    raise WindowCaptureError(message, hint)


def _win_libs():
    """绑定 user32/gdi32 的 argtypes/restype，避免 64 位句柄被截断。"""
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.GetWindowDC.restype = wintypes.HANDLE
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HANDLE]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.UINT]
    user32.PrintWindow.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.EnumWindows.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HANDLE]
    gdi32.CreateCompatibleDC.restype = wintypes.HANDLE
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HANDLE
    gdi32.SelectObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    gdi32.SelectObject.restype = wintypes.HANDLE
    gdi32.GetDIBits.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.UINT,
                               wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HANDLE]
    gdi32.DeleteDC.restype = wintypes.BOOL
    return user32, gdi32, wintypes


def _window_title(user32, wintypes, hwnd: int) -> str:
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _parse_hwnd(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value or "").strip()
    if not text:
        return None
    try:
        number = int(text, 16) if text.lower().startswith("0x") else int(text, 10)
    except ValueError:
        return None
    return number if number > 0 else None


def _find_windows_by_title(needle: str) -> list[dict]:
    """枚举可见、非空标题的顶层窗口，返回标题包含 needle 的 [{hwnd, title}]。"""
    if not IS_WIN:
        _raise("capture_window 仅支持 Windows")
    user32, _gdi32, wintypes = _win_libs()
    needle_low = str(needle or "").casefold()
    found: list[dict] = []

    def _callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            title = _window_title(user32, wintypes, hwnd)
            if title and needle_low in title.casefold():
                found.append({"hwnd": int(hwnd), "title": title})
        except Exception:  # noqa: BLE001 - 单个窗口读标题失败不影响枚举
            pass
        return True

    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_callback)
    ok = user32.EnumWindows(proc, 0)
    if not ok:
        err = ctypes.get_last_error()
        _raise(f"枚举窗口失败（WinError {err}）", _HINT)
    return found


def _grab_screen_rect(left: int, top: int, width: int, height: int):
    try:
        from PIL import ImageGrab
        return ImageGrab.grab(bbox=(left, top, left + width, top + height), all_screens=True)
    except Exception as exc:  # noqa: BLE001
        raise WindowCaptureError(
            f"PrintWindow 失败，回退屏幕区域抓取也失败：{type(exc).__name__}: {exc}",
            _HINT) from exc


def _capture_window_image(hwnd: int):
    """用 PrintWindow 抓取窗口位图（失败时回退屏幕区域）；返回 PIL.Image。"""
    if not IS_WIN:
        _raise("capture_window 仅支持 Windows")
    user32, gdi32, wintypes = _win_libs()
    if not user32.IsWindow(hwnd):
        _raise(f"窗口句柄无效或已关闭：{hwnd}", "窗口可能已关闭，请重新选择窗口")
    if user32.IsIconic(hwnd):
        _raise("窗口已最小化，无法保证截到内容", "请先恢复窗口（不要最小化）再重试")
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        _raise(f"无法读取窗口位置（WinError {ctypes.get_last_error()}）", _HINT)
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width <= 0 or height <= 0:
        _raise("窗口尺寸为 0（可能已最小化或刚创建）", "恢复窗口到正常大小后重试")
    if width > MAX_WINDOW_DIM or height > MAX_WINDOW_DIM or width * height > MAX_WINDOW_PIXELS:
        _raise(f"窗口尺寸过大：{width}×{height}", "只截取较小窗口，或改用 capture_desktop")
    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        _raise(f"无法获取窗口 DC（WinError {ctypes.get_last_error()}）", _HINT)
    mem_dc = None
    bitmap = None
    try:
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        if not mem_dc:
            _raise(f"创建兼容 DC 失败（WinError {ctypes.get_last_error()}）", _HINT)
        bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
        if not bitmap:
            _raise(f"创建窗口位图失败（WinError {ctypes.get_last_error()}）", _HINT)
        gdi32.SelectObject(mem_dc, bitmap)
        ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
        if not ok:
            ok = user32.PrintWindow(hwnd, mem_dc, 0)
        if not ok:
            return _grab_screen_rect(int(rect.left), int(rect.top), width, height)

        class _BitmapInfoHeader(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class _BitmapInfo(ctypes.Structure):
            _fields_ = [("bmiHeader", _BitmapInfoHeader),
                        ("bmiColors", wintypes.DWORD * 3)]

        bmi = _BitmapInfo()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BitmapInfoHeader)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # 负值 = top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(mem_dc, bitmap, 0, height,
                                ctypes.cast(buf, ctypes.c_void_p),
                                ctypes.cast(ctypes.byref(bmi), ctypes.c_void_p), 0)
        if lines == 0:
            _raise(f"读取窗口位图失败（WinError {ctypes.get_last_error()}）", _HINT)
        try:
            from PIL import Image
        except Exception as exc:  # noqa: BLE001
            raise WindowCaptureError(f"缺少 Pillow：{type(exc).__name__}",
                                     "安装 Pillow 后重试") from exc
        image = Image.frombuffer("RGBA", (width, height), buf.raw, "raw", "BGRA", 0, 1)
        return image.convert("RGB")
    except WindowCaptureError:
        raise
    except OSError as exc:
        raise WindowCaptureError(f"截取窗口失败：{type(exc).__name__}: {exc}", _HINT) from exc
    finally:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def _tool_capture_window(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """截取指定窗口（hwnd 或 title）并保存 PNG；仅 Windows。"""
    bad = require_level("capture_window", level, "full")
    if bad:
        return bad
    if not IS_WIN:
        return _err("capture_window", "capture_window 目前仅支持 Windows；当前平台明确不支持",
                    "Linux/Wayland 的窗口捕获尚未实现；可改用 screenshot（本地 SVG/HTML）"
                    "或 capture_desktop")
    overwrite = args.get("overwrite") is True
    hwnd_raw = args.get("hwnd")
    if hwnd_raw in (None, ""):
        hwnd_raw = args.get("handle")
    title_raw = args.get("title")
    window_raw = args.get("window")
    if title_raw in (None, "") and isinstance(window_raw, str):
        title_raw = window_raw
    if hwnd_raw in (None, "") and window_raw not in (None, "") and not isinstance(window_raw, str):
        hwnd_raw = window_raw
    if hwnd_raw not in (None, "") and title_raw not in (None, ""):
        return _err("capture_window", "hwnd 和 title 只能给一个",
                    "用 hwnd 精确指定，或用 title 子串匹配")
    if hwnd_raw in (None, "") and title_raw in (None, ""):
        return _err("capture_window", "缺少窗口选择条件（hwnd 或 title）",
                    '例如 hwnd=123456 或 title="记事本"')
    try:
        target = output_png_path(workspace, level, args, default_dir="screenshots",
                                 default_stem="window")
    except PermissionError as exc:
        return _err("capture_window", str(exc), "full 权限下仍受路径解析约束；检查输出路径")
    except (OSError, ValueError, RuntimeError) as exc:
        return _err("capture_window", f"输出路径不合法：{exc}", "output 用 .png 结尾的路径")
    image = None
    label = ""
    try:
        if hwnd_raw not in (None, ""):
            hwnd = _parse_hwnd(hwnd_raw)
            if hwnd is None:
                return _err("capture_window", f"hwnd 不合法：{str(hwnd_raw)[:40]!r}",
                            "用十进制或 0x 十六进制窗口句柄，例如 hwnd=0x1234")
            label = f"hwnd={hwnd}"
        else:
            needle = str(title_raw).strip()
            if not needle:
                return _err("capture_window", "title 不能为空", "给出窗口标题的一部分")
            matches = _find_windows_by_title(needle)
            if not matches:
                return _err("capture_window", f"未找到标题包含「{needle[:80]}」的可见窗口",
                            "换一个更准确的 title，或从操作者处取得 hwnd")
            if len(matches) > 1:
                shown = "；".join(f"hwnd={m['hwnd']}《{m['title'][:40]}》" for m in matches[:8])
                more = f" 等共 {len(matches)} 个" if len(matches) > 8 else ""
                return _err("capture_window", f"标题匹配到多个窗口：{shown}{more}",
                            "改用 hwnd 精确指定其中一个窗口")
            hwnd = int(matches[0]["hwnd"])
            label = f"《{matches[0]['title'][:80]}》（hwnd={hwnd}）"
        err = ensure_new_target("capture_window", workspace, target, overwrite, args)
        if err:
            return err
        image = _capture_window_image(hwnd)
        width, height = image.size
        if not width or not height:
            _raise("窗口截图尺寸无效（0 像素）")
        save_image_atomic(target, image, overwrite=overwrite)
        size = target.stat().st_size if target.exists() else 0
    except WindowCaptureError as exc:
        return _err("capture_window", str(exc), exc.hint)
    except FileExistsError as exc:
        return _err("capture_window", str(exc), "换一个 output，或传 overwrite=true")
    except (OSError, ValueError, ctypes.ArgumentError) as exc:
        return _err("capture_window", f"窗口捕获失败：{type(exc).__name__}: {exc}", _HINT)
    finally:
        if image is not None:
            try:
                image.close()
            except Exception:  # noqa: BLE001
                pass
    return (f"已截取窗口：{label}\n保存：{target}\n尺寸：{width}×{height}\n字节：{size}")


__all__ = ["WindowCaptureError", "_tool_capture_window"]
