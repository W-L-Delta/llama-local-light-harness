# -*- coding: utf-8 -*-
"""聊天设置「组件与下载」：列表必须 POST，并渲染组件分类与 MCP 安装入口。"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "web" / "assets" / "chat" / "components-download.js"
SCRIPT = ROOT / "tests" / "js" / "components_download.test.cjs"
I18N = ROOT / "web" / "assets" / "chat" / "i18n.js"


class ComponentsDownloadUiCase(unittest.TestCase):
    def test_list_uses_post_and_keeps_error_handling(self):
        text = MODULE.read_text(encoding="utf-8")
        self.assertIn('const data = await call("/api/components/list", {});', text)
        self.assertNotIn('apiGet("/api/components/list")', text)
        self.assertIn('setError(I18N.t("组件操作失败：{msg}"', text)

    def test_category_badges_cover_three_default_components(self):
        text = MODULE.read_text(encoding="utf-8")
        for key, label in (("runtime", "推理运行时"), ("mcp", "MCP 服务器"),
                           ("app-update", "TLH 更新")):
            key_text = f'"{key}"' if "-" in key else key
            self.assertIn(f'{key_text}: "{label}"', text)
        dictionary = I18N.read_text(encoding="utf-8")
        for key in ("推理运行时", "MCP 服务器", "TLH 更新", "扩展"):
            self.assertIn(f'"{key}":', dictionary)

    def test_node_runtime_renders_mcp_component_after_post(self):
        node = shutil.which("node")
        self.assertTrue(node, "找不到 node，无法运行组件下载前端运行时测试")
        self.assertTrue(SCRIPT.is_file())
        proc = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "组件下载运行时测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
