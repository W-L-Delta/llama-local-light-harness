# -*- coding: utf-8 -*-
"""会话级流表 / 并发准入规则的 node 行为测试。"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "stream_concurrency.test.cjs"


class StreamConcurrencyJsTest(unittest.TestCase):
    def test_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过流并发规则测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(proc.returncode, 0,
                         f"流并发规则测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("stream_concurrency", proc.stdout)


if __name__ == "__main__":
    unittest.main()
