# -*- coding: utf-8 -*-
"""同步脚本守卫（用户要求：开发更新必须能同步到本地实机）。

两层：
* 静态断言：排除项、默认不写入、不删除、目标校验、复制失败退出码（R-14）。
* 行为测试（真 PowerShell，仅 Windows）：在临时源/目标树上跑 `-Apply` / 默认 dry-run，
  验证 chat-app/lib、chat-app 根 WebView2 DLL、轮转日志、sync-linux-from-win.sh 真的
  没被同步；复制失败时进程退出码为 1。不会碰用户安装目录。
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = ROOT / "scripts" / "sync-install.ps1"
SRC = SRC_PATH.read_text(encoding="utf-8-sig")


def _find_powershell():
    for name in ("powershell", "pwsh"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        cand = (Path(os.environ.get("SystemRoot", r"C:\Windows"))
                / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
        if cand.exists():
            return str(cand)
    return None


class SyncScriptTest(unittest.TestCase):
    def test_excludes_runtime_data(self):
        for name in ("bin", "models", "logs", "data", "backups", "__pycache__"):
            self.assertIn("'" + name + "'", SRC, name)

    def test_never_overwrites_config(self):
        self.assertIn("llama.conf.ini", SRC)
        self.assertIn("skipFiles", SRC)
        self.assertIn("'*.log'", SRC, "日志不能同步")

    def test_excludes_rotated_logs(self):
        """R-14 / BV-01：panel.log.1 曾不被 *.log 匹配，dev 轮转日志覆盖过 live。"""
        self.assertIn("'*.log.*'", SRC, "轮转日志（panel.log.1 等）必须排除")

    def test_excludes_chat_app_lib_and_root_webview2_dlls(self):
        # §3.2「绝不覆盖 chat-app/lib/」；根目录 3 个 WebView2 DLL 是 setup/build 产物
        self.assertIn("'chat-app/lib'", SRC, "chat-app/lib 必须整目录排除")
        for dll in ("Microsoft.Web.WebView2.Core.dll",
                    "Microsoft.Web.WebView2.WinForms.dll",
                    "WebView2Loader.dll"):
            self.assertIn("'" + dll + "'", SRC, f"chat-app 根 {dll} 必须排除")
        # 带路径的排除项要按相对路径前缀匹配，不能只按单段目录名（否则永远匹配不上）
        self.assertIn("StartsWith($prefix + '\\')", SRC)

    def test_excludes_untracked_local_sync_script(self):
        # scripts/sync-linux-from-win.sh 按约定不入库，也不能被同步到 live
        self.assertIn("'sync-linux-from-win.sh'", SRC)

    def test_failed_copy_exits_nonzero(self):
        # R-14：复制失败不能静默 exit 0
        self.assertIn("if ($failed -gt 0)", SRC)
        self.assertIn("exit 1", SRC)

    def test_default_is_dry_run(self):
        self.assertIn("if (-not $Apply)", SRC)
        self.assertIn("-Apply", SRC)

    def test_hash_helper_avoids_get_filehash(self):
        # GitHub Windows runner 上 Get-FileHash 曾不可用（R-14 CI）；用 .NET SHA256 自带实现。
        self.assertIn("function Get-Sha256", SRC)
        self.assertNotIn("(Get-FileHash $f.FullName)", SRC)

    def test_does_not_delete(self):
        for danger in ("Remove-Item", "/PURGE", "Move-Item"):
            self.assertNotIn(danger, SRC, danger)

    def test_validates_both_sides(self):
        self.assertIn("缺 panel", SRC)
        self.assertIn("chat-app\\tlh.exe", SRC)


@unittest.skipUnless(_find_powershell() and os.name == "nt",
                     "sync-install.ps1 是 Windows PowerShell 脚本，行为测试仅在 Windows 跑")
class SyncBehaviorTest(unittest.TestCase):
    """真跑 sync-install.ps1（临时源/目标，不碰 D:\\llama.cpp，也不做备份）。"""

    @classmethod
    def setUpClass(cls):
        cls.pwsh = _find_powershell()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tlh-sync-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.source = self.tmp / "source"
        self.target = self.tmp / "target"
        self._build_tree()

    def _write(self, base: Path, rel: str, text: str) -> None:
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _build_tree(self):
        # 该同步的
        for rel, text in {
            "panel/app.py": "# app\n",
            "panel/keep.txt": "keep\n",
            "chat-app/src/Program.cs": "// program\n",
            "chat-app/tlh.exe": "fake-exe\n",
            "scripts/setup-linux.sh": "#!/usr/bin/env bash\n",
            "docs/guide.md": "# guide\n",
            "tests/test_demo.py": "# demo\n",
            "README.md": "# readme\n",
        }.items():
            self._write(self.source, rel, text)
        # 不该同步的：运行数据 / 配置 / 轮转日志 / 第三方库 / 根 DLL / 未跟踪本机脚本
        for rel in (
            "panel/panel.log",
            "panel/panel.log.1",
            "panel/panel.log.2",
            "panel/data/state.json",
            "panel/backups/bak.ini",
            "chat-app/lib/README.md",
            "chat-app/lib/Microsoft.Web.WebView2.Core.dll",
            "chat-app/Microsoft.Web.WebView2.Core.dll",
            "chat-app/Microsoft.Web.WebView2.WinForms.dll",
            "chat-app/WebView2Loader.dll",
            "scripts/llama.conf.ini",
            "scripts/llama.conf.local.ini",
            "scripts/sync-linux-from-win.sh",
            "logs/old.log",
        ):
            self._write(self.source, rel, "should-not-sync\n")
        # 目标：像真实安装目录（有 panel；已有运行数据与一份旧轮转日志）
        self._write(self.target, "panel/app.py", "# old app\n")
        self._write(self.target, "panel/data/keep.json", '{"keep": true}\n')
        self._write(self.target, "panel/panel.log.1", "LIVE-ROTATED-LOG\n")
        self._write(self.target, "chat-app/lib/Microsoft.Web.WebView2.Core.dll", "LIVE-LIB\n")

    def _run(self, *args, timeout=120):
        cmd = [self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", str(SRC_PATH),
               "-Source", str(self.source), "-Target", str(self.target), *args]
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)

    def _out(self, proc):
        return proc.stdout + proc.stderr

    def test_apply_syncs_code_and_keeps_runtime_data_out(self):
        proc = self._run("-Apply", "-NoBackup")
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        # 同步到的
        self.assertEqual((self.target / "panel" / "app.py").read_text(encoding="utf-8"), "# app\n")
        self.assertEqual((self.target / "panel" / "keep.txt").read_text(encoding="utf-8"), "keep\n")
        self.assertTrue((self.target / "chat-app" / "src" / "Program.cs").exists())
        self.assertTrue((self.target / "scripts" / "setup-linux.sh").exists())
        self.assertTrue((self.target / "README.md").exists())
        # 新增的（不该被同步的）一个都不该出现在目标里
        for rel in (
            "panel/panel.log",
            "panel/panel.log.2",
            "panel/data/state.json",
            "panel/backups/bak.ini",
            "chat-app/lib/README.md",
            "chat-app/Microsoft.Web.WebView2.Core.dll",
            "chat-app/Microsoft.Web.WebView2.WinForms.dll",
            "chat-app/WebView2Loader.dll",
            "scripts/llama.conf.ini",
            "scripts/llama.conf.local.ini",
            "scripts/sync-linux-from-win.sh",
            "logs/old.log",
        ):
            self.assertFalse((self.target / rel).exists(),
                             f"不该被同步到 live：{rel}\n{out}")
        # 目标已有运行数据 / 轮转日志 / 第三方库原样保留
        self.assertEqual((self.target / "panel" / "data" / "keep.json").read_text(encoding="utf-8"),
                         '{"keep": true}\n')
        self.assertEqual((self.target / "panel" / "panel.log.1").read_text(encoding="utf-8"),
                         "LIVE-ROTATED-LOG\n", "dev 的轮转日志不能覆盖 live 的 panel.log.1")
        self.assertEqual(
            (self.target / "chat-app" / "lib" / "Microsoft.Web.WebView2.Core.dll").read_text(
                encoding="utf-8"), "LIVE-LIB\n", "chat-app/lib 不能被仓库覆盖")

    def test_default_dry_run_does_not_write(self):
        proc = self._run()
        out = self._out(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("未写入", out)
        self.assertEqual((self.target / "panel" / "app.py").read_text(encoding="utf-8"),
                         "# old app\n", "默认 dry-run 不能改目标")
        self.assertFalse((self.target / "chat-app" / "src" / "Program.cs").exists())

    def test_copy_failure_exits_nonzero(self):
        # 目标里把 panel/sub 做成普通文件：panel/sub/blocked.txt 无法复制 → 失败计数 → exit 1
        self._write(self.source, "panel/sub/blocked.txt", "cannot-copy\n")
        (self.target / "panel" / "sub").write_text("i am a file\n", encoding="utf-8")
        proc = self._run("-Apply", "-NoBackup")
        out = self._out(proc)
        self.assertEqual(proc.returncode, 1, out)
        self.assertIn("失败: 1", out)
        self.assertIn("同步未完成", out)
        # 其他文件仍然复制了，失败只影响被挡住的那个（便于用户修复后重跑）
        self.assertEqual((self.target / "panel" / "app.py").read_text(encoding="utf-8"), "# app\n")
        self.assertFalse((self.target / "panel" / "sub" / "blocked.txt").exists())


if __name__ == "__main__":
    unittest.main()
