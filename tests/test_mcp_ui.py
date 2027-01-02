# -*- coding: utf-8 -*-
"""MCP 控制台静态守卫：入口位置、脚本顺序、DOM id、词表与 JS 语法。"""
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_HTML = ROOT / "panel" / "ui.html"
CONSOLE_UI = ROOT / "panel" / "assets" / "ui"
CONSOLE_DICTS = [
    CONSOLE_UI / "i18n-en.js",
    CONSOLE_UI / "i18n-en-console.js",
    CONSOLE_UI / "i18n-advice.js",
]
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')
T_CALL = re.compile(r'\b(?:I18N\.t|T)\("((?:[^"\\]|\\.)+)"')
DATA_I18N = re.compile(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"')

MCP_IDS = (
    "tsMcpBox", "tsMcpHint", "mcpSummary", "mcpToggle", "mcpEmpty", "mcpEmptyAdd",
    "mcpPanel", "mcpNew", "mcpReload", "mcpHint", "mcpError", "mcpList", "mcpEditor",
    "mcpEditorTitle", "mcpId", "mcpName", "mcpTransport", "mcpStdioFields",
    "mcpCommand", "mcpArgs", "mcpRemoteFields", "mcpUrl", "mcpProfile",
    "mcpProfileHint", "mcpEnabled", "mcpRoots", "mcpTimeout", "mcpPinned", "mcpEnv",
    "mcpHeaders", "mcpSave", "mcpCancel", "mcpSupport", "mcpSecretsSummary",
    "mcpSecretName", "mcpSecretValue", "mcpSecretSave", "tsMcpTools", "mcpToolsBox",
    "mcpSaveSelection",
)
# 只在 HTML 里保留、由静态文案或现有工具面脚本使用的 id（不需要新模块再取一次）。
STATIC_ONLY_IDS = {"tsMcpBox", "tsMcpHint"}
# 新模块调用的接口；全部应能在 post_routes 找到。
CALLED_ROUTES = (
    "/api/mcp/list", "/api/mcp/add", "/api/mcp/update", "/api/mcp/set-enabled",
    "/api/mcp/remove", "/api/mcp/rediscover", "/api/mcp/profile-status",
    "/api/mcp/profile-support", "/api/secrets/list", "/api/secrets/set",
    "/api/components/list", "/api/components/mcp-suggestion",
)
NODE_TEST = ROOT / "tests" / "js" / "mcp_servers_ui.test.cjs"


def dict_keys():
    keys = set()
    for path in CONSOLE_DICTS:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = KEY_LINE.match(line)
            if match:
                keys.add(match.group(1))
    return keys


def mcp_chunk(html):
    start = html.index('id="tsMcpBox"')
    end = html.index('id="tsPreview"', start)
    return html[start:end]


class McpConsoleTest(unittest.TestCase):
    def setUp(self):
        self.html = UI_HTML.read_text(encoding="utf-8")
        self.js = (CONSOLE_UI / "mcp-servers.js").read_text(encoding="utf-8")
        self.surface = (CONSOLE_UI / "tool-surface.js").read_text(encoding="utf-8")

    def test_script_loaded_once_in_order(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+)"', self.html)
        url = "/ui-assets/ui/mcp-servers.js"
        self.assertEqual(scripts.count(url), 1)
        self.assertLess(scripts.index("/ui-assets/ui/tool-surface.js"), scripts.index(url))
        self.assertLess(scripts.index("/ui-assets/ui/my-tools.js"), scripts.index(url))
        self.assertLess(scripts.index(url), scripts.index("/ui-assets/ui/init.js"))

    def test_entry_lives_in_mcp_source_area(self):
        start = self.html.index('id="modelHarnessGroup"')
        group = self.html[start:self.html.index('id="harnessGroup"', start)]
        for ident in MCP_IDS:
            self.assertIn(f'id="{ident}"', group, ident)
        chunk = mcp_chunk(self.html)
        for ident in MCP_IDS:
            self.assertIn(f'id="{ident}"', chunk, ident)
        # 仍由工具面脚本按来源=MCP 显隐，不破坏 tlh/mcp 切换。
        self.assertIn('const mcpBox = $("#tsMcpBox");', self.surface)
        self.assertIn('mcpBox.style.display = isMcp ? "block" : "none";', self.surface)
        self.assertIn("const isMcp = cur.source === \"mcp\";", self.surface)

    def test_every_new_dom_id_is_referenced_by_script(self):
        for ident in MCP_IDS:
            if ident in STATIC_ONLY_IDS:
                continue
            self.assertIn(f'"{ident}"', self.js, ident)

    def test_i18n_covers_new_keys(self):
        keys = dict_keys()
        for key in DATA_I18N.findall(mcp_chunk(self.html)):
            self.assertIn(key, keys, key)
        for key in T_CALL.findall(self.js):
            self.assertIn(key, keys, key)
        # 新卡弹窗里的旧占位文案已替换为真实说明，英文词条也要同步。
        for key in (
            "MCP 来源只使用已配置 server 的工具缓存；请先在下方管理 server 并勾选工具，再点「保存工具设置」。",
            "MCP 工具名（逗号分隔）",
            "工具名由 MCP server 发现后缓存；建卡后可在左栏「harness 功能（模型卡）」里管理 server 与勾选。",
        ):
            self.assertIn(key, keys, key)
        dictionary = (CONSOLE_UI / "i18n-en-console.js").read_text(encoding="utf-8")
        self.assertIn('"数据会离开本机":', dictionary)
        self.assertIn('"MCP：已配置 {c} · 已启用 {e} · 已选 {s}":', dictionary)

    def test_routes_called_by_module_exist(self):
        sys.path.insert(0, str(ROOT / "panel"))
        import api  # noqa: E402
        for route in CALLED_ROUTES:
            self.assertIn(f'"{route}"', self.js, route)
            self.assertIn(route, api.POST_ROUTES, route)
        # 工具勾选最终走现有 /api/trust 保存链路（点击 tsSave）。
        self.assertIn('q("tsSave")', self.js)
        self.assertIn("window.refreshMcpServers = refreshMcp;", self.js)

    def test_safety_and_clarity_markers(self):
        chunk = mcp_chunk(self.html)
        self.assertIn("MCP 工具不会自动加入卡片", chunk)
        self.assertIn("工具清单变化后需重新确认", chunk)
        self.assertIn("保存工具设置", chunk)
        self.assertIn("数据会离开本机", self.js)
        self.assertIn("profile_status", self.js)
        self.assertIn("data_leaves_host", self.js)
        self.assertIn("idle_timeout_s", self.js)
        self.assertIn("mcpIdleTimeout", self.js)
        self.assertNotIn("SSE 传输尚未启用", self.js)
        self.assertIn("从组件填充", self.js)
        self.assertIn("mcpComponentFill", self.js)
        self.assertIn("mcpComponentHint", self.js)
        self.assertIn("server.command", self.js)
        self.assertIn("needsAllowedRoots", self.js)
        self.assertIn("不会自动保存", self.js)
        # 远端固定 full，read/write 的实际可用性由后端 profile-support 返回，不在前端假装。
        self.assertIn('profileEl.value = "full";', self.js)
        self.assertIn("/api/mcp/profile-support", self.js)
        self.assertIn("status.allowed", self.js)

    def test_new_scripts_pass_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node 不在 PATH，跳过 JS 语法检查")
        for path in (CONSOLE_UI / "mcp-servers.js",
                     CONSOLE_UI / "tool-surface.js",
                     CONSOLE_UI / "i18n-en-console.js"):
            proc = subprocess.run([node, "--check", str(path)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, path.name + "\n" + proc.stderr)

    def test_new_files_stay_within_line_limit(self):
        for path in (ROOT / "panel" / "api" / "post_mcp.py",
                     CONSOLE_UI / "mcp-servers.js",
                     ROOT / "tests" / "test_mcp_api.py",
                     ROOT / "tests" / "test_mcp_ui.py"):
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(lines), 600, f"{path.name} 超过 600 行")

    def test_component_fill_js_runtime(self):
        self.assertTrue(NODE_TEST.exists(), "组件填充 Node 测试脚本缺失")
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 运行组件填充 UI 测试")
        proc = subprocess.run(
            [node, str(NODE_TEST)], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "组件填充 UI 测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
