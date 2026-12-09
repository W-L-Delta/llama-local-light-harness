# -*- coding: utf-8 -*-
"""同步脚本守卫（用户要求：开发更新必须能同步到本地实机）。

只做静态断言：排除项、默认不写入、不删除、目标校验。真复制由 -Apply 完成，
不适合放进单元测试（会动用户安装目录）。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "scripts" / "sync-install.ps1").read_text(encoding="utf-8-sig")


class SyncScriptTest(unittest.TestCase):
    def test_excludes_runtime_data(self):
        for name in ("bin", "models", "logs", "data", "backups", "__pycache__"):
            self.assertIn("'" + name + "'", SRC, name)

    def test_never_overwrites_config(self):
        self.assertIn("llama.conf.ini", SRC)
        self.assertIn("skipFiles", SRC)
        self.assertIn("'*.log'", SRC, "日志不能同步")

    def test_default_is_dry_run(self):
        self.assertIn("if (-not $Apply)", SRC)
        self.assertIn("-Apply", SRC)

    def test_does_not_delete(self):
        for danger in ("Remove-Item", "/PURGE", "Move-Item"):
            self.assertNotIn(danger, SRC, danger)

    def test_validates_both_sides(self):
        self.assertIn("缺 panel", SRC)
        self.assertIn("chat-app\\tlh.exe", SRC)


if __name__ == "__main__":
    unittest.main()
