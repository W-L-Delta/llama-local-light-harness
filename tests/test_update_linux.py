# -*- coding: utf-8 -*-
"""Linux 更新脚本守卫：只换代码，保留配置/数据/模型/二进制。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "scripts" / "update-linux.sh").read_text(encoding="utf-8")


class UpdateLinuxTest(unittest.TestCase):
    def test_keeps_runtime_state(self):
        for item in ("panel/data", "panel/backups", "models", "bin", "logs"):
            self.assertIn(item, SRC, item)

    def test_never_overwrites_config(self):
        self.assertIn("llama.conf.ini", SRC)
        self.assertIn("--exclude 'llama.conf.ini'", SRC)

    def test_no_delete(self):
        self.assertNotIn("--delete", SRC)
        self.assertNotIn("rm -rf", SRC)

    def test_defaults_and_modes(self):
        self.assertIn("$HOME/llama-ui", SRC)
        self.assertIn("--dry-run", SRC)
        self.assertIn("--restart", SRC)

    def test_verifies_syntax_after_copy(self):
        self.assertIn("compileall", SRC)
        self.assertIn("缺 panel", SRC)


if __name__ == "__main__":
    unittest.main()
