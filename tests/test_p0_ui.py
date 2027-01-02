# -*- coding: utf-8 -*-
"""P0 界面静态守卫：我的工具入口、组件与下载卡片、脚本顺序、词表接线与 JS 语法。"""
import ast
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_HTML = ROOT / "panel" / "ui.html"
CONSOLE_UI = ROOT / "panel" / "assets" / "ui"
CHAT = ROOT / "web" / "assets" / "chat"

CONSOLE_DICTS = [
    CONSOLE_UI / "i18n-en.js",
    CONSOLE_UI / "i18n-en-console.js",
    CONSOLE_UI / "i18n-advice.js",
]
CHAT_DICTS = [
    ROOT / "web" / "assets" / "i18n.js",
    CHAT / "i18n.js",
    CHAT / "i18n-context.js",
]
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')

TOOL_IDS = (
    "myToolsSection", "myToolsSummary", "myToolsToggle", "myToolsPanel",
    "myToolsNew", "myToolsReload", "myToolsHint", "myToolsError", "myToolsList",
    "myToolsEditor", "myToolsEditorTitle", "myToolsName", "myToolsDisplayName",
    "myToolsDescription", "myToolsTimeout", "myToolsEnabled", "myToolsParams",
    "myToolsCode", "myToolsSave", "myToolsCancel", "myToolsEditorHint",
    "myToolsTrialBox", "myToolsTrialTitle", "myToolsTrialArgs",
    "myToolsTrialWorkspace", "myToolsTrialRun", "myToolsTrialClose",
    "myToolsTrialHint", "myToolsTrialResult",
    "myToolsExampleList", "myToolsParamRows", "myToolsParamAdd",
    "myToolsParamAdvanced", "myToolsParamHint", "myToolsAdvancedBox",
    "myToolsPreview", "myToolsRisk",
)
COMPONENT_IDS = (
    "componentsDownload", "componentsHint", "componentsList",
    "componentsReload", "componentsError",
    "componentsMirrorOrder", "componentsMirrorSave",
)


def dict_keys(paths):
    keys = set()
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = KEY_LINE.match(line)
            if match:
                keys.add(match.group(1))
    return keys


class MyToolsConsoleTest(unittest.TestCase):
    def test_scripts_loaded_once_in_order(self):
        html = UI_HTML.read_text(encoding="utf-8")
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+)"', html)
        self.assertEqual(scripts.count("/ui-assets/ui/my-tools.js"), 1)
        for name in ("my-tools-core.js", "my-tools-form.js", "my-tools-actions.js"):
            self.assertEqual(scripts.count("/ui-assets/ui/" + name), 1, name)
        self.assertLess(scripts.index("/ui-assets/ui/tool-surface.js"),
                        scripts.index("/ui-assets/ui/my-tools.js"))
        self.assertLess(scripts.index("/ui-assets/ui/my-tools-core.js"),
                        scripts.index("/ui-assets/ui/my-tools-form.js"))
        self.assertLess(scripts.index("/ui-assets/ui/my-tools-form.js"),
                        scripts.index("/ui-assets/ui/my-tools.js"))
        self.assertLess(scripts.index("/ui-assets/ui/my-tools.js"),
                        scripts.index("/ui-assets/ui/my-tools-actions.js"))
        self.assertLess(scripts.index("/ui-assets/ui/my-tools-actions.js"),
                        scripts.index("/ui-assets/ui/init.js"))
        self.assertLess(scripts.index("/ui-assets/ui/my-tools.js"),
                        scripts.index("/ui-assets/ui/init.js"))
        self.assertTrue((CONSOLE_UI / "my-tools.js").is_file())

    def test_entry_and_editor_live_in_model_harness_group(self):
        html = UI_HTML.read_text(encoding="utf-8")
        start = html.index('id="modelHarnessGroup"')
        group = html[start:html.index('id="harnessGroup"', start)]
        for ident in TOOL_IDS:
            self.assertIn(f'id="{ident}"', group, ident)
        self.assertIn('data-i18n="我的工具"', group)
        self.assertIn('id="myToolsSection"', group[group.index('id="toolSurfaceBox"'):])
        # 原有工具面/权限/预算控件仍在同一分组
        for ident in ("toolSurfaceBox", "permissionSection", "budgetSection"):
            self.assertIn(f'id="{ident}"', group, ident)

    def test_every_new_dom_id_is_referenced_by_script(self):
        html = UI_HTML.read_text(encoding="utf-8")
        js = "\n".join((CONSOLE_UI / name).read_text(encoding="utf-8")
                       for name in ("my-tools.js", "my-tools-form.js",
                                    "my-tools-actions.js", "my-tools-core.js"))
        for ident in TOOL_IDS:
            self.assertIn(f'id="{ident}"', html, ident)
            if ident == "myToolsSection":
                continue
            self.assertIn(f'$("#{ident}")', js, ident)

    def test_console_i18n_covers_my_tools_keys(self):
        keys = dict_keys(CONSOLE_DICTS)
        html = UI_HTML.read_text(encoding="utf-8")
        start = html.index('id="myToolsSection"')
        chunk = html[start:html.index('id="permissionSection"', start)]
        for key in re.findall(r'data-i18n="([^"]+)"', chunk):
            self.assertIn(key, keys, key)
        js = "\n".join((CONSOLE_UI / name).read_text(encoding="utf-8")
                       for name in ("my-tools.js", "my-tools-form.js",
                                    "my-tools-actions.js"))
        for key in re.findall(r'\bT\("((?:[^"\\]|\\.)+)"', js):
            self.assertIn(key, keys, key)
        core = (CONSOLE_UI / "my-tools-core.js").read_text(encoding="utf-8")
        for label in ("title", "summary", "risk"):
            for key in re.findall(r'\b' + label + r':\s*"((?:[^"\\]|\\.)*)"', core):
                self.assertIn(key, keys, key)
        self.assertIn('"我的工具":', (CONSOLE_UI / "i18n-en-console.js").read_text(encoding="utf-8"))
        self.assertIn('"试运行":', (CONSOLE_UI / "i18n-en-console.js").read_text(encoding="utf-8"))

    def test_examples_and_simple_parameter_editor_markup(self):
        html = UI_HTML.read_text(encoding="utf-8")
        start = html.index('id="myToolsSection"')
        chunk = html[start:html.index('id="permissionSection"', start)]
        for needle in ('id="myToolsExampleList"', 'data-i18n="从示例开始"',
                       'data-i18n="参数输入项"', 'data-i18n="添加输入项"',
                       'data-i18n="高级：原始 JSON Schema"',
                       'data-i18n="模型将看到的工具说明/参数预览"',
                       'data-i18n="风险与可见性"', 'id="myToolsPreview"',
                       'id="myToolsRisk"', 'id="myToolsParamRows"'):
            self.assertIn(needle, chunk, needle)
        main = (CONSOLE_UI / "my-tools.js").read_text(encoding="utf-8")
        form = (CONSOLE_UI / "my-tools-form.js").read_text(encoding="utf-8")
        actions = (CONSOLE_UI / "my-tools-actions.js").read_text(encoding="utf-8")
        for needle in ('data-mt="copy"', 'data-mt="folder"', 'data-mt="use"',
                       'data-mt-example', 'openExample', 'MyToolsForm.load'):
            self.assertIn(needle, main, needle)
        for needle in ('formToSchema', 'schemaToForm', 'data-param-name',
                       'data-param-type', 'data-param-required', 'myToolsParamRows'):
            self.assertIn(needle, form, needle)
        for needle in ('/api/custom-tools/open-folder', '/api/trust',
                       'tools_mode: "custom"', 'tools_source: "tlh"',
                       'uniqueName'):
            self.assertIn(needle, actions, needle)

    def test_examples_do_not_auto_enable_and_do_not_fake_read_only(self):
        core = (CONSOLE_UI / "my-tools-core.js").read_text(encoding="utf-8")
        self.assertGreaterEqual(core.count("manifest: {"), 3, "至少 3 个示例卡片")
        for needle in ('permission: "full"', "enabled: false", "writes:",
                       "fromExample", "formToSchema", "schemaToForm"):
            self.assertIn(needle, core, needle)
        self.assertIn("window.MyToolsCore", core)
        self.assertIn("window.MyToolsForm", (CONSOLE_UI / "my-tools-form.js").read_text(
            encoding="utf-8"))
        self.assertIn("window.MyToolsActions", (CONSOLE_UI / "my-tools-actions.js").read_text(
            encoding="utf-8"))

    def test_no_forbidden_identity_wording_or_permission_downgrade_in_new_text(self):
        sources = [(CONSOLE_UI / name).read_text(encoding="utf-8")
                   for name in ("my-tools.js", "my-tools-core.js",
                                "my-tools-form.js", "my-tools-actions.js")]
        html = UI_HTML.read_text(encoding="utf-8")
        start = html.index('id="myToolsSection"')
        sources.append(html[start:html.index('id="permissionSection"', start)])
        css = (ROOT / "panel" / "assets" / "ui-console.css").read_text(encoding="utf-8")
        css_start = css.index("/* ---- 我的工具")
        css_mid = css.index("/* ---- 自定义模式工具选择浮窗", css_start)
        sources.append(css[css_start:css_mid])
        advice = (CONSOLE_UI / "i18n-advice.js").read_text(encoding="utf-8")
        advice_start = advice.index("// ---------------- 我的工具管理页")
        sources.append(advice[advice_start:])
        for text in sources:
            self.assertNotIn("\u7528\u6237", text)
            self.assertNotIn("u" + "ser", text.lower())
            self.assertNotIn("降低权限", text)
            self.assertNotIn("取消审批", text)

    def test_i18n_rerender_hook_calls_my_tools(self):
        text = (CONSOLE_UI / "i18n.js").read_text(encoding="utf-8")
        self.assertIn('typeof window.refreshMyTools === "function"', text)
        self.assertIn("window.refreshMyTools();", text)
        self.assertIn("window.refreshMyTools = function", (CONSOLE_UI / "my-tools.js").read_text(
            encoding="utf-8"))


class ComponentsDownloadChatTest(unittest.TestCase):
    def test_card_is_inside_files_module_and_keeps_existing_fields(self):
        markup = (CHAT / "settings-markup.js").read_text(encoding="utf-8")
        start = markup.index('id="setFiles"')
        chunk = markup[start:markup.index('id="setDisplay"', start)]
        for ident in COMPONENT_IDS:
            self.assertIn(f'id="{ident}"', chunk, ident)
        self.assertIn('data-i18n="组件与下载"', chunk)
        for ident in ("sLlamaExe", "sPickLlama", "sScanLlama", "sRootFolder",
                      "sMigrateLegacy", "sOpenConsole"):
            self.assertIn(f'id="{ident}"', chunk, ident)

    def test_module_is_wrapped_loaded_and_has_explicit_export(self):
        module = (CHAT / "components-download.js").read_text(encoding="utf-8")
        self.assertTrue(module.startswith("(function () {"))
        self.assertTrue(module.rstrip().endswith("})();"))
        self.assertIn("// ---- 显式导出", module)
        self.assertIn("  window.ComponentsDownload = ComponentsDownload;", module)
        main = (CHAT / "main.js").read_text(encoding="utf-8")
        self.assertEqual(main.count('import "./components-download.js";'), 1)
        self.assertLess(main.index('import "./settings-markup.js";'),
                        main.index('import "./components-download.js";'))
        self.assertLess(main.index('import "./components-download.js";'),
                        main.index('import "./events-settings.js";'))

    def test_settings_open_refreshes_components(self):
        events = (CHAT / "events-settings.js").read_text(encoding="utf-8")
        self.assertIn("if (window.ComponentsDownload) window.ComponentsDownload.refresh();", events)
        open_block = events[events.index('bindActivate($("openSettings")'):]
        self.assertIn("window.ComponentsDownload.refresh()", open_block.split("});", 1)[0])

    def test_module_references_new_dom_ids(self):
        module = (CHAT / "components-download.js").read_text(encoding="utf-8")
        for ident in COMPONENT_IDS:
            self.assertIn(f'"{ident}"', module, ident)

    def test_chat_i18n_covers_components_keys(self):
        keys = dict_keys(CHAT_DICTS)
        markup = (CHAT / "settings-markup.js").read_text(encoding="utf-8")
        start = markup.index('id="componentsDownload"')
        chunk = markup[start:markup.index("</section>", start)]
        for key in re.findall(r'data-i18n="([^"]+)"', chunk):
            self.assertIn(key, keys, key)
        module = (CHAT / "components-download.js").read_text(encoding="utf-8")
        for key in re.findall(r'I18N\.t\("((?:[^"\\]|\\.)+)"', module):
            self.assertIn(key, keys, key)
        dictionary = (CHAT / "i18n.js").read_text(encoding="utf-8")
        for key in ("组件与下载", "刷新组件", "当前：{active} · 上一版：{previous}",
                    "安装 / 更新", "回滚", "清理", "卸载", "固定", "取消固定",
                    "绑定本地路径…", "组件操作失败：{msg}"):
            self.assertIn(f'"{key}":', dictionary, key)


class P0JsSyntaxTest(unittest.TestCase):
    def test_new_scripts_pass_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node 不在 PATH，跳过 JS 语法检查")
        for rel in ("panel/assets/ui/my-tools.js",
                    "panel/assets/ui/my-tools-core.js",
                    "panel/assets/ui/my-tools-form.js",
                    "panel/assets/ui/my-tools-actions.js",
                    "web/assets/chat/components-download.js",
                    "panel/assets/ui/i18n-en-console.js",
                    "panel/assets/ui/i18n-advice.js",
                    "web/assets/chat/i18n.js",
                    "web/assets/chat/settings-markup.js"):
            proc = subprocess.run([node, "--check", str(ROOT / rel)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, rel + "\n" + proc.stderr)


class MyToolsCoreJsTest(unittest.TestCase):
    def test_core_helpers(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 运行 tests/js/my_tools_core.test.cjs")
        proc = subprocess.run(
            [node, str(ROOT / "tests" / "js" / "my_tools_core.test.cjs")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0,
                         f"我的工具纯函数测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)

    def test_examples_pass_backend_manifest_and_code_contract(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 读取示例定义")
        script = (
            'const fs=require("fs"),vm=require("vm");globalThis.window={};'
            'vm.runInThisContext(fs.readFileSync("panel/assets/ui/my-tools-core.js","utf8"));'
            'console.log(JSON.stringify(globalThis.window.MyToolsCore.EXAMPLES.map('
            '(e)=>({manifest:e.manifest,code:e.code}))));'
        )
        proc = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = json.loads(proc.stdout)
        self.assertGreaterEqual(len(rows), 3)
        panel_dir = str(ROOT / "panel")
        if panel_dir not in sys.path:
            sys.path.insert(0, panel_dir)
        from core.custom_tools_schema import validate_manifest
        for row in rows:
            manifest = dict(row["manifest"])
            manifest["schema"] = 1
            normalized = validate_manifest(
                manifest, dir_slug=manifest["name"][len("custom_"):],
                reserved=(), known_names=[manifest["name"]])
            self.assertEqual(normalized["name"], manifest["name"])
            self.assertEqual(normalized["permission"], "full")
            self.assertFalse(normalized["enabled"])
            self.assertEqual(normalized["writes"]["params"],
                             manifest["writes"]["params"])
            ast.parse(row["code"])


if __name__ == "__main__":
    unittest.main()
