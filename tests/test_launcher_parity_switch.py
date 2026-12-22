# -*- coding: utf-8 -*-
"""`start-llama.sh --<role>` 切角色要能处理带 UTF-8 BOM / CRLF 的 conf。

旧实现按 utf-8 读，带 BOM 的 [models] 匹配不到段头正则，会在文件头再插一个 [models]；
切换后 sh 读新角色、面板/ps1 读旧 active。这里跑真脚本（无 llama-server，
切换后启动阶段失败退出，但配置改写已完成），验证 BOM、单个 [models] 段与两端读取。
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    from _launcher_parity import (HAS_SWITCH_LAUNCHER, ROOT, _bash_has_python3,
                                  _find_bash, _find_powershell)
except ImportError:  # 从 repo 根以 tests.test_launcher_parity_switch 方式加载
    from tests._launcher_parity import (HAS_SWITCH_LAUNCHER, ROOT, _bash_has_python3,
                                        _find_bash, _find_powershell)


@unittest.skipUnless(HAS_SWITCH_LAUNCHER, "需要 bash 与 Linux 启动器")
class SwitchRoleBomTest(unittest.TestCase):
    """B-13：`start-llama.sh --<role>` 切角色要能处理带 UTF-8 BOM 的 conf。

    旧实现按 utf-8 读，`\\ufeff[models]` 匹配不到 `^\\s*\\[models\\]`，会在文件头再插一个
    [models]；切换后 sh 读新角色、面板/ps1 读旧 active。这里跑真脚本（无 llama-server，
    切换后启动阶段失败退出，但配置改写已完成），验证 BOM、单个 [models] 段与两端读取。
    """

    @classmethod
    def setUpClass(cls):
        cls.bash = _find_bash()
        if not _bash_has_python3(cls.bash):
            raise unittest.SkipTest("需要 bash 里可用的 python3（start-llama.sh 切角色用）")
        cls.pwsh = _find_powershell()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="launcher-switch-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_text("x", encoding="ascii")
        self.conf = self.tmp / "llama.conf.ini"

    def _write_conf(self, bom=False, crlf=False):
        nl = "\r\n" if crlf else "\n"
        text = nl.join([
            "[models]",
            "active = base",
            "",
            "[model]",
            "model = " + self.model.as_posix(),
            "qwen4 = " + self.model.as_posix(),
            "",
            "[gpu]",
            "ctx_size = 16384",
            "",
            "[qwen4]",
            "ctx_size = 8192",
            "",
            "[llama]",
            "server_exe = /nonexistent/llama-server",
            "",
            "[server]",
            "port = 45999",
            "",
        ])
        data = text.encode("utf-8")
        if bom:
            data = b"\xef\xbb\xbf" + data
        self.conf.write_bytes(data)

    def _run(self, args, timeout=120):
        env = dict(os.environ)
        env["LLAMA_CPP_ROOT"] = str(self.tmp)
        git_usr = str(Path(self.bash).parent) if self.bash.lower().endswith("bash.exe") else ""
        if git_usr:
            env["PATH"] = git_usr + os.pathsep + env.get("PATH", "")
        return subprocess.run([self.bash, "scripts/start-llama.sh"] + args,
                              cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=timeout)

    def test_switch_on_bom_conf_keeps_bom_and_single_models_section(self):
        self._write_conf(bom=True, crlf=True)
        self.assertTrue(self.conf.read_bytes().startswith(b"\xef\xbb\xbf"))
        proc = self._run(["--conf", str(self.conf), "--qwen4"])
        self.assertNotEqual(proc.returncode, 0, "没有 llama-server 时切换应在启动阶段失败")
        data = self.conf.read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"), "切换后必须保留原 BOM")
        self.assertEqual(data.count(b"\xef\xbb\xbf"), 1, "BOM 只能出现在文件开头")
        text = data.decode("utf-8-sig")
        self.assertEqual(len(re.findall(r"(?m)^\s*\[models\]", text)), 1,
                         "BOM conf 切换后不得出现重复 [models] 段")
        self.assertRegex(text, r"(?m)^active\s*=\s*qwen4\s*$")
        self.assertIn("\r\n", text, "原 CRLF 换行应保留")

        # 旧 bug 下 ps1/面板会读回旧 active=base；切换后两端都应读到 qwen4（ctx 8192）
        proc = self._run(["--conf", str(self.conf), "--print-args"])
        self.assertEqual(proc.returncode, 0, proc.stderr[-500:])
        tokens = proc.stdout.split()
        self.assertEqual(tokens[tokens.index("--ctx-size") + 1], "8192")
        if self.pwsh:
            ps = subprocess.run([self.pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass",
                                 "-File", "scripts/start-llama.ps1",
                                 "-PrintArgs", "-ConfOverride", str(self.conf)],
                                cwd=str(ROOT), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(ps.returncode, 0, ps.stderr[-500:])
            ptokens = ps.stdout.split()
            self.assertEqual(ptokens[ptokens.index("--ctx-size") + 1], "8192",
                             "ps1 必须读到切换后的 active=qwen4")

    def test_switch_without_bom_stays_without_bom(self):
        self._write_conf(bom=False, crlf=False)
        proc = self._run(["--conf", str(self.conf), "--qwen4"])
        self.assertNotEqual(proc.returncode, 0)
        data = self.conf.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"), "原本没有 BOM 的 conf 不应被加上 BOM")
        text = data.decode("utf-8")
        self.assertEqual(len(re.findall(r"(?m)^\s*\[models\]", text)), 1)
        self.assertRegex(text, r"(?m)^active\s*=\s*qwen4\s*$")


if __name__ == "__main__":
    unittest.main()
