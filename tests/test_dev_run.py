# -*- coding: utf-8 -*-
"""开发模式启动器守卫：代码来自仓库、配置/数据来自安装目录。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = (ROOT / "scripts" / "dev-run.ps1").read_text(encoding="utf-8-sig")
START = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")


class DevRunTest(unittest.TestCase):
    def test_points_at_install_root(self):
        self.assertIn("LLAMA_CPP_ROOT", DEV)
        self.assertIn("LLAMA_PANEL_DATA", DEV)
        self.assertIn("D:\\llama.cpp", DEV)

    def test_runs_repo_panel(self):
        self.assertIn("panel\\app.py", DEV)

    def test_missing_conf_hint_is_actionable(self):
        # 用户就是被这句「找不到配置文件」卡住的：必须告诉他怎么办
        self.assertIn("dev-run.ps1", START)
        self.assertIn("不要把仓库当日常运行目录", START)


if __name__ == "__main__":
    unittest.main()
