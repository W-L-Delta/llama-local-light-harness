# -*- coding: utf-8 -*-
"""S-03 启动器侧：`--print-server` / `-PrintServer` 必须拒绝目录 / 非文件（Windows 还要 `.exe`）。

API 侧的 `validate_server_exe` 由 `tests/test_llama_bin.py` 覆盖；这里单独测两端启动器：
- sh：显式 `[llama] server_exe` 与自动探测都要求「常规文件 + 可执行位」；目录在 POSIX 上
  也有 x 位，旧写法 `[ -x "$p" ]` 会返回 0 并打印目录（W9.1 声称「不可执行直接失败」）。
- ps1：常规文件 + `.exe`（Windows 无 x 位，以扩展名当可执行判定）。
- 显式 `server_exe` 不可用时不回退到自动探测。
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS1_PATH = ROOT / "scripts" / "start-llama.ps1"
SH_PATH = ROOT / "scripts" / "start-llama.sh"
PS1 = PS1_PATH.read_text(encoding="utf-8-sig")
SH_HELPER = ROOT / "scripts" / "start-llama-common.sh"
# 2026-12-23：start-llama.sh 拆出同目录 start-llama-common.sh；静态断言读合并文本（find_server 在 helper）。
SH = (SH_PATH.read_text(encoding="utf-8") +
      ("\n" + SH_HELPER.read_text(encoding="utf-8") if SH_HELPER.exists() else "")) if SH_PATH.exists() else ""


def _find_powershell():
    found = shutil.which("powershell")
    if found:
        return found
    cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(cand) if cand.exists() else ""


def _find_bash():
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


def _write_conf(path: Path, server_exe=None, backend=None):
    lines = []
    if backend:
        lines += ["[gpu]", "backend = %s" % backend, ""]
    if server_exe is not None:
        lines += ["[llama]", "server_exe = %s" % server_exe, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def _make_script(path: Path):
    """可执行的最小脚本：Git Bash 下带 shebang 即视为可执行，POSIX 再 chmod 755。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    try:
        path.chmod(0o755)
    except OSError:
        pass
    return path


class ShPrintServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = _find_bash()
        if not cls.bash or not SH:
            raise unittest.SkipTest("需要 bash 与 scripts/start-llama.sh")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="launcher-srv-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.conf = self.tmp / "llama.conf.ini"

    def _run(self, timeout=60):
        env = dict(os.environ, LLAMA_CPP_ROOT=str(self.tmp), LLAMA_PANEL_CONF=str(self.conf))
        git_usr = str(Path(self.bash).parent) if self.bash.lower().endswith("bash.exe") else ""
        if git_usr:
            env["PATH"] = git_usr + os.pathsep + env.get("PATH", "")
        return subprocess.run([self.bash, "scripts/start-llama.sh", "--print-server"],
                              cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=timeout)

    def test_explicit_executable_file_is_printed(self):
        exe = _make_script(self.tmp / "custom" / "llama-server")
        # 相对路径（相对 $LLAMA_CPP_ROOT）：与安装布局一致，避免 Windows 盘符路径在 bash 里的歧义
        _write_conf(self.conf, server_exe="custom/llama-server")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertEqual(Path(proc.stdout.strip()), exe)

    def test_directory_is_rejected(self):
        (self.tmp / "serverdir").mkdir()
        _write_conf(self.conf, server_exe="serverdir")
        proc = self._run()
        self.assertNotEqual(proc.returncode, 0, "目录不能当 llama-server（旧 [ -x dir ] 会误放行）")
        self.assertEqual(proc.stdout.strip(), "")
        self.assertIn("配置的 [llama] server_exe 不可用", proc.stderr)

    def test_non_executable_file_is_rejected_without_fallback(self):
        plain = self.tmp / "llama-server.txt"
        plain.write_text("not executable", encoding="ascii")
        auto = _make_script(self.tmp / "bin" / "cuda" / "llama-server")  # 自动探测本可命中
        _write_conf(self.conf, server_exe="llama-server.txt", backend="cuda")
        proc = self._run()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "", "显式 server_exe 不可用时不得回退到自动探测")
        self.assertIn("配置的 [llama] server_exe 不可用", proc.stderr)
        self.assertTrue(auto.exists())

    def test_auto_detected_directory_is_rejected(self):
        # 自动探测路径 bin/<backend>/llama-server 是目录：同样不能返回 0
        (self.tmp / "bin" / "cuda" / "llama-server").mkdir(parents=True)
        _write_conf(self.conf, server_exe=None, backend="cuda")
        proc = self._run()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "")

    def test_auto_detected_executable_is_printed(self):
        exe = _make_script(self.tmp / "bin" / "cuda" / "llama-server")
        _write_conf(self.conf, server_exe=None, backend="cuda")
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertEqual(Path(proc.stdout.strip()), exe)


@unittest.skipUnless(os.name == "nt" and _find_powershell(), "需要 Windows PowerShell")
class Ps1PrintServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ps = _find_powershell()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="launcher-ps-srv-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.conf = self.tmp / "llama.conf.ini"

    def _run(self, timeout=60):
        return subprocess.run([self.ps, "-NoProfile", "-ExecutionPolicy", "Bypass",
                               "-File", str(PS1_PATH), "-PrintServer",
                               "-ConfOverride", str(self.conf)],
                              cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)

    def test_exe_file_is_printed(self):
        exe = self.tmp / "llama-server-custom.exe"
        exe.write_bytes(b"")
        _write_conf(self.conf, server_exe=str(exe))
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        self.assertEqual(Path(proc.stdout.strip()), exe)

    def test_directory_is_rejected(self):
        d = self.tmp / "serverdir"
        d.mkdir()
        _write_conf(self.conf, server_exe=str(d))
        proc = self._run()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "")
        self.assertIn("找不到 llama-server.exe", proc.stderr)

    def test_non_exe_file_is_rejected(self):
        bad = self.tmp / "llama-server.txt"
        bad.write_bytes(b"")
        _write_conf(self.conf, server_exe=str(bad))
        proc = self._run()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "")
        self.assertIn("不是可执行文件", proc.stderr)
        self.assertIn(".exe", proc.stderr)

    def test_missing_path_is_rejected(self):
        _write_conf(self.conf, server_exe=str(self.tmp / "missing.exe"))
        proc = self._run()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), "")
        self.assertIn("找不到 llama-server.exe", proc.stderr)


class LauncherServerExeStaticTest(unittest.TestCase):
    """源码守卫：防止回退成只判存在/只判 x 位。"""

    def test_sh_requires_regular_file_and_exec_bit(self):
        if not SH:
            self.skipTest("当前分支没有 scripts/start-llama.sh")
        self.assertIn('[ -f "$p" ] && [ -x "$p" ]', SH)
        self.assertNotIn('if [ -x "$p" ]; then', SH, "目录在 POSIX 上也有 x 位，不能只判 -x")
        self.assertIn('[ -f "$c" ] && [ -x "$c" ]', SH)
        self.assertIn("配置的 [llama] server_exe 不可用（需要常规文件且有可执行权限）", SH)

    def test_ps1_requires_leaf_and_exe_extension(self):
        self.assertIn("function Get-ServerExeProblem", PS1)
        self.assertIn("Get-ServerExeProblem $Exe", PS1)
        self.assertIn("Get-ServerExeProblem $exePath", PS1)
        self.assertIn("-PathType Leaf", PS1)
        self.assertIn("-ne '.exe'", PS1)
        self.assertIn("不是可执行文件（llama-server 需要 .exe）", PS1)


if __name__ == "__main__":
    unittest.main()
