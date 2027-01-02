# -*- coding: utf-8 -*-
"""tools_extra2 的公共辅助：权限复查、路径解析、覆盖前 hook、原子写入。

本模块与 tools_extra2.py 及其后端模块一起构成新增工具实现；不修改任何共享文件。
路径语义沿用 core.paths.resolve_path：read/write 只能在工作区内，full 才允许越界。
"""
from __future__ import annotations

import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable

from core.paths import resolve_path
from tools_catalog import LEVELS, level_of
from tools_common import _err

# 覆盖已有目标前调用：hook(tool, workspace, (目标绝对路径, ...), args)。
# args 是本次工具参数的浅拷贝（ctl 若注入 _conv 可据此写入对应会话的快照）。
# 返回值与异常都忽略（快照失败不能阻断工具，也不能把异常抛给面板）。
_OVERWRITE_HOOK: Callable[..., Any] | None = None


def set_overwrite_hook(hook: Callable[..., Any] | None):
    """注入覆盖前 hook（None 清除），返回先前 hook 以便调用方恢复；主代理可接快照层。"""
    global _OVERWRITE_HOOK
    previous = _OVERWRITE_HOOK
    _OVERWRITE_HOOK = hook if callable(hook) else None
    return previous


def notify_overwrite(tool: str, workspace: str, paths: Iterable[Path], args: dict | None = None) -> None:
    """通知 hook：即将覆盖这些已存在的目标（尽力而为，不抛异常）。"""
    hook = _OVERWRITE_HOOK
    items = tuple(str(p) for p in paths if p is not None)
    if hook is None or not items:
        return
    try:
        hook(tool, str(workspace or ""), items, dict(args) if isinstance(args, dict) else {})
    except Exception:  # noqa: BLE001 - 快照层失败不能影响主操作
        pass


def require_level(tool: str, level: str, minimum: str) -> dict | None:
    """工具入口的最低权限复查（tools.run 之外再兜一层，防止被直接调用绕过）。"""
    if level_of(level) >= LEVELS.get(minimum, 0):
        return None
    return _err(tool, f"权限不足：{tool} 需要 {minimum} 级别，当前 {level}",
                f"请操作者把工具权限调到「{minimum}」或更高")


def resolve_tool_path(workspace: str, rel: str, level: str) -> Path:
    """读/写通用解析：read/write 只能在工作区内，full 允许越界（与现有文件工具一致）。"""
    return resolve_path(workspace, rel, allow_outside=level_of(level) >= LEVELS["full"])


def clamp_int(value, default: int, lo: int, hi: int) -> int:
    """把参数夹进 [lo, hi]；空/非法值回退默认值。"""
    try:
        text = "" if value is None else str(value).strip()
        number = default if text == "" else int(float(text))
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(lo, min(hi, number))


def clamp_float(value, default: float, lo: float, hi: float) -> float:
    """浮点版夹取；NaN 回退默认值。"""
    try:
        text = "" if value is None else str(value).strip()
        number = default if text == "" else float(text)
    except (TypeError, ValueError, OverflowError):
        number = default
    if number != number:  # NaN
        number = default
    return max(lo, min(hi, number))


def output_png_path(workspace: str, level: str, args: dict, *, default_dir: str,
                    default_stem: str) -> Path:
    """确定 PNG 输出路径（显式 output/dest_path/destination/out，或工作区内默认名）。"""
    raw = ""
    for key in ("output", "dest_path", "destination", "out"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            raw = value.strip()
            break
    if not raw:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        raw = f"{default_dir}/{default_stem}-{stamp}-{secrets.token_hex(3)}.png"
    else:
        suffix = Path(raw).suffix.lower()
        if not suffix:
            raw += ".png"
        elif suffix != ".png":
            raise ValueError("输出文件必须以 .png 结尾")
    return resolve_tool_path(workspace, raw, level)


def ensure_new_target(tool: str, workspace: str, target: Path, overwrite: bool,
                      args: dict | None = None) -> dict | None:
    """目标已存在时默认拒绝；overwrite=true 时先通知覆盖 hook。返回错误 dict 或 None。"""
    try:
        exists = target.exists() or target.is_symlink()
    except OSError:
        exists = True
    if not exists:
        return None
    if target.is_dir():
        return _err(tool, f"目标是目录：{target}", "给出具体的 .png 文件名")
    if not overwrite:
        return _err(tool, f"目标已存在：{target}", "换一个目标路径，或传 overwrite=true 允许覆盖")
    notify_overwrite(tool, workspace, [target], args)
    return None


def _part_path(target: Path) -> Path:
    return target.with_name(f".{target.name}.{uuid.uuid4().hex[:10]}.part")


def _cleanup(part: Path) -> None:
    try:
        if part.exists():
            part.unlink()
    except OSError:
        pass


def save_bytes_atomic(target: Path, data: bytes, *, overwrite: bool) -> None:
    """同目录临时文件 + os.replace 原子落盘；未允许覆盖时发现目标出现就拒绝。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = _part_path(target)
    try:
        with open(part, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if not overwrite and (target.exists() or target.is_symlink()):
            raise FileExistsError(f"目标在写入期间已出现：{target}")
        os.replace(part, target)
    finally:
        _cleanup(part)


def save_image_atomic(target: Path, image, *, overwrite: bool) -> None:
    """PIL 图像原子保存为 PNG。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = _part_path(target)
    try:
        image.save(part, format="PNG")
        if not overwrite and (target.exists() or target.is_symlink()):
            raise FileExistsError(f"目标在写入期间已出现：{target}")
        os.replace(part, target)
    finally:
        _cleanup(part)


__all__ = [
    "clamp_float", "clamp_int", "ensure_new_target", "notify_overwrite", "output_png_path",
    "require_level", "resolve_tool_path", "save_bytes_atomic", "save_image_atomic",
    "set_overwrite_hook",
]
