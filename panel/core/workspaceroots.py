# -*- coding: utf-8 -*-
"""工作区目录的路径归一与白名单判断（纯字符串语义，跨平台可测）。

会话索引里的路径可能来自另一平台（例如 Windows 的 `D:/ws` 在 Linux 上也要能判绝对与
包含关系），所以这里不依赖 `Path.is_absolute()` 与盘上目录是否存在，统一按字符串归一：
盘符/UNC 路径不区分大小写，POSIX 路径区分大小写；`.`/`..`/重复分隔符词法折叠。
需要触碰文件系统的只有 `root_problem` / `existing_dir` / `real_path`，供专用接口使用。
"""
from __future__ import annotations

import re
from pathlib import Path

from core.paths import normalize_raw

_DRIVE_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")
_UNC_RE = re.compile(r"^(?:\\\\|//)[^\\/]+[\\/][^\\/]+")


def _flavor(text: str) -> str:
    """已把反斜杠换成正斜杠的路径串 → 'drive' | 'unc' | 'posix' | ''（非绝对路径）。"""
    if _DRIVE_ABS_RE.match(text):
        return "drive"
    if _UNC_RE.match(text):
        return "unc"
    if text.startswith("/"):
        return "posix"
    return ""


def norm_path(raw) -> str:
    """归一化成绝对路径语义的可比较字符串；相对路径保持相对（不补前缀）。"""
    text = normalize_raw(raw).replace("\\", "/")
    if not text:
        return ""
    flavor = _flavor(text)
    prefix = ""
    rest = text
    if flavor == "drive":
        prefix = text[:2].lower()
        rest = text[2:]
    elif flavor in ("unc", "posix"):
        prefix = "//" if flavor == "unc" else "/"
        rest = text[2:] if flavor == "unc" else text[1:]
    parts: list[str] = []
    for seg in rest.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    if flavor in ("drive", "unc"):
        parts = [seg.lower() for seg in parts]
    if flavor == "drive":
        return prefix + "/" + "/".join(parts)      # d:/ws；根为 d:/
    if flavor == "unc":
        return "//" + "/".join(parts)
    if flavor == "posix":
        return "/" + "/".join(parts)
    return "/".join(parts)


def is_abs_path(raw) -> bool:
    """按字符串判断是否绝对路径（含盘符与 UNC，不依赖宿主平台）。"""
    return bool(_flavor(normalize_raw(raw).replace("\\", "/")))


def is_under(folder, root) -> bool:
    """folder 是否等于或位于 root 之下（仅按归一后的词法路径判断）。"""
    if not is_abs_path(folder) or not is_abs_path(root):
        return False
    nf, nr = norm_path(folder), norm_path(root)
    if not nf or not nr:
        return False
    if nf == nr:
        return True
    base = nr if nr.endswith("/") else nr + "/"
    return nf.startswith(base)


def under_any(folder, roots) -> bool:
    return any(is_under(folder, root) for root in (roots or ()) if root)


def same_path(a, b) -> bool:
    na, nb = norm_path(a), norm_path(b)
    return bool(na) and na == nb


def is_filesystem_root(raw) -> bool:
    """盘符根、POSIX /、UNC 根（\\\\server\\share 及其上级 \\\\server）都算文件系统根。"""
    text = normalize_raw(raw).replace("\\", "/")
    if not text:
        return False
    if re.match(r"^[A-Za-z]:/?$", text):
        return True
    if not text.startswith("/"):
        return False
    is_unc = text.startswith("//")
    prefix = "//" if is_unc else "/"
    parts = [p for p in text[len(prefix):].split("/") if p not in ("", ".", "..")]
    return len(parts) <= 2 if is_unc else not parts


def existing_dir(raw) -> bool:
    """路径存在且是目录（会解析符号链接）；非绝对或异常一律 False。"""
    if not is_abs_path(raw):
        return False
    try:
        return Path(normalize_raw(raw)).is_dir()
    except (OSError, ValueError):
        return False


def real_path(raw) -> str:
    """目录的真实路径（解析符号链接/短路径）；失败返回空串。"""
    text = normalize_raw(raw)
    if not text:
        return ""
    try:
        return str(Path(text).resolve())
    except (OSError, ValueError):
        return ""


def root_problem(raw) -> str:
    """总工作区校验：非空、绝对、存在且是目录、不是文件系统根。返回中文原因或空串。"""
    text = normalize_raw(raw)
    if not text:
        return "总工作区不能为空"
    if not is_abs_path(text):
        return f"总工作区必须是绝对路径：{text}"
    if is_filesystem_root(text) or is_filesystem_root(real_path(text)):
        return "总工作区不能是盘符根/文件系统根，请选一个子目录"
    if not existing_dir(text):
        return f"总工作区目录不存在或不可访问：{text}"
    return ""
