# -*- coding: utf-8 -*-
"""前端 SSE 事件客户端的可测层：把 tests/js/agent_client.test.cjs 接进 unittest。

`web/assets/chat/agent-client.js` 只做"把协议帧解成事件"，不碰 DOM、不联网，
所以可以在 node + vm 里直接跑（和 pure.js 同一套办法）。没装 node 就跳过——
不能因为缺工具让整套测试红掉。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    from _chat_assets import loaded_urls
except ImportError:  # pragma: no cover - 从 repo 根直跑 tests.<module> 时走这里
    from tests._chat_assets import loaded_urls
SCRIPT = ROOT / "tests" / "js" / "agent_client.test.cjs"
MODULE = ROOT / "web" / "assets" / "chat" / "agent-client.js"


class AgentClientJsTest(unittest.TestCase):
    def test_module_exists(self):
        self.assertTrue(MODULE.exists(), "web/assets/chat/agent-client.js 不见了")
        self.assertTrue(SCRIPT.exists(), "tests/js/agent_client.test.cjs 不见了")

    def test_agent_client_parsing(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过前端事件客户端测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        self.assertEqual(
            proc.returncode, 0,
            f"前端事件客户端测试失败：\n{proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("全部通过", proc.stdout)

    def test_module_is_loaded_by_chat_html(self):
        """新模块必须被页面引用，否则永远不会执行（前端没有构建步骤）。"""
        self.assertIn("/assets/chat/agent-client.js", loaded_urls())


if __name__ == "__main__":
    unittest.main()
