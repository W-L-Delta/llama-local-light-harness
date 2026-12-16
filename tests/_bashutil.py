# -*- coding: utf-8 -*-
"""测试共用：找 bash。

Linux 上 ``shutil.which("bash")`` 就够了；Windows 开发机 / CI 的 Git Bash
通常在 PATH 之外（``C:\\Program Files\\Git\\usr\\bin\\bash.exe``），只查 PATH
会让所有 Linux 脚本测试静默 skip。这里统一从 git 安装位置反推 bash.exe，
避免每个测试文件各写一份、修一处漏一处（P2-33）。
"""
from __future__ import annotations

import shutil
from pathlib import Path


def find_bash() -> str:
    """返回一个可用的 bash 路径；找不到返回空串。"""
    found = shutil.which("bash")
    # Windows 装了 WSL 后 System32\\bash.exe 是 WSL 启动器，不能拿来跑仓库里的 Git Bash 测试。
    if found and "system32" not in found.lower():
        return found
    cands: list[Path] = []
    git = shutil.which("git")
    if git:
        g = Path(git).resolve()
        # <git>\\cmd\\git.exe、<git>\\bin\\git.exe 两种布局都要覆盖
        cands += [g.parent / "bash.exe",
                  g.parent.parent / "usr" / "bin" / "bash.exe",
                  g.parent.parent / "bin" / "bash.exe"]
    cands.append(Path(r"C:\Program Files\Git\usr\bin\bash.exe"))
    for cand in cands:
        if cand.exists():
            return str(cand)
    return ""
