# -*- coding: utf-8 -*-
"""两端启动器一致性测试的共享夹具：定位 bash/PowerShell、生成临时 conf、跑真脚本。"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

CONF = """[models]
active = base

[model]
model = {model}

[server]
host = 127.0.0.1
port = 18080
threads = 8
parallel = 2
jinja = true

[gpu]
n_gpu_layers = 20
ctx_size = 16384
cache_type_k = Q4_0
cache_type_v = q4_0
flash_attn = off

[extra]
args = --no-warmup --verbose
"""


def _find_bash() -> str:
    found = shutil.which("bash")
    # Windows 装了 WSL 后 System32\\bash.exe 是 WSL 启动器，不能拿来跑仓库里的 Git Bash 测试。
    if found and "system32" not in found.lower():
        return found
    cands = []
    git = shutil.which("git")
    if git:
        g = Path(git).resolve()
        # <git>\cmd\git.exe、<git>\bin\git.exe 两种布局都要覆盖
        cands += [g.parent / "bash.exe",
                  g.parent.parent / "usr" / "bin" / "bash.exe",
                  g.parent.parent / "bin" / "bash.exe"]
    cands.append(Path(r"C:\Program Files\Git\usr\bin\bash.exe"))
    for cand in cands:
        if cand.exists():
            return str(cand)
    return ""


def _find_powershell() -> str:
    found = shutil.which("powershell")
    if found:
        return found
    cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(cand) if cand.exists() else ""


HAS_LAUNCHERS = bool(
    _find_bash() and _find_powershell() and (ROOT / "scripts" / "start-llama.sh").exists())
HAS_SWITCH_LAUNCHER = bool(_find_bash() and (ROOT / "scripts" / "start-llama.sh").exists())


def _bash_has_python3(bash):
    try:
        proc = subprocess.run([bash, "-c", "command -v python3"], capture_output=True,
                              text=True, timeout=30)
    except Exception:
        return False
    return proc.returncode == 0 and bool(proc.stdout.strip())


class LauncherParityCase(unittest.TestCase):
    """共享夹具：临时 conf、两侧启动器调用辅助。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="launcher-parity-"))
        model = cls.tmp / "m.gguf"
        model.write_text("not-a-real-model", encoding="ascii")
        cls.conf = cls.tmp / "c.ini"
        # 正斜杠路径：bash 与 PowerShell 都会原样返回，避免格式差异干扰对比
        cls.conf.write_text(CONF.format(model=str(model).replace("\\", "/")), encoding="utf-8")
        cls.bash = _find_bash()
        cls.pwsh = _find_powershell()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _run(self, cmd):
        env = dict(os.environ)
        git_usr = str(Path(self.bash).parent) if self.bash.lower().endswith("bash.exe") else ""
        if git_usr:
            env["PATH"] = git_usr + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=120)
        self.assertEqual(proc.returncode, 0, f"命令失败: {cmd}\nstderr={proc.stderr[-800:]}")
        return proc.stdout.split()

    def _both(self, conf):
        sh = self._run([self.bash, "scripts/start-llama.sh",
                        "--conf", str(conf), "--print-args"])
        ps = self._run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", "scripts/start-llama.ps1",
                        "-PrintArgs", "-ConfOverride", str(conf)])
        return sh, ps

    def _conf_with(self, name, server_lines="", card_lines=""):
        text = CONF.format(model=str(self.tmp / "m.gguf").replace("\\", "/"))
        if server_lines:
            text = text.replace("[server]\n", "[server]\n" + server_lines)
        if card_lines:
            text = text.replace("[gpu]\n", "[gpu]\n" + card_lines)
        conf = self.tmp / (name + ".ini")
        conf.write_text(text, encoding="utf-8")
        return conf
