"""工作区路径规范化（纯函数，便于单元测试）。

Linux 上最常见的事故：配置是从 Windows 抄过来的，workspace 还是 `D:\\llama工作区`。
这种路径在 Linux 上会被当成相对路径，文件工具全落到奇怪的地方，模型会一直试错。
"""
from __future__ import annotations

import re
from pathlib import Path


def normalize_workspace(raw: str, root: Path, is_win: bool) -> tuple[str, str]:
    """把 [tools] workspace 规范成绝对路径，并返回一句人类可读的问题说明。"""
    text = str(raw or "").strip()
    if not text:
        return str(root / "workspace"), ""
    note = ""
    if not is_win and re.match(r"^[A-Za-z]:[\\/]", text):
        note = f"配置里的工作区是 Windows 路径（{text}），当前系统是 Linux，文件工具会找不到它"
    try:
        p = Path(text).expanduser()
    except (RuntimeError, KeyError, OSError):
        # POSIX 下 `~不存在的账户` 会让 Path.expanduser() 抛 RuntimeError
        # （getpwnam 找不到账户）；不能让它把 /api/tools 打成 500，回退默认工作区并提示。
        fallback = root / "workspace"
        return str(fallback), (f"工作区路径无法展开用户目录（{text}）："
                               f"当前系统没有这个用户，已回退到默认工作区 {fallback}")
    if not p.is_absolute():
        p = root / p
    try:
        p = p.resolve()
    except OSError:
        pass
    if not note and not p.is_dir():
        note = f"工作区目录不存在或不可访问：{p}"
    return str(p), note
