# -*- coding: utf-8 -*-
"""卡片 think_max_tok 必须压过 extra args 里的旧 --reasoning-budget。

现实事故：conf 的 [extra] args 里留着 `--reasoning-budget 512`（v0.2.5 写法），
它在命令行末尾，会静默覆盖卡片设置 → 用户改上限完全没反应、思考被卡在 512。
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "scripts" / "start-llama.ps1"
SH = ROOT / "scripts" / "start-llama.sh"
PS = shutil.which("powershell")


class DedupeStaticTest(unittest.TestCase):
    def test_both_launchers_strip_the_duplicate(self):
        ps1 = PS1.read_text(encoding="utf-8-sig")
        self.assertIn("--reasoning-budget(=[0-9]+| [0-9]+)?", ps1)
        if SH.exists():
            sh = SH.read_text(encoding="utf-8")
            self.assertIn("s/--reasoning-budget(=[0-9]+| [0-9]+)?//g", sh)


@unittest.skipUnless(PS and os.name == "nt", "需要 Windows + PowerShell")
class Ps1PrecedenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="budget-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        (self.tmp / "models").mkdir()
        (self.tmp / "models" / "m.gguf").write_bytes(b"GGUF")
        self.conf = self.tmp / "llama.conf.ini"

    def _args(self, think_max):
        self.conf.write_text(
            "[models]\nactive = base\n[model]\nmodel = %s\n[gpu]\nctx_size = 4096\n"
            "think_max_tok = %s\n[extra]\nargs = --reasoning-budget 512 --no-warmup\n"
            % (self.tmp / "models" / "m.gguf", think_max), encoding="utf-8")
        done = subprocess.run(
            [PS, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1),
             "-PrintArgs", "-ConfOverride", str(self.conf)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        return done.stdout.splitlines()

    def _values(self, lines):
        return [lines[i + 1] for i, ln in enumerate(lines) if ln == "--reasoning-budget"]

    def test_card_value_wins(self):
        values = self._values(self._args(4096))
        self.assertEqual(values, ["4096"], "extra 里的 512 必须被剔掉")
        self.assertIn("--no-warmup", self._args(4096))

    def test_extra_is_kept_when_card_says_zero(self):
        values = self._values(self._args(0))
        self.assertEqual(values, ["512"], "0 = 不指定，保留手写的启动参数")


if __name__ == "__main__":
    unittest.main()
