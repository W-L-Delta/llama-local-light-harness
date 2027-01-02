# -*- coding: utf-8 -*-
"""本机工具依赖探测（env_info 的扩展段；只读、不联网、不安装、不启动服务）。

探测方式只有三种：
- ``shutil.which`` 查 PATH 中的可执行文件；
- 浏览器固定的常见安装路径（少量候选，不扫描目录）；
- ``importlib.util.find_spec`` 查可选 Python 库是否可导入。

不运行浏览器/Office/PDF/剪贴板命令，不创建临时文件、不写入磁盘。所有探针可注入，
单个探针异常只影响该项并降级为缺失/未知；结果不缓存（由调用方决定缓存策略）。
"""
from __future__ import annotations

import importlib.util
import os
import platform
import shutil
from typing import Any, Mapping

_BROWSER_CANDIDATES = {
    "windows": (
        ("Chrome", ("chrome",), (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        )),
        ("Edge", ("msedge",), (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        )),
        ("Firefox", ("firefox",), (
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
        )),
    ),
    "posix": (
        ("Chrome", ("google-chrome", "google-chrome-stable", "chrome", "chromium",
                    "chromium-browser"), (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        )),
        ("Edge", ("microsoft-edge", "microsoft-edge-stable", "msedge"), (
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        )),
        ("Firefox", ("firefox",), (
            "/Applications/Firefox.app/Contents/MacOS/firefox",
        )),
    ),
}
COMMAND_SPECS = ("pandoc", "libreoffice", "soffice", "pdftoppm", "pdftotext")
MODULE_SPECS = (
    ("docx 库", ("docx",), "Word 文档可选库"),
    ("xlsx 库", ("openpyxl",), "工作簿可选库"),
    ("pptx 库", ("pptx",), "演示文稿可选库"),
    ("Pillow", ("PIL",), "截图/图像可选库"),
)
BUILTIN_OFFICE_TOOLS = (
    "read_document", "create_docx", "create_xlsx", "create_pptx",
    "edit_docx", "edit_xlsx", "edit_pptx", "diff_document", "pdf_pages",
)
STATUS_TEXT = {"ready": "就绪", "partial": "部分可用", "missing": "缺失", "unsupported": "不支持"}


def _system_name(system: Any = None) -> str:
    if system is not None:
        return str(system)
    try:
        return str(platform.system() or "")
    except Exception:  # noqa: BLE001 - 平台探测异常按未知系统处理
        return ""


def _which_first(names: tuple[str, ...], which=None) -> str:
    finder = which if which is not None else shutil.which
    for name in names:
        try:
            found = finder(name)
        except Exception:  # noqa: BLE001 - 单个命令探测异常不影响其余项
            found = None
        if found:
            return str(found)
    return ""


def _expand(path: str, env: Mapping[str, str] | None = None) -> str:
    text = str(path or "")
    values = env if env is not None else os.environ
    for key, value in values.items():
        text = text.replace(f"%{key}%", str(value))
    return text


def _file_exists(path: str, exists=None, env=None) -> bool:
    text = _expand(path, env)
    if not text or "%" in text:
        return False
    checker = exists if exists is not None else os.path.isfile
    try:
        return bool(checker(text))
    except Exception:  # noqa: BLE001 - 路径检查异常按不存在处理
        return False


# ---------------------------------------------------------------------------
# 单项探测
# ---------------------------------------------------------------------------
def probe_browsers(*, which=None, exists=None, system=None,
                   env: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """按固定候选找 Chrome/Edge/Firefox；只查 which 与少量固定路径，不启动浏览器。"""
    key = "windows" if _system_name(system).lower().startswith("win") else "posix"
    rows: list[dict[str, Any]] = []
    for label, names, fixed in _BROWSER_CANDIDATES[key]:
        path = _which_first(names, which)
        if not path:
            for candidate in fixed:
                expanded = _expand(candidate, env)
                if _file_exists(expanded, exists, env):
                    path = expanded
                    break
        rows.append({"label": label, "found": bool(path), "path": path})
    return rows


def probe_commands(*, which=None) -> list[dict[str, Any]]:
    """只查 PATH（不执行命令、不取版本）。"""
    rows: list[dict[str, Any]] = []
    for name in COMMAND_SPECS:
        path = _which_first((name,), which)
        rows.append({"label": name, "found": bool(path), "path": path})
    return rows


def probe_modules(*, find_spec=None) -> list[dict[str, Any]]:
    """用 find_spec 查可选库；不真正 import，单库异常标记 unknown。"""
    finder = find_spec if find_spec is not None else importlib.util.find_spec
    rows: list[dict[str, Any]] = []
    for label, names, note in MODULE_SPECS:
        found, status = False, "missing"
        for name in names:
            try:
                if finder(name) is not None:
                    found, status = True, "ready"
                    break
            except Exception:  # noqa: BLE001 - 探测异常降级为 unknown
                status = "unknown"
        rows.append({"label": label, "found": found, "status": status, "note": note})
    return rows


def probe_backends(*, browsers=(), modules=(), which=None,
                   env: Mapping[str, str] | None = None, system=None) -> list[dict[str, Any]]:
    """由浏览器/库探测结果派生截图与剪贴板后端可用性。"""
    browser_rows = {row.get("label"): row for row in browsers or ()}
    render = ""
    for label in ("Edge", "Chrome"):
        row = browser_rows.get(label) or {}
        if row.get("found"):
            render = str(row.get("path") or "")
            break
    pillow = any(row.get("label") == "Pillow" and row.get("found") for row in modules or ())
    name = _system_name(system).lower()
    windows = name.startswith("win")
    macos = name == "darwin"
    values = env if env is not None else os.environ
    display = str(values.get("DISPLAY") or "")
    wayland = str(values.get("WAYLAND_DISPLAY") or "")
    desktop = windows or macos or bool(display or wayland)
    rows: list[dict[str, Any]] = []
    rows.append({
        "label": "截图渲染（Edge/Chromium 无头）", "found": bool(render), "detail": render,
        "hint": "" if render else "安装 Microsoft Edge 或 Google Chrome，并确认其位于 PATH 或默认安装目录",
    })
    rows.append({
        "label": "区域裁剪（Pillow）", "found": bool(pillow),
        "detail": "Pillow 可用" if pillow else "未安装 Pillow",
        "hint": "" if pillow else "需要 region/裁剪时安装 Pillow；基础整页渲染不需要",
    })
    desktop_detail = "Windows 桌面" if windows else ("macOS 桌面" if macos else (
        f"DISPLAY={display or '未设置'}；WAYLAND_DISPLAY={wayland or '未设置'}"))
    rows.append({
        "label": "桌面会话", "found": desktop, "detail": desktop_detail,
        "hint": "" if desktop else "在图形桌面会话中运行面板",
    })
    clip_found, clip_detail, clip_hint = _clipboard_backend(
        which=which, windows=windows, macos=macos, display=display, wayland=wayland)
    rows.append({
        "label": "剪贴板后端", "found": clip_found, "detail": clip_detail,
        "hint": clip_hint,
    })
    return rows


def _clipboard_backend(*, which=None, windows: bool, macos: bool,
                       display: str, wayland: str) -> tuple[bool, str, str]:
    if windows:
        return True, "Windows 系统剪贴板 API（ctypes，标准库）", ""
    if macos:
        paste = _which_first(("pbpaste",), which)
        copy = _which_first(("pbcopy",), which)
        if paste and copy:
            return True, f"pbpaste/pbcopy [{paste}; {copy}]", ""
        return False, "未找到 pbpaste/pbcopy", "确认系统自带的 pbpaste/pbcopy 命令可用"
    if not display and not wayland:
        return False, "没有图形环境（DISPLAY/WAYLAND_DISPLAY 均未设置）", "在图形桌面会话中运行"
    way_paste = _which_first(("wl-paste",), which)
    way_copy = _which_first(("wl-copy",), which)
    if wayland and way_paste and way_copy:
        return True, "Wayland（wl-paste/wl-copy）", ""
    if display:
        xclip = _which_first(("xclip",), which)
        if xclip:
            return True, f"X11（xclip）[{xclip}]", ""
        xsel = _which_first(("xsel",), which)
        if xsel:
            return True, f"X11（xsel）[{xsel}]", ""
    return False, "未找到可用的剪贴板命令", "安装 wl-paste/wl-copy、xclip 或 xsel，并在图形会话运行"


# ---------------------------------------------------------------------------
# 工具就绪状态
# ---------------------------------------------------------------------------
def tool_readiness(*, browsers=(), commands=(), modules=(), backends=(),
                   system=None) -> list[dict[str, Any]]:
    """汇总各工具所需依赖、缺失项与下一步建议（不替代运行期错误提示）。"""
    windows = _system_name(system).lower().startswith("win")
    browser_rows = {row.get("label"): row for row in browsers or ()}
    module_rows = {row.get("label"): row for row in modules or ()}
    backend_rows = {row.get("label"): row for row in backends or ()}
    render = any((browser_rows.get(label) or {}).get("found") for label in ("Edge", "Chrome"))
    pillow = bool((module_rows.get("Pillow") or {}).get("found"))
    desktop = bool((backend_rows.get("桌面会话") or {}).get("found"))
    clipboard = bool((backend_rows.get("剪贴板后端") or {}).get("found"))
    builtin_hint = "内置实现只依赖 Python 标准库；docx/xlsx/pptx 库与 Office/PDF 命令不是必需"
    rows: list[dict[str, Any]] = []

    def add(tool: str, status: str, missing=(), hint: str = "") -> None:
        rows.append({"tool": tool, "status": status,
                     "missing": [str(item) for item in missing], "hint": hint})

    for tool in BUILTIN_OFFICE_TOOLS:
        add(tool, "ready", [], builtin_hint)
    add("view_image", "ready", [], "占位与编码走标准库；能否看图像取决于当前模型实例的视觉能力")
    if render:
        add("screenshot", "ready", [],
            "基础渲染就绪" + ("；region 裁剪还需要 Pillow" if not pillow else ""))
    else:
        missing = ["Edge/Chromium"]
        if not pillow:
            missing.append("Pillow（仅 region 裁剪需要）")
        add("screenshot", "missing", missing,
            "安装 Microsoft Edge 或 Google Chrome 后重试；本工具不联网安装")
    missing_capture = []
    if not pillow:
        missing_capture.append("Pillow")
    if not desktop:
        missing_capture.append("图形会话")
    if missing_capture:
        add("capture_desktop", "missing", missing_capture,
            "安装 Pillow 并在交互式桌面会话中运行")
    else:
        add("capture_desktop", "ready", [], "Pillow 与桌面会话可用")
    if not windows:
        add("capture_window", "unsupported", ["Windows"],
            "该工具仅支持 Windows；可改用 screenshot 或 capture_desktop")
    elif not pillow:
        add("capture_window", "missing", ["Pillow"], "安装 Pillow 后重试")
    else:
        add("capture_window", "ready", [], "Windows 窗口捕获与 Pillow 可用")
    if clipboard:
        add("clipboard", "ready", [], "系统剪贴板后端可用")
    else:
        if windows:
            hint = "确认系统剪贴板可用"
        elif _system_name(system).lower() == "darwin":
            hint = "确认 pbpaste/pbcopy 可用"
        else:
            hint = "安装 wl-paste/wl-copy、xclip 或 xsel，并在图形会话运行"
        add("clipboard", "missing", ["系统剪贴板后端"], hint)
    if render:
        add("export_pdf", "ready", [],
            "DOCX/XLSX/PPTX 走 Edge/Chromium 打印；Markdown/HTML 也可降级为纯文本 PDF")
    else:
        add("export_pdf", "partial", ["Edge/Chromium（仅 DOCX/XLSX/PPTX）"],
            "Markdown/HTML 可降级为纯文本 PDF；DOCX/XLSX/PPTX 需安装 Microsoft Edge 或 Google Chrome"
            "（可用 env_info 查看探测结果）")
    return rows


# ---------------------------------------------------------------------------
# 汇总与渲染
# ---------------------------------------------------------------------------
def collect_report(*, which=None, find_spec=None, exists=None,
                   env: Mapping[str, str] | None = None, system=None) -> dict[str, Any]:
    """返回结构化依赖报告（字段：browsers/commands/modules/backends/tools）。"""
    browsers = probe_browsers(which=which, exists=exists, system=system, env=env)
    commands = probe_commands(which=which)
    modules = probe_modules(find_spec=find_spec)
    backends = probe_backends(browsers=browsers, modules=modules, which=which,
                              env=env, system=system)
    tools = tool_readiness(browsers=browsers, commands=commands, modules=modules,
                           backends=backends, system=system)
    return {"browsers": browsers, "commands": commands, "modules": modules,
            "backends": backends, "tools": tools}


def render_sections(report: Mapping[str, Any] | None) -> str:
    """把结构化报告渲染成 env_info 追加段；缺字段时安全输出空段。"""
    data = report if isinstance(report, Mapping) else {}
    lines: list[str] = ["", "浏览器（只查 PATH 与常见安装路径，不启动浏览器）:"]
    for row in data.get("browsers") or ():
        label = str(row.get("label") or "")
        if row.get("found"):
            lines.append(f"- {label}: 可用 [{row.get('path')}]")
        else:
            lines.append(f"- {label}: 缺失（安装后重新探测；或加入 PATH）")
    lines.extend(["", "可选命令（只在 PATH 查找，不执行）:"])
    for row in data.get("commands") or ():
        label = str(row.get("label") or "")
        if row.get("found"):
            lines.append(f"- {label}: 在 PATH [{row.get('path')}]")
        else:
            lines.append(f"- {label}: 不在 PATH（可选，用于外部转换/渲染链路）")
    lines.extend(["", "可选 Python 库（内置 Office/PDF 实现不依赖它们）:"])
    for row in data.get("modules") or ():
        label = str(row.get("label") or "")
        note = str(row.get("note") or "")
        if row.get("found"):
            lines.append(f"- {label}: 已安装（{note}）")
        elif str(row.get("status") or "") == "unknown":
            lines.append(f"- {label}: 未知（探测异常；不影响内置实现）")
        else:
            lines.append(f"- {label}: 未安装（{note}，可选）")
    lines.extend(["", "截图/剪贴板后端:"])
    for row in data.get("backends") or ():
        label = str(row.get("label") or "")
        detail = str(row.get("detail") or "")
        hint = str(row.get("hint") or "")
        text = f"- {label}: {'可用' if row.get('found') else '不可用'}"
        if detail:
            text += f"（{detail}）"
        if not row.get("found") and hint:
            text += f"；建议：{hint}"
        lines.append(text)
    lines.extend(["", "工具依赖就绪状态:"])
    for row in data.get("tools") or ():
        tool = str(row.get("tool") or "")
        status = STATUS_TEXT.get(str(row.get("status") or ""), "未知")
        text = f"- {tool}: {status}"
        missing = [str(item) for item in (row.get("missing") or ()) if str(item)]
        if missing:
            text += "（缺少：" + "、".join(missing) + "）"
        hint = str(row.get("hint") or "")
        if hint:
            prefix = "；建议：" if status in ("缺失", "部分可用") else "；说明："
            text += prefix + hint
        lines.append(text)
    return "\n".join(lines)


__all__ = [
    "BUILTIN_OFFICE_TOOLS", "COMMAND_SPECS", "MODULE_SPECS", "collect_report",
    "probe_backends", "probe_browsers", "probe_commands", "probe_modules",
    "render_sections", "tool_readiness",
]
