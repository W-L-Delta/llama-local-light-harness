# -*- coding: utf-8 -*-
"""原生文件选择框（W9）。

浏览器里的 ``<input type="file">`` 拿不到完整本地路径，大 GGUF 也不能上传，所以
“浏览…”必须由面板/外壳打开系统对话框。这里提供浏览器模式下的后端实现：

- Windows：无外壳时调用 PowerShell + ``System.Windows.Forms.OpenFileDialog``
  （WebView2 外壳内的对话框走 C# 侧的 ``OpenFileDialog``，见 ``chat-app/src/PickFile.cs``）；
- Linux：``DISPLAY`` / ``WAYLAND_DISPLAY`` 存在时依次尝试 ``zenity`` / ``kdialog``；
- 都没有：返回**可读错误**，由前端保留文本输入让操作者手填，不静默失败。

安全边界（W9-05）：这里只负责打开对话框并返回主动选中的路径；不提供目录
列举接口，``start_dir`` 只作为初始目录，不把任何目录内容回传给前端。

``kind=server`` 是聊天设置选 llama-server 用的（Windows 过滤 .exe，Linux 选可执行文件）。
``kind=lora``（只选 .gguf）与 ``kind=skill``（只选 .md）支持多选；其余 kind 始终单选。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from core.panelpaths import CREATE_NO_WINDOW, IS_WIN
from core.paths import normalize_raw

KINDS = ("model", "mtp", "engram", "mmproj", "server", "lora", "skill")
MULTI_KINDS = ("lora", "skill")
TITLES = {
    "model": "选择模型文件",
    "mtp": "选择草稿头文件",
    "engram": "选择 Engram 外置表",
    "mmproj": "选择视觉投影",
    "server": "选择 llama-server 可执行文件",
    "lora": "选择 LoRA 文件",
    "skill": "选择 Skill 文件",
}
DIALOG_TIMEOUT = 1800.0          # 挑文件可能要几分钟；超时后子进程会被杀掉
GGUF_FILTER_WIN = "GGUF 文件 (*.gguf)|*.gguf|所有文件 (*.*)|*.*"
MD_FILTER_WIN = "Markdown 文件 (*.md)|*.md|所有文件 (*.*)|*.*"
EXE_FILTER_WIN = "可执行文件 (*.exe)|*.exe|所有文件 (*.*)|*.*"
MD_FILTER_ZENITY = "--file-filter=Markdown 文件 (*.md) | *.md"
MD_FILTER_KDIALOG = "*.md|Markdown 文件 (*.md)"


def _decode(data: bytes | None) -> str:
    raw = data or b""
    for enc in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _start_dir(raw: str) -> str:
    """归一化初始目录；输入是文件时取它的父目录，不合法就当没给。"""
    text = normalize_raw(raw)
    if not text:
        return ""
    try:
        p = Path(text).expanduser()
        if p.is_file():
            p = p.parent
        elif not p.is_dir():
            return ""
        return str(p.resolve())
    except (OSError, RuntimeError, ValueError):
        return ""


def _home() -> str:
    try:
        return str(Path.home())
    except RuntimeError:
        return "/"


def pick_file(kind: str, start_dir: str = "", title: str = "") -> dict:
    """打开原生文件选择框（单选）。

    返回 ``{"ok": True, "path": ...}`` / ``{"ok": False, "canceled": True}`` /
    ``{"ok": False, "error": "..."}``。取消不算错误，调用方应静默处理。
    """
    result = _pick(kind, start_dir, title, multi=False)
    if result.get("ok"):
        paths = result.get("paths") or []
        if paths:
            return {"ok": True, "path": paths[0]}
        return {"ok": False, "error": "文件选择框没有返回路径，请手填路径"}
    return result


def pick_files(kind: str, start_dir: str = "", title: str = "", multi: bool = True) -> dict:
    """打开原生文件选择框（可多选）。

    ``multi`` 只对 ``lora`` / ``skill`` 生效（分别只接受 .gguf / .md）；其余 kind 保持
    单选，返回的 ``paths`` 只有一项。返回 ``{"ok": True, "paths": [...]}`` /
    ``{"ok": False, "canceled": True}`` / ``{"ok": False, "error": "..."}``。
    """
    result = _pick(kind, start_dir, title, multi=bool(multi))
    if result.get("ok"):
        paths = [p for p in (result.get("paths") or []) if p]
        if not paths:
            return {"ok": False, "error": "文件选择框没有返回路径，请手填路径"}
        return {"ok": True, "paths": paths}
    return result


def _pick(kind: str, start_dir: str, title: str, multi: bool) -> dict:
    key = str(kind or "").strip().lower()
    if key not in KINDS:
        return {"ok": False, "error": "未知文件类型：" + (key or "（空）")}
    label = str(title or "").strip()[:80] or TITLES[key]
    start = _start_dir(start_dir)
    select_multi = bool(multi) and key in MULTI_KINDS
    if IS_WIN:
        return _pick_windows(key, start, label, select_multi)
    return _pick_linux(key, start, label, select_multi)


def _win_filter(kind: str) -> str:
    if kind == "server":
        return EXE_FILTER_WIN
    if kind == "skill":
        return MD_FILTER_WIN
    return GGUF_FILTER_WIN


def _win_command(multi: bool = False) -> list[str]:
    exe = shutil.which("powershell.exe") or shutil.which("powershell")
    if not exe:
        return []
    multiselect = "$d.Multiselect = $true" if multi else "$d.Multiselect = $false"
    if multi:
        emit = ("if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
                "{ [Console]::Out.Write((ConvertTo-Json -InputObject @($d.FileNames) -Compress)); exit 0 } "
                "else { exit 3 }")
    else:
        emit = ("if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
                "{ [Console]::Out.Write($d.FileName); exit 0 } else { exit 3 }")
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        "$d.Title = $env:TLH_PICK_TITLE; "
        "if ($env:TLH_PICK_INIT -and (Test-Path -LiteralPath $env:TLH_PICK_INIT -PathType Container)) "
        "{ $d.InitialDirectory = $env:TLH_PICK_INIT }; "
        "$d.Filter = $env:TLH_PICK_FILTER; "
        "$d.CheckFileExists = $true; " + multiselect + "; $d.RestoreDirectory = $true; "
        + emit
    )
    return [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script]


def _pick_windows(kind: str, start: str, title: str, multi: bool) -> dict:
    cmd = _win_command(multi)
    if not cmd:
        return {"ok": False, "error": "找不到 powershell.exe，无法打开文件选择框，请手填路径"}
    env = os.environ.copy()
    env["TLH_PICK_TITLE"] = title
    env["TLH_PICK_INIT"] = start
    env["TLH_PICK_FILTER"] = _win_filter(kind)
    try:
        run = subprocess.run(
            cmd, capture_output=True, timeout=DIALOG_TIMEOUT,
            creationflags=CREATE_NO_WINDOW, env=env,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "文件选择超时，请手填路径"}
    except OSError as exc:
        return {"ok": False, "error": "文件选择框启动失败：" + str(exc)}
    out = _decode(run.stdout).strip()
    err = _decode(run.stderr).strip()
    if run.returncode == 0:
        if multi:
            try:
                data = json.loads(out)
            except (ValueError, TypeError):
                return {"ok": False, "error": "文件选择框返回了无法解析的结果，请手填路径"}
            if not isinstance(data, list) or not all(isinstance(p, str) for p in data):
                return {"ok": False, "error": "文件选择框返回了无法解析的结果，请手填路径"}
            paths = [p for p in data if isinstance(p, str) and p.strip()]
            if paths:
                return {"ok": True, "paths": paths}
            return {"ok": False, "error": "文件选择框没有返回路径，请手填路径"}
        if out:
            return {"ok": True, "paths": [out]}
    if run.returncode == 3:
        return {"ok": False, "canceled": True}
    return {"ok": False, "error": err or out or "文件选择框没有返回路径，请手填路径"}


def _which(preferred: str) -> list[str]:
    zenity = shutil.which("zenity")
    kdialog = shutil.which("kdialog")
    out: list[str] = []
    if preferred == "kdialog":
        for name, path in (("kdialog", kdialog), ("zenity", zenity)):
            if path:
                out.append(name)
    else:
        for name, path in (("zenity", zenity), ("kdialog", kdialog)):
            if path:
                out.append(name)
    return out


def _linux_filters(kind: str) -> tuple[str, str]:
    if kind == "server":
        return "--file-filter=可执行文件 | *", "*|可执行文件"
    if kind == "skill":
        return MD_FILTER_ZENITY, MD_FILTER_KDIALOG
    return "--file-filter=GGUF 文件 (*.gguf) | *.gguf", "*.gguf|GGUF 文件 (*.gguf)"


def _pick_linux(kind: str, start: str, title: str, multi: bool) -> dict:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return {"ok": False, "error": "当前无桌面会话，请手填路径"}
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    preferred = "kdialog" if "kde" in desktop else "zenity"
    tools = _which(preferred)
    if not tools:
        return {"ok": False, "error": "没有可用的文件对话框（zenity / kdialog），请手填路径"}
    zenity_filter, kdialog_filter = _linux_filters(kind)
    last_error = ""
    for tool in tools:
        if tool == "zenity":
            cmd = ["zenity", "--file-selection", "--title", title]
            if multi:
                cmd += ["--multiple", "--separator", "\n"]
            if start:
                cmd += ["--filename", start.rstrip("/") + "/"]
            cmd += [zenity_filter]
        else:
            cmd = ["kdialog", "--title", title, "--getopenfilename"]
            if multi:
                # kdialog 没有 --separator；--multiple 配合 --separate-output 才是逐行输出。
                cmd += ["--multiple", "--separate-output"]
            cmd += [start or _home(), kdialog_filter]
        try:
            run = subprocess.run(
                cmd, capture_output=True, timeout=DIALOG_TIMEOUT,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "文件选择超时，请手填路径"}
        except OSError as exc:
            last_error = str(exc)
            continue
        out = _decode(run.stdout)
        err = _decode(run.stderr).strip()
        if run.returncode == 0:
            if multi:
                # zenity / kdialog 按 \n 分隔多选结果；去掉每行可能的 \r 与空行。
                paths = [line.rstrip("\r") for line in out.split("\n")]
                paths = [line for line in paths if line]
                if paths:
                    return {"ok": True, "paths": paths}
            else:
                text = out.strip()
                if text:
                    return {"ok": True, "paths": [text]}
        if run.returncode == 1:
            return {"ok": False, "canceled": True}
        if err:
            last_error = err
        # zenity/kdialog 缺失时 shutil.which 已经拦过；走到这里通常是某个工具运行失败，
        # 换下一个可用工具再试一次。
    return {"ok": False, "error": last_error or "文件选择框没有返回路径，请手填路径"}
