# -*- coding: utf-8 -*-
"""控制台 P0-8 Agent 编排入口/状态区守卫（纯前端）。"""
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
ORCH_JS = CONSOLE_UI / "orchestration.js"
TRUST_JS = CONSOLE_UI / "trust.js"
I18N_EN = console_en()
HTML = UI_HTML.read_text(encoding="utf-8")
JS = ORCH_JS.read_text(encoding="utf-8")
TRUST = TRUST_JS.read_text(encoding="utf-8")


def between(text, start, end):
    return text[text.index(start):text.index(end, text.index(start))]


def js_unescape(text):
    return (text.replace("\\\\", "\x00")
                .replace('\\"', '"')
                .replace("\\n", "\n")
                .replace("\x00", "\\"))


class OrchestrationEntryTest(unittest.TestCase):
    def test_entry_lives_in_model_harness_group_and_outside_tool_surface(self):
        group = between(HTML, 'id="modelHarnessGroup"', 'id="harnessGroup"')
        for ident in ("orchestrationSection", "orchestrationStrategy",
                      "orchestrationDesc", "orchestrationHint", "mhOrch"):
            self.assertIn('id="%s"' % ident, group, ident)
        for value, label in (("linear", "线性执行"), ("plan_execute", "计划-执行"),
                             ("manager_worker", "多代理协作（实验）")):
            self.assertIn('<option value="%s"' % value, group)
            self.assertIn('data-i18n="%s"' % label, group)
        # 编排是模型卡策略，不能塞进工具用途包/工具面编辑区。
        self.assertLess(HTML.index('id="toolSurfaceBox"'),
                        HTML.index('id="orchestrationSection"'))
        surface = between(HTML, 'id="toolSurfaceBox"', 'id="permissionSection"')
        self.assertNotIn('id="orchestrationSection"', surface)
        self.assertIn('data-i18n="Agent 编排"', group)

    def test_status_group_is_readonly_collapsed_in_left_column(self):
        left = between(HTML, 'class="leftcol"', 'class="rightcol"')
        self.assertIn('id="orchestrationStatusGroup"', left)
        self.assertLess(left.index('id="orchestrationOpsGroup"'),
                        left.index('id="orchestrationStatusGroup"'))
        self.assertLess(left.index('id="orchestrationStatusGroup"'), left.index('id="modelHarnessGroup"'))
        right = between(HTML, 'class="rightcol"', 'id="diagGroup"')
        self.assertNotIn('id="orchestrationStatusGroup"', right)
        self.assertNotIn('id="orchestrationOpsGroup"', right)
        tag = HTML[HTML.rindex("<", 0, HTML.index('id="orchestrationStatusGroup"')):
                   HTML.index(">", HTML.index('id="orchestrationStatusGroup"')) + 1]
        self.assertIn("<details", tag)
        self.assertNotIn(" open", tag)
        for ident in ("orchestrationStatusCard", "orchCur", "orchPlan", "orchWorkers",
                      "orchUpdated", "orchError", "orchRuns"):
            self.assertIn('id="%s"' % ident, left, ident)
        status = between(HTML, 'id="orchestrationStatusGroup"', 'id="modelHarnessGroup"')
        for control in ("<input", "<select", "<button", "<textarea"):
            self.assertNotIn(control, status, "状态区应为只读，不应出现 " + control)
        self.assertIn('data-i18n="Agent 编排状态"', status)
        self.assertIn('data-i18n="运行与计划"', status)

    def test_script_loaded_once_in_order(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+)"', HTML)
        self.assertEqual(scripts.count("/ui-assets/ui/orchestration.js"), 1)
        self.assertGreater(scripts.index("/ui-assets/ui/orchestration.js"),
                           scripts.index("/ui-assets/ui/trust.js"))
        self.assertLess(scripts.index("/ui-assets/ui/orchestration.js"),
                        scripts.index("/ui-assets/ui/init.js"))
        self.assertTrue(ORCH_JS.is_file())
        self.assertLessEqual(len(JS.splitlines()), 600)

    def test_polling_and_card_switch_hooks(self):
        self.assertIn("renderOrchestration(m)", TRUST)
        self.assertIn("renderOrchestrationStatus(state.data && state.data.orchestration)", TRUST)
        self.assertIn("renderTrust();", (CONSOLE_UI / "render.js").read_text(encoding="utf-8"))

    def test_all_referenced_ids_exist(self):
        known = set(re.findall(r'id="([^"]+)"', HTML))
        refs = set(re.findall(r'\$\("#([A-Za-z0-9_\-]+)"\)', JS))
        self.assertTrue(refs)
        self.assertEqual(sorted(refs - known), [],
                         "orchestration.js 引用了 HTML 里不存在的 id")


class OrchestrationCopyTest(unittest.TestCase):
    def test_html_and_js_i18n_keys_exist(self):
        # 只需检查新增区块：从设置区到该卡结束、状态组到下一个左栏分组。
        entry = between(HTML, 'id="orchestrationSection"', 'id="harnessGroup"')
        status = between(HTML, 'id="orchestrationStatusGroup"', 'id="modelHarnessGroup"')
        for key in re.findall(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"',
                              entry + status):
            self.assertIn('"%s":' % key, I18N_EN, key)
        for key in re.findall(r'\bT\("((?:[^"\\]|\\.)+)"', JS):
            self.assertIn('"%s":' % key.replace("\n", "\\n"), I18N_EN, key)
        for key in ("线性执行", "计划-执行", "多代理协作（实验）", "规划中", "计划就绪",
                    "执行中", "完成", "失败", "已取消", "已中断", "待执行", "已跳过"):
            self.assertIn('"%s":' % key, I18N_EN, key)

    def test_new_copy_avoids_user_identity_wording(self):
        self.assertNotIn("\u7528\u6237", JS)
        self.assertNotIn("user", JS.lower())
        entry = between(HTML, 'id="orchestrationSection"', 'id="harnessGroup"')
        status = between(HTML, 'id="orchestrationStatusGroup"', 'id="modelHarnessGroup"')
        for chunk in (entry, status):
            self.assertNotIn("\u7528\u6237", chunk)
            self.assertNotIn("user", chunk.lower())
        i18n = (CONSOLE_UI / "i18n-en-console.js").read_text(encoding="utf-8")
        marker = "// ---------------- Agent 编排 ----------------"
        new_entries = i18n[i18n.index(marker):]
        self.assertNotIn("\u7528\u6237", new_entries)
        self.assertNotIn("user", new_entries.lower())

    def test_save_payload_uses_existing_trust_api(self):
        self.assertIn('api("/api/trust"', JS)
        self.assertIn("orchestration: value", JS)
        self.assertNotIn("/api/orchestration", JS)


class OrchestrationRuntimeTest(unittest.TestCase):
    def test_node_runtime(self):
        node = shutil.which("node")
        self.assertTrue(node, "找不到 node，无法运行控制台编排前端运行时测试")
        test = ROOT / "tests" / "js" / "console_orchestration.test.cjs"
        self.assertTrue(test.is_file())
        proc = subprocess.run([node, str(test)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "控制台编排运行时测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
