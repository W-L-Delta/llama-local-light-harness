# -*- coding: utf-8 -*-
"""test_llama_bin 的共享夹具：造可执行文件、假 Handler、PowerShell / Git Bash 定位。"""
import os
import shutil
from pathlib import Path


def find_powershell():
    found = shutil.which("powershell")
    if found:
        return found
    cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(cand) if cand.exists() else ""


def find_bash():
    found = shutil.which("bash")
    # Windows 装了 WSL 后 System32\\bash.exe 是 WSL 启动器，不能拿来跑仓库里的 Git Bash 测试。
    if found and "system32" not in found.lower():
        return found
    cands = []
    git = shutil.which("git")
    if git:
        g = Path(git).resolve()
        cands += [g.parent / "bash.exe", g.parent.parent / "usr" / "bin" / "bash.exe",
                  g.parent.parent / "bin" / "bash.exe"]
    cands.append(Path(r"C:\Program Files\Git\usr\bin\bash.exe"))
    for cand in cands:
        if cand.exists():
            return str(cand)
    return ""


def make(path: Path, executable=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    if executable and os.name != "nt":
        path.chmod(0o755)
    return path


class FakeHandler:
    def __init__(self):
        self.sent = None

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent
