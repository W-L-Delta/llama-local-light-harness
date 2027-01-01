# -*- coding: utf-8 -*-
"""模型提示移除 + 中间思考消息模型归属的守卫（2027-01-01）。"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
NODE_TEST = ROOT / "tests" / "js" / "chat_model_attribution.test.cjs"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class ModelAttributionTest(unittest.TestCase):
    def test_obsolete_original_model_warning_is_gone(self):
        html = read(ROOT / "web" / "chat.html")
        self.assertNotIn("modelWarn", html)
        self.assertNotIn("原用", html)
        sidebar = read(CHAT / "render-sidebar.js")
        self.assertNotIn("modelWarn", sidebar)
        self.assertNotIn("≠ 原用", sidebar)
        self.assertNotIn("≠ 本会话原模型", sidebar)
        self.assertNotIn(".model-warn", read(ROOT / "web" / "assets" / "chat.css"))
        i18n = read(CHAT / "i18n.js")
        for key in ("≠ 本会话原模型", "≠ 原用 {name}", "本会话之前用的是「{prev}」，当前服务端加载的是「{cur}」"):
            self.assertNotIn('"' + key + '"', i18n)
        self.assertNotIn("服务端被动换模型时标题会提示", read(ROOT / "docs" / "USAGE.md"))

    def test_tool_round_assistant_messages_carry_model_on_server(self):
        loop = read(ROOT / "panel" / "agent" / "loop.py")
        block = loop.split("def _run_tool_round(", 1)[1].split("def _finish_answer(", 1)[0]
        self.assertIn('"role": "assistant",', block)
        self.assertIn('"model": t.view.alias,', block)
        self.assertIn('"tool_calls": [_normalize_call(c, i)', block)

    def test_history_renderer_infers_middle_assistant_model(self):
        main = read(CHAT / "main.js")
        self.assertIn('import "./model-attribution.js";', main)
        self.assertLess(main.index("./model-attribution.js"), main.index("./render-msg.js"))
        attr = read(CHAT / "model-attribution.js")
        self.assertIn("function assistantModelFor(convData, index)", attr)
        self.assertIn("window.assistantModelFor = assistantModelFor;", attr)
        msg = read(CHAT / "render-msg.js")
        self.assertIn('typeof window.assistantModelFor === "function" ? window.assistantModelFor(c, i) : ""', msg)
        self.assertIn("addRow(m.role, m.content, m.images, m.files, m.reasoning, rowModel,", msg)
        # 旧 fallback 是 m.model || c.model（中间消息没有 model 时被当前会话模型冒名）
        self.assertNotIn("m.reasoning, m.model || c.model || \"\",", msg)

    def test_model_attribution_node_test(self):
        self.assertTrue(NODE_TEST.exists(), "tests/js/chat_model_attribution.test.cjs 不见了")
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过模型归属 JS 测试")
        proc = subprocess.run(
            [node, str(NODE_TEST)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0, f"模型归属 JS 测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
