# -*- coding: utf-8 -*-
"""W2-11：think_max_tok 到 --reasoning-budget 的双端映射（静态守卫，跑不了真启动器）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "scripts" / "start-llama.ps1"
SH = ROOT / "scripts" / "start-llama.sh"
CONF = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8-sig")
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
ACT = (ROOT / "panel" / "assets" / "ui" / "actions.js").read_text(encoding="utf-8")


class LauncherMappingTest(unittest.TestCase):
    def test_both_launchers_read_the_field(self):
        ps1 = PS1.read_text(encoding="utf-8-sig")
        self.assertIn("think_max_tok", ps1)
        self.assertIn("--reasoning-budget", ps1)
        if SH.exists():   # main 分支上没有这个文件
            sh = SH.read_text(encoding="utf-8")
            self.assertIn("think_max_tok", sh)
            self.assertIn("--reasoning-budget", sh)

    def test_unlimited_is_minus_one(self):
        ps1 = PS1.read_text(encoding="utf-8-sig")
        self.assertIn("else { -1 }", ps1)
        if SH.exists():
            self.assertIn("think_max_tok 0", SH.read_text(encoding="utf-8"))

    def test_example_conf_does_not_duplicate_the_flag(self):
        self.assertNotIn("--reasoning-budget", CONF)


class ConsoleInputTest(unittest.TestCase):
    def test_input_exists_and_is_saved(self):
        self.assertIn('id="sThinkMax"', UI)
        self.assertIn("think_max_tok", ACT)


if __name__ == "__main__":
    unittest.main()
