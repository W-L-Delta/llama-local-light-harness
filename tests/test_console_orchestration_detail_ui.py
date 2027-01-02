# -*- coding: utf-8 -*-
"""控制台编排详情/审批归属/显式续跑面板守卫（纯前端 + Node 运行时）。"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

try:
    from tests._console import console_en
except ImportError:
    from _console import console_en

ROOT = Path(__file__).resolve().parents[1]
UI_HTML = ROOT / "panel" / "ui.html"
CONSOLE_UI = ROOT / "panel" / "assets" / "ui"
DETAIL_JS = CONSOLE_UI / "orchestration-detail.js"
ORCH_JS = CONSOLE_UI / "orchestration.js"
ADVICE = CONSOLE_UI / "i18n-advice.js"
HTML = UI_HTML.read_text(encoding="utf-8")
JS = DETAIL_JS.read_text(encoding="utf-8")
EN = console_en()


def between(text, start, end):
    return text[text.index(start):text.index(end, text.index(start))]


class DetailPanelMarkupTest(unittest.TestCase):
    def test_ops_group_has_detail_containers_and_is_separate_from_readonly_status(self):
        self.assertIn('id="orchestrationOpsGroup"', HTML)
        self.assertIn('id="orchestrationOpsCard"', HTML)
        self.assertIn('id="orchDetail"', HTML)
        self.assertIn('id="orchDetailError"', HTML)
        # 两栏放到左栏两个 harness 功能上方；且不把按钮塞回只读状态区
        left = between(HTML, 'class="leftcol"', 'class="rightcol"')
        self.assertIn('id="orchestrationOpsGroup"', left)
        self.assertIn('id="orchestrationStatusGroup"', left)
        self.assertLess(left.index('id="orchestrationOpsGroup"'),
                        left.index('id="orchestrationStatusGroup"'))
        self.assertLess(left.index('id="orchestrationStatusGroup"'),
                        left.index('id="modelHarnessGroup"'))
        self.assertLess(left.index('id="modelHarnessGroup"'), left.index('id="harnessGroup"'))
        right = between(HTML, 'class="rightcol"', 'id="diagGroup"')
        self.assertNotIn('id="orchestrationOpsGroup"', right)
        self.assertNotIn('id="orchestrationStatusGroup"', right)
        status_start = HTML.index('id="orchestrationStatusGroup"')
        status_end = HTML.index("</details>", status_start)
        status = HTML[status_start:status_end]
        for control in ("<input", "<select", "<button", "<textarea"):
            self.assertNotIn(control, status, "只读状态区不应出现 " + control)
        ops_start = HTML.index('id="orchestrationOpsGroup"')
        ops = HTML[ops_start:HTML.index("</details>", ops_start)]
        for control in ("<input", "<select", "<textarea"):
            self.assertNotIn(control, ops, "详情区静态标记不应自带 " + control)
        for key in ("编排详情与续跑",
                    "查看计划步骤、worker、预算与审批归属；中断或取消的运行可显式续跑/放弃，不会自动执行任何工具。"):
            self.assertTrue('data-i18n="%s"' % key in ops or 'data-i18n-title="%s"' % key in ops, key)
            self.assertIn('"%s":' % key, EN)

    def test_script_loaded_once_after_orchestration_and_before_init(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+)"', HTML)
        self.assertEqual(scripts.count("/ui-assets/ui/orchestration-detail.js"), 1)
        self.assertGreater(scripts.index("/ui-assets/ui/orchestration-detail.js"),
                           scripts.index("/ui-assets/ui/orchestration.js"))
        self.assertLess(scripts.index("/ui-assets/ui/orchestration-detail.js"),
                        scripts.index("/ui-assets/ui/init.js"))
        self.assertTrue(DETAIL_JS.is_file())
        self.assertIn("window.renderOrchestrationDetail(orch)", ORCH_JS.read_text(encoding="utf-8"))

    def test_detail_js_i18n_keys_exist_and_no_identity_wording(self):
        keys = set(re.findall(r'\bt\("((?:[^"\\]|\\.)+)"', JS))
        self.assertTrue(keys)
        for key in keys:
            self.assertIn('"%s":' % key.replace("\n", "\\n"), EN, key)
        self.assertNotIn("\u7528\u6237", JS)
        self.assertNotIn("user", JS.lower())
        ops_start = HTML.index('id="orchestrationOpsGroup"')
        ops = HTML[ops_start:HTML.index("</details>", ops_start)]
        self.assertNotIn("\u7528\u6237", ops)
        self.assertNotIn("user", ops.lower())
        marker = "// ---------------- Agent 编排详情与显式续跑 ----------------"
        advice = ADVICE.read_text(encoding="utf-8")
        new_entries = advice[advice.index(marker):]
        self.assertNotIn("\u7528\u6237", new_entries)
        self.assertNotIn("user", new_entries.lower())

    def test_detail_actions_only_call_orchestration_routes_with_confirm(self):
        self.assertIn("/api/orchestration/resume", JS)
        self.assertIn("/api/orchestration/abandon", JS)
        self.assertIn("confirm(runPrompt(run, action))", JS)
        self.assertIn('method: "POST"', JS)
        # 渲染函数本身不得直接发请求/调用模型
        render = JS[JS.index("function renderOrchestrationDetail"):JS.index("function onClick")]
        self.assertNotIn("api(", render)
        self.assertNotIn("fetch(", render)
        self.assertIn("box.addEventListener(\"click\", onClick)", JS)

    def test_node_runtime(self):
        node = shutil.which("node")
        self.assertTrue(node, "找不到 node，无法运行控制台编排详情前端运行时测试")
        test = ROOT / "tests" / "js" / "orchestration_detail.test.cjs"
        self.assertTrue(test.is_file())
        proc = subprocess.run([node, str(test)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "控制台编排详情运行时测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
