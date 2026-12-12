# -*- coding: utf-8 -*-
"""前端事件渲染层的可测层：把 tests/js/agent_render.test.cjs 接进 unittest。

`web/assets/chat/agent-render.js` 里能纯测的是 `planAgentEvent()`（事件 → 渲染动作）；
DOM 应用层 `agentSend()` 靠浏览器冒烟验证，这里只保证模块能加载、导出齐全、
并且 `tools.js` 的 `send()` 确实保留了"让位给服务端控制面"的分支。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "agent_render.test.cjs"
MODULE = ROOT / "web" / "assets" / "chat" / "agent-render.js"


class AgentRenderJsTest(unittest.TestCase):
    def test_module_exists(self):
        self.assertTrue(MODULE.exists(), "web/assets/chat/agent-render.js 不见了")
        self.assertTrue(SCRIPT.exists(), "tests/js/agent_render.test.cjs 不见了")

    def test_event_planning(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过前端事件渲染测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        self.assertEqual(
            proc.returncode, 0,
            f"前端事件渲染测试失败：\n{proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("全部通过", proc.stdout)

    def test_delegation_branch_in_send(self):
        """默认关闭时不能改变行为：分支必须是「拿不到 agentSend 就走老路径」。"""
        tools = (ROOT / "web" / "assets" / "chat" / "tools.js").read_text(encoding="utf-8")
        self.assertIn('typeof window.agentSend === "function"', tools)
        self.assertIn("if (handled !== null) return handled;", tools)


if __name__ == "__main__":
    unittest.main()
