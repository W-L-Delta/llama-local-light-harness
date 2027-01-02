# -*- coding: utf-8 -*-
"""MCP 编辑表单：已安装组件入口可见/可选择，只读建议不写配置。"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "ui.html"
SERVERS = ROOT / "panel" / "assets" / "ui" / "mcp-servers.js"
ENTRIES = ROOT / "panel" / "assets" / "ui" / "mcp-component-entries.js"
ADVICE = ROOT / "panel" / "assets" / "ui" / "i18n-advice.js"
PACKAGE = ROOT / "panel" / "core" / "component_package.py"
SCRIPT = ROOT / "tests" / "js" / "mcp_component_entries.test.cjs"


class McpComponentEntriesUiCase(unittest.TestCase):
    def test_picker_loaded_before_mcp_servers_and_wired(self):
        html = UI.read_text(encoding="utf-8")
        self.assertEqual(html.count("/ui-assets/ui/mcp-component-entries.js"), 1)
        self.assertLess(html.index("/ui-assets/ui/mcp-component-entries.js"),
                        html.index("/ui-assets/ui/mcp-servers.js"))
        servers = SERVERS.read_text(encoding="utf-8")
        self.assertIn("window.MCPComponentEntries.attach(line, row)", servers)
        self.assertIn('q("mcpComponentSelect")', servers)
        entries = ENTRIES.read_text(encoding="utf-8")
        for token in ("mcpComponentSelect", "mcpComponentEntry", "mcp-suggestion",
                      "activeRows", "entryOf", "readOnly = true"):
            self.assertIn(token, entries, token)
        self.assertIn('"entry": str(entry)', PACKAGE.read_text(encoding="utf-8"))

    def test_picker_copy_has_english_keys(self):
        advice = ADVICE.read_text(encoding="utf-8")
        for key in ("入口文件", "已安装 MCP 组件入口", "正在读取已安装 MCP 入口…"):
            self.assertIn(f'"{key}":', advice)

    def test_node_runtime_selects_installed_entry_without_writes(self):
        node = shutil.which("node")
        self.assertTrue(node, "找不到 node，无法运行 MCP 入口选择前端测试")
        self.assertTrue(SCRIPT.is_file())
        proc = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "MCP 入口选择测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
