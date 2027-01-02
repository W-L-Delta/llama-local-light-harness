# -*- coding: utf-8 -*-
"""screenshot / capture_desktop 后端。

- screenshot：本地 SVG/HTML 或公网 URL → PNG。Edge/Chrome 无头模式按需启动，每次调用
  使用独立临时浏览器配置目录，结束后停止校验代理并清理临时目录；不常驻、不装新依赖。
  公网 URL 先过 core.net.safe_url；渲染强制走 core.webproxy 的本地 SSRF 校验代理，
  钉住初始主机解析 IP、关闭 Chromium 回环隐式绕过，重定向/子资源同样受校验代理约束。
- capture_desktop：PIL ImageGrab 截全屏（Windows/macOS；Linux 需图形环境与 Pillow 支持），
  无图形环境或权限不足时返回明确错误。
- 本模块不负责审批/审计；主代理接线时把 screenshot 归 write、capture_desktop 归 full
  并标记 host-side/敏感捕获。覆盖已有输出前走 tools_extra2_util 的 hook。
"""
from __future__ import annotations

import io
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from core import net
from core.platform import IS_WIN
from tools_catalog import CREATE_NO_WINDOW
from tools_common import _err
from tools_extra2_util import (
    clamp_float,
    clamp_int,
    ensure_new_target,
    output_png_path,
    require_level,
    resolve_tool_path,
    save_bytes_atomic,
    save_image_atomic,
)

MAX_PNG_BYTES = 64 * 1024 * 1024
MIN_SIZE = 64
MAX_SIZE = 4096
DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 800
DEFAULT_TIMEOUT = 30.0
MIN_TIMEOUT = 1.0
MAX_TIMEOUT = 60.0
DEFAULT_BUDGET_MS = 3000


class ScreenError(ValueError):
    """screenshot / capture_desktop 的可预期失败（带下一步提示）。"""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


def _raise(message: str, hint: str = ""):
    raise ScreenError(message, hint)


# ---------------------------------------------------------------------------
# 外部依赖（每项都做成薄封装，便于测试 mock；不在模块加载时启动任何进程）
# ---------------------------------------------------------------------------
def _find_edge() -> str:
    try:
        from core.fetch import find_edge
        return str(find_edge() or "")
    except Exception:  # noqa: BLE001 - 探测失败按没有浏览器处理
        return ""


def _resolver_flags(url: str) -> list[str]:
    try:
        from core.fetch import _resolver_rule
        return list(_resolver_rule(url))
    except net.SSRFBlocked:
        raise
    except Exception:  # noqa: BLE001 - 解析失败时交给校验代理重新校验
        return []


def _start_proxy(timeout: float):
    from core import webproxy
    return webproxy.start_proxy(timeout=timeout)


def _run_edge(cmd: list[str], timeout: float):
    return subprocess.run(cmd, capture_output=True, timeout=timeout,
                          creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)


def _tail(raw, limit: int = 300) -> str:
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[-limit:]


# ---------------------------------------------------------------------------
# PNG 解析 / region / 裁剪
# ---------------------------------------------------------------------------
def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        _raise("浏览器输出不是有效 PNG", "确认浏览器无头模式版本可正常截图")
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        _raise("截图尺寸无效（0 像素）", "检查 width/height 与页面渲染结果")
    return int(width), int(height)


def _parse_region(raw, width: int, height: int):
    """region 接受 {x,y,width,height} / [x,y,w,h] / "x,y,w,h"；越界直接拒绝。"""
    if raw is None or raw == "":
        return None
    try:
        if isinstance(raw, dict):
            x = int(raw.get("x", 0))
            y = int(raw.get("y", 0))
            w = int(raw.get("width", raw.get("w", 0)))
            h = int(raw.get("height", raw.get("h", 0)))
        elif isinstance(raw, (list, tuple)) and len(raw) == 4:
            x, y, w, h = (int(v) for v in raw)
        elif isinstance(raw, str):
            parts = [p for p in re.split(r"[,\s]+", raw.strip()) if p]
            if len(parts) != 4:
                _raise("region 字符串需要 4 个整数：x,y,width,height")
            x, y, w, h = (int(p) for p in parts)
        else:
            _raise("region 需为 {x,y,width,height} 或 [x,y,w,h]")
    except (TypeError, ValueError) as exc:
        _raise(f"region 参数不合法：{exc}", "例如 region={\"x\":0,\"y\":0,\"width\":800,\"height\":600}")
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        _raise("region 的 x/y 必须 >=0，width/height 必须 >0")
    if x + w > width or y + h > height:
        _raise(f"region 超出截图范围 {width}×{height}：x={x}, y={y}, width={w}, height={h}",
               "缩小 region，或调大 width/height")
    return x, y, w, h


def _crop_png(data: bytes, region) -> tuple[bytes, int, int]:
    x, y, w, h = region
    try:
        from PIL import Image
    except Exception as exc:  # noqa: BLE001
        raise ScreenError(f"缺少 Pillow，无法按区域裁剪：{type(exc).__name__}",
                          "安装 Pillow，或去掉 region 参数") from exc
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            cropped = img.crop((x, y, x + w, y + h))
            out = io.BytesIO()
            cropped.save(out, format="PNG")
            cropped.close()
        return out.getvalue(), w, h
    except Exception as exc:  # noqa: BLE001
        raise ScreenError(f"按区域裁剪失败：{type(exc).__name__}: {exc}") from exc


# ---------------------------------------------------------------------------
# 无头渲染
# ---------------------------------------------------------------------------
def _render_png(target_url: str, width: int, height: int, timeout: float, *, local: bool):
    edge = _find_edge()
    if not edge:
        _raise("没有可用的 Edge/Chromium 无头浏览器",
               "安装 Microsoft Edge 或 Chrome 后重试；本工具不会联网安装")
    proxy = None
    tmpdir = None
    try:
        try:
            proxy = _start_proxy(max(15.0, timeout + 5.0))
        except Exception as exc:  # noqa: BLE001
            raise ScreenError(f"渲染校验代理启动失败：{type(exc).__name__}: {exc}",
                              "安全起见无法在不启用 SSRF 校验代理的情况下渲染") from exc
        tmpdir = tempfile.mkdtemp(prefix="tlh-shot-")
        proxy_url = str(getattr(proxy, "url", "") or "")
        if not proxy_url:
            _raise("渲染校验代理未返回地址", "webproxy.start_proxy 接线可能有误")
        pin: list[str] = []
        if not local:
            try:
                pin = _resolver_flags(target_url)
            except net.SSRFBlocked as exc:
                raise ScreenError(str(exc), "只允许公网地址；本机/内网/云元数据地址被拒绝") from exc
        harden = ["--no-first-run", "--no-default-browser-check", "--disable-quic",
                  "--disable-background-networking", "--disable-component-update",
                  "--disable-default-apps", "--disable-sync", "--metrics-recording-only",
                  "--mute-audio", "--disable-extensions"]
        out_path = Path(tmpdir) / "screenshot.png"
        cmd = [edge, "--headless=new", "--disable-gpu", "--hide-scrollbars"]
        if not IS_WIN:
            cmd += ["--no-sandbox", "--disable-dev-shm-usage"]
        cmd += [*harden, f"--user-data-dir={Path(tmpdir) / 'profile'}",
                f"--window-size={width},{height}", f"--screenshot={out_path}",
                f"--virtual-time-budget={DEFAULT_BUDGET_MS}",
                f"--proxy-server={proxy_url}", "--proxy-bypass-list=<-loopback>",
                *pin, target_url]
        try:
            proc = _run_edge(cmd, timeout)
        except subprocess.TimeoutExpired as exc:
            raise ScreenError(f"渲染超时（{timeout:g} 秒），浏览器已终止",
                              "增大 timeout 或简化页面；检查目标是否可访问") from exc
        except OSError as exc:
            raise ScreenError(f"浏览器启动失败：{type(exc).__name__}: {exc}",
                              "确认浏览器可执行文件与系统权限") from exc
        returncode = int(getattr(proc, "returncode", 0) or 0)
        if returncode != 0:
            detail = _tail(getattr(proc, "stderr", b""))
            _raise(f"浏览器渲染失败（exit={returncode}）：{detail or '（无错误输出）'}",
                   "确认页面路径/URL 可访问，或换一个更简单的页面")
        if not out_path.is_file():
            _raise("浏览器没有生成截图文件",
                   "页面可能加载失败或浏览器版本不支持 --screenshot；查看 env_info 的浏览器版本")
        try:
            data = out_path.read_bytes()
        except OSError as exc:
            raise ScreenError(f"读取截图失败：{exc}") from exc
        if not data:
            _raise("截图文件为空")
        if len(data) > MAX_PNG_BYTES:
            _raise(f"截图超过大小上限（{len(data)} > {MAX_PNG_BYTES} 字节）",
                   "调小 width/height 或使用 region")
        actual_w, actual_h = _png_size(data)
        return data, actual_w, actual_h
    finally:
        if proxy is not None:
            try:
                proxy.stop()
            except Exception:  # noqa: BLE001
                pass
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


def _tool_screenshot(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """本地 SVG/HTML 或公网 URL 渲染为 PNG；返回路径/尺寸或 _err。"""
    bad = require_level("screenshot", level, "write")
    if bad:
        return bad
    url_raw = str(args.get("url") or "").strip()
    path_raw = str(args.get("path") or args.get("source") or "").strip()
    if url_raw and path_raw:
        return _err("screenshot", "path 和 url 只能给一个", "本地文件用 path；公网页面用 url")
    if not url_raw and not path_raw:
        return _err("screenshot", "缺少 path 或 url",
                    "给出工作区内 .svg/.html/.htm 文件，或公网 http/https URL")
    width = clamp_int(args.get("width"), DEFAULT_WIDTH, MIN_SIZE, MAX_SIZE)
    height = clamp_int(args.get("height"), DEFAULT_HEIGHT, MIN_SIZE, MAX_SIZE)
    timeout = clamp_float(args.get("timeout"), DEFAULT_TIMEOUT, MIN_TIMEOUT, MAX_TIMEOUT)
    overwrite = args.get("overwrite") is True
    try:
        target = output_png_path(workspace, level, args, default_dir="screenshots",
                                 default_stem="screenshot")
    except PermissionError as exc:
        return _err("screenshot", str(exc),
                    "write 权限只能输出到工作区内；需要越界请用 full 权限并按提示确认")
    except (OSError, ValueError, RuntimeError) as exc:
        return _err("screenshot", f"输出路径不合法：{exc}", "output 用工作区内以 .png 结尾的路径")
    local = bool(path_raw)
    try:
        if local:
            src = resolve_tool_path(workspace, path_raw, level)
            if not src.is_file():
                return _err("screenshot", f"本地文件不存在或不是普通文件：{src}",
                            "先用 list_dir / glob 找 .svg/.html 文件")
            if src.suffix.lower() not in (".svg", ".html", ".htm"):
                return _err("screenshot", f"不支持的本地文件类型：{src.suffix or '(无后缀)'}",
                            "本地渲染只支持 .svg / .html / .htm；其它图片用 view_image")
            target_url = src.resolve().as_uri()
            source_desc = str(src)
        else:
            if not re.match(r"^https?://", url_raw, re.I):
                return _err("screenshot", "只允许公网 http/https URL",
                            "不要用 file:/data:/ftp: 等协议；本地文件用 path")
            try:
                target_url = net.safe_url(url_raw)
            except net.SSRFBlocked as exc:
                return _err("screenshot", str(exc), "只允许公网地址；本机、内网、云元数据地址被拒绝")
            except ValueError as exc:
                return _err("screenshot", f"URL 校验失败：{exc}", "给出完整的公网 http/https URL")
            source_desc = target_url
    except PermissionError as exc:
        return _err("screenshot", str(exc), "读取工作区外文件需要 full 权限")
    except (OSError, ValueError, RuntimeError) as exc:
        return _err("screenshot", f"输入路径/URL 无法解析：{exc}", "检查 path / url")
    err = ensure_new_target("screenshot", workspace, target, overwrite, args)
    if err:
        return err
    try:
        data, actual_w, actual_h = _render_png(target_url, width, height, timeout, local=local)
        raw_region = args.get("region")
        if raw_region is None:
            raw_region = args.get("clip")
        region = _parse_region(raw_region, actual_w, actual_h)
        if region is not None:
            data, actual_w, actual_h = _crop_png(data, region)
            if len(data) > MAX_PNG_BYTES:
                _raise(f"裁剪后的截图超过大小上限（{len(data)} 字节）", "缩小 region 范围")
        save_bytes_atomic(target, data, overwrite=overwrite)
    except ScreenError as exc:
        return _err("screenshot", str(exc), exc.hint)
    except PermissionError as exc:
        return _err("screenshot", str(exc), "write 权限只能写入工作区内；越界需要 full")
    except FileExistsError as exc:
        return _err("screenshot", str(exc), "换一个 output，或传 overwrite=true")
    except (OSError, ValueError) as exc:
        return _err("screenshot", f"截图失败：{type(exc).__name__}: {exc}",
                    "检查浏览器、输出目录权限与磁盘空间；失败不会留下半截目标")
    return (f"已生成截图：{target}\n尺寸：{actual_w}×{actual_h}\n字节：{len(data)}\n"
            f"来源：{source_desc}\n查看图像可调用 view_image（需要当前模型具备视觉）。")


# ---------------------------------------------------------------------------
# capture_desktop
# ---------------------------------------------------------------------------
def _grab_desktop(all_screens: bool):
    if not IS_WIN and sys.platform != "darwin":
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            _raise("无图形环境（未设置 DISPLAY / WAYLAND_DISPLAY），无法截取桌面",
                   "在桌面会话中运行面板，或改用 screenshot 渲染本地文件")
    try:
        from PIL import ImageGrab
    except Exception as exc:  # noqa: BLE001
        raise ScreenError(f"缺少 Pillow/ImageGrab：{type(exc).__name__}",
                          "安装 Pillow 后重试") from exc
    try:
        try:
            image = ImageGrab.grab(all_screens=all_screens)
        except TypeError:
            image = ImageGrab.grab()
    except Exception as exc:  # noqa: BLE001 - 权限/会话/后端失败统一转明确错误
        raise ScreenError(f"截取桌面失败：{type(exc).__name__}: {exc}",
                          "确认在交互式桌面会话中运行、已授予屏幕录制权限，"
                          "且 Pillow 支持当前平台") from exc
    if image is None:
        _raise("截取桌面失败：ImageGrab 没有返回图像", "确认图形会话可用")
    return image


def _tool_capture_desktop(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """截取整个桌面/多屏并保存 PNG；返回路径/尺寸或 _err。"""
    bad = require_level("capture_desktop", level, "full")
    if bad:
        return bad
    all_screens = args.get("all_screens", True) is not False
    overwrite = args.get("overwrite") is True
    try:
        target = output_png_path(workspace, level, args, default_dir="screenshots",
                                 default_stem="desktop")
    except PermissionError as exc:
        return _err("capture_desktop", str(exc),
                    "full 权限下仍受路径解析约束；检查工作区/输出路径")
    except (OSError, ValueError, RuntimeError) as exc:
        return _err("capture_desktop", f"输出路径不合法：{exc}", "output 用 .png 结尾的路径")
    err = ensure_new_target("capture_desktop", workspace, target, overwrite, args)
    if err:
        return err
    image = None
    try:
        image = _grab_desktop(all_screens)
        width, height = image.size
        if not width or not height:
            _raise("桌面截图尺寸无效（0 像素）")
        save_image_atomic(target, image, overwrite=overwrite)
        size = target.stat().st_size if target.exists() else 0
    except ScreenError as exc:
        return _err("capture_desktop", str(exc), exc.hint)
    except FileExistsError as exc:
        return _err("capture_desktop", str(exc), "换一个 output，或传 overwrite=true")
    except (OSError, ValueError) as exc:
        return _err("capture_desktop", f"保存桌面截图失败：{type(exc).__name__}: {exc}",
                    "检查输出目录权限与磁盘空间；失败不会留下半截目标")
    finally:
        if image is not None:
            try:
                image.close()
            except Exception:  # noqa: BLE001
                pass
    return (f"已截取桌面：{target}\n尺寸：{width}×{height}\n字节：{size}\n"
            f"范围：{'全部屏幕' if all_screens else '主屏幕'}")


__all__ = ["ScreenError", "_tool_capture_desktop", "_tool_screenshot"]
