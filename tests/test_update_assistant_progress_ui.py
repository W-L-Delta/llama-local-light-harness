# -*- coding: utf-8 -*-
"""TLH 更新卡片的进度/取消 UI：Node 行为测试 + 词表接线守卫。"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "update_assistant_progress.test.cjs"
MODULE = ROOT / "panel" / "assets" / "ui" / "update-assistant.js"
I18N = ROOT / "panel" / "assets" / "ui" / "i18n-en-update.js"


class UpdateAssistantProgressUiCase(unittest.TestCase):
    def test_node_progress_and_cancel_behavior(self):
        node = shutil.which("node")
        self.assertTrue(node, "找不到 node，无法运行更新卡片前端测试")
        self.assertTrue(SCRIPT.is_file())
        proc = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "更新卡片进度测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)

    def test_stage_progress_wires_background_task_routes_and_i18n(self):
        text = MODULE.read_text(encoding="utf-8")
        for token in ('"/api/components/tasks/start"', '"/api/components/tasks/status"',
                      '"/api/components/tasks/cancel"', "task.stageText", "task.progress",
                      'T(job ? "取消" : LAST.stage)'):
            self.assertIn(token, text)
        table = I18N.read_text(encoding="utf-8")
        for key in ("下载", "解压", "安装"):
            self.assertIn('"%s":' % key, table)


if __name__ == "__main__":
    unittest.main()
