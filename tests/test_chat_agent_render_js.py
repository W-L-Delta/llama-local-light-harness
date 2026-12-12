# -*- coding: utf-8 -*-
"""前端事件渲染层的可测层：把 tests/js/agent_render.test.cjs 接进 unittest。

`web/assets/chat/agent-render.js` 里能纯测的是 `planAgentEvent()`（事件 → 渲染动作）；
DOM 应用层 `agentSend()` 靠无头浏览器冒烟验证（`tests/test_browser_sse_smoke.py`）。
这里额外做一组静态守卫：阶段 4 之后浏览器只剩一条控制面，别让它悄悄长回来。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "agent_render.test.cjs"
MODULE = ROOT / "web" / "assets" / "chat" / "agent-render.js"
CHAT = ROOT / "web" / "assets" / "chat"


def read(name: str) -> str:
    return (CHAT / name).read_text(encoding="utf-8")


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

    def test_delegation_only(self):
        """阶段 4：send() 只是一层委托，浏览器没有第二条控制面。"""
        tools = read("tools.js")
        self.assertIn("return window.agentSend(opts);", tools)
        self.assertNotIn("/v1/chat/completions", tools, "浏览器不该再直连推理服务")
        for gone in ("streamRound", "permissionSignature", "finalizeInterrupted", "clipToolOutput("):
            self.assertNotIn(gone, tools, f"{gone} 还在 tools.js 里")

    def test_switch_is_retired(self):
        """阶段 4：开关已退役，设置面板与客户端都不该再出现它。"""
        for name in ("events-settings.js", "settings.js", "core.js", "agent-client.js"):
            self.assertNotIn("serverAgent", read(name), name)

    def test_renderer_does_not_write_sessions(self):
        """会话所有权在服务端：浏览器这边不能再往 conv.messages 里塞消息、也不能 save()。"""
        render = read("agent-render.js")
        self.assertNotIn("convRef.messages.push", render)
        self.assertNotIn("window.save()", render)
        self.assertIn("window.loadState", render, "写完之后要从服务端重新加载")

    def test_tool_descriptions_follow_the_language(self):
        """工具目录只有服务端一份；前端按界面语言在 desc / desc_en 里挑。"""
        policy = read("tools-policy.js")
        tools = (ROOT / "panel" / "tools.py").read_text(encoding="utf-8")
        self.assertIn("t.desc_en", policy)
        self.assertIn("function toolDesc(t)", policy)
        self.assertIn('def tools_for(level: str, lang: str = "zh")', tools)

    def test_agent_send_has_one_abstention_point(self):
        """弃权点只剩"连模型失败"：模块缺失/开关关闭都不再是理由。"""
        render = read("agent-render.js")
        nulls = [line.strip() for line in render.splitlines() if "return null" in line]
        self.assertEqual(len(nulls), 1, nulls)
        self.assertIn("if (!window.modelId) return null;", render)
        self.assertIn("window.connect", render)

    def test_regenerate_does_not_splice_locally(self):
        """重新生成交给服务端：浏览器本地 splice + save() 会和服务端打架。"""
        render = read("render-msg.js")
        block = render.split("async function regenerateAnswer")[-1].split("async function deleteRound")[0]
        self.assertIn("await send({ regen: true });", block)
        self.assertNotIn("c.messages.splice(", block, "本地不该再删消息")
        self.assertNotIn("\n    save();", block, "本地不该再写会话")

    def test_attachments_go_through_upload(self):
        """图片附件必须先上传拿 id，再把 id 发给事件流端点。"""
        render = read("agent-render.js")
        client = read("agent-client.js")
        self.assertIn("/api/agent/upload", render)
        self.assertIn("attachments: attachmentIds", render)
        self.assertIn("body.attachments", client)

    def test_text_attachments_are_sent_inline(self):
        """文本附件正文随请求发走，由服务端拼围栏。"""
        render = read("agent-render.js")
        client = read("agent-client.js")
        self.assertIn('kind === "text"', render)
        self.assertIn("files: textFiles", render)
        self.assertIn("body.files", client)

    def test_final_render_matches_the_old_path(self):
        """流式期间用 noMath 省性能，结束后必须整段重绘（公式/代码增强才生效）。

        旧 `streamRound` 收尾就是 `bub.innerHTML = buildThink(reasoning) + md(answer)`
        + `enhanceCode(bub)`；少了这一段，含公式的回答会显示成原始 `$...$`。
        """
        render = read("agent-render.js")
        self.assertIn("window.md(st.answer)", render, "收尾必须用 md 重排（公式）")
        self.assertIn("window.enhanceCode(bub)", render, "收尾要跑代码块增强")
        self.assertIn("window.buildThink(st.reasoning)", render, "思考块要整段重建")
        self.assertIn("window.sanitizeAnswer(st.answer)", render, "收尾要清 think 残片")
        # 流式期间那一次必须仍然是 noMath（否则每个 token 都跑 KaTeX）
        self.assertIn("noMath: true", render)
        # 服务端 meta（含 tok/s）要直接用在流式结束那一帧，别等重绘
        self.assertIn("serverMeta = action.message.meta", render)
        # 截断提示与空回复兜底也别丢
        self.assertIn('finishReason === "length"', render)
        self.assertIn("（空回复，可能是 max_tokens 太小被思考吃光）", render)

    def test_approval_decision_is_sent_back(self):
        """审批弹窗的决定必须回传给服务端，否则请求会一直等到超时。"""
        render = read("agent-render.js")
        self.assertIn("/api/tools/confirm/decide", render)
        self.assertIn("window.approveTool", render)
        self.assertIn("void handleAgentApproval(action);", render)


if __name__ == "__main__":
    unittest.main()
