# -*- coding: utf-8 -*-
"""新增工具后端：copy_file / archive / http_local / screenshot / capture_window /
capture_desktop / clipboard。

本模块只提供 handler（签名 ``_tool_xxx(args, workspace, level, web_ok=None)``）与后端函数，
不修改 tools.py / tools_catalog.py / ctl.py / core.sandbox 等共享接线点：

- 权限：入口先复查最低权限（见 ``TOOL_MIN_LEVELS``），再按现有 core.paths.resolve_path
  习惯解析路径；read/write 只能工作区内，full 才允许越界（越界每次确认由审批层负责）。
- 覆盖已有目标前会调用 ``set_overwrite_hook`` 注入的 hook；默认无 hook。主代理接线时
  可接 ``core.checkpoints.snapshot_before``（需同时在 SNAPSHOT_TARGETS 里登记目标参数）。
- 敏感捕获（screenshot / capture_window / capture_desktop / clipboard）的 host-side 标记
  与审批由主代理接线（见 ``HOST_SIDE_TOOLS``）；本模块不绕过审批/审计/沙箱。

后端文件：
    tools_extra2_archive.py   archive（zip 创建/列出/解压）
    tools_extra2_net.py       http_local（loopback HTTP，默认关闭）
    tools_extra2_screen.py    screenshot / capture_desktop
    tools_extra2_win.py       capture_window（Windows ctypes PrintWindow）
    tools_extra2_clipboard.py clipboard（Windows ctypes / Linux 命令）
    tools_extra2_util.py      公共辅助
"""
from __future__ import annotations

import os
import uuid

from tools_common import _err
from tools_extra2_archive import _tool_archive
from tools_extra2_clipboard import _tool_clipboard
from tools_extra2_net import _tool_http_local
from tools_extra2_screen import _tool_capture_desktop, _tool_screenshot
from tools_extra2_util import (
    ensure_new_target,
    require_level,
    resolve_tool_path,
    set_overwrite_hook,
)
from tools_extra2_win import _tool_capture_window

_COPY_CHUNK = 1024 * 1024

# 建议的主代理接线元数据（与设计 §4 一致）：最低权限、host-side、覆盖前可快照工具。
TOOL_MIN_LEVELS = {
    "copy_file": "write", "archive": "write", "http_local": "full",
    "screenshot": "write", "capture_window": "full", "capture_desktop": "full",
    "clipboard": "write",
}
HOST_SIDE_TOOLS = frozenset({"http_local", "capture_window", "capture_desktop", "clipboard"})
OVERWRITE_SNAPSHOT_TOOLS = frozenset({
    "copy_file", "archive", "screenshot", "capture_window", "capture_desktop",
})


def _tool_copy_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """二进制安全复制文件：默认不覆盖；目标越界要求 full；覆盖前通知 hook。"""
    bad = require_level("copy_file", level, "write")
    if bad:
        return bad
    src_raw = str(args.get("path") or args.get("source") or "").strip()
    dst_raw = str(args.get("destination") or args.get("dest") or args.get("dest_path") or "").strip()
    if not src_raw:
        return _err("copy_file", "缺少 path（源文件）", "给出工作区内源文件路径，例如 src/data.bin")
    if not dst_raw:
        return _err("copy_file", "缺少 destination（目标路径）", "给出目标路径，例如 copy/data.bin")
    overwrite = args.get("overwrite") is True
    try:
        src = resolve_tool_path(workspace, src_raw, level)
        dst = resolve_tool_path(workspace, dst_raw, level)
    except PermissionError as exc:
        return _err("copy_file", str(exc),
                    "write 权限只能写工作区内；目标越界需要 full 权限并按提示确认")
    except (OSError, ValueError, RuntimeError) as exc:
        return _err("copy_file", f"路径无法解析：{exc}", "检查 path / destination 是否是合法路径")
    try:
        if not src.exists():
            return _err("copy_file", f"源文件不存在：{src}", "先用 list_dir / glob 找文件")
        if src.is_dir():
            return _err("copy_file", f"源是目录，copy_file 只复制单个文件：{src}",
                        "先逐个复制文件，或用 archive 打包目录")
        if not src.is_file():
            return _err("copy_file", f"源不是普通文件：{src}", "copy_file 只复制普通文件")
        if src.resolve() == dst.resolve():
            return _err("copy_file", "源和目标指向同一路径", "换一个 destination")
    except OSError as exc:
        return _err("copy_file", f"无法访问源/目标：{exc}", "检查路径权限后重试")
    err = ensure_new_target("copy_file", workspace, dst, overwrite, args)
    if err:
        return err
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _err("copy_file", f"无法创建目标目录：{exc}", "检查目标目录写权限与磁盘空间")
    part = dst.with_name(f".{dst.name}.{uuid.uuid4().hex[:10]}.part")
    total = 0
    try:
        with open(src, "rb") as fin, open(part, "wb") as fout:
            while True:
                chunk = fin.read(_COPY_CHUNK)
                if not chunk:
                    break
                fout.write(chunk)
                total += len(chunk)
            fout.flush()
            try:
                os.fsync(fout.fileno())
            except OSError:
                pass
        if not overwrite and (dst.exists() or dst.is_symlink()):
            raise FileExistsError(f"复制期间目标已出现：{dst}")
        os.replace(part, dst)
    except FileExistsError as exc:
        return _err("copy_file", str(exc), "换一个 destination，或传 overwrite=true")
    except OSError as exc:
        return _err("copy_file", f"复制失败：{type(exc).__name__}: {exc}",
                    "检查磁盘空间与源/目标权限；失败不会留下半截目标")
    finally:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
    return f"已复制：{src} → {dst}（{total} 字节，二进制安全）"


__all__ = [
    "_tool_archive", "_tool_capture_desktop", "_tool_capture_window", "_tool_clipboard",
    "_tool_copy_file", "_tool_http_local", "_tool_screenshot", "set_overwrite_hook",
    "HOST_SIDE_TOOLS", "OVERWRITE_SNAPSHOT_TOOLS", "TOOL_MIN_LEVELS",
]
