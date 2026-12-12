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

    def test_settings_toggle_round_trip(self):
        """开关必须能读出来、存回去，并且真有那个 checkbox（否则永远点不到）。"""
        markup = (ROOT / "web" / "assets" / "chat" / "events-settings.js").read_text(encoding="utf-8")
        loader = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
        self.assertIn('id="sServerAgent"', markup)
        self.assertIn('serverAgent: $("sServerAgent").checked', markup)
        self.assertIn("s.serverAgent = draft.serverAgent;", markup)
        self.assertIn('$("sServerAgent").checked = s.serverAgent === true;', loader)

    def test_renderer_does_not_write_sessions(self):
        """会话所有权在服务端：浏览器这边不能再往 conv.messages 里塞消息、也不能 save()。

        两边同时写就是重复落库（一条消息两条记录），这是整个迁移里最容易出事的地方。
        """
        render = (ROOT / "web" / "assets" / "chat" / "agent-render.js").read_text(encoding="utf-8")
        self.assertNotIn("convRef.messages.push", render)
        self.assertNotIn("window.save()", render)
        self.assertIn("window.loadState", render, "写完之后要从服务端重新加载")

    def test_tool_descriptions_follow_the_language(self):
        """工具目录只有服务端一份；前端按界面语言在 desc / desc_en 里挑，
        两条路径（旧 JS 循环与新服务端循环）必须一致，否则同一个界面语言会看到两种描述。"""
        policy = (ROOT / "web" / "assets" / "chat" / "tools-policy.js").read_text(encoding="utf-8")
        tools = (ROOT / "panel" / "tools.py").read_text(encoding="utf-8")
        self.assertIn("t.desc_en", policy)
        self.assertIn("function toolDesc(t)", policy)
        self.assertIn('def tools_for(level: str, lang: str = "zh")', tools)
        self.assertIn("DESC_EN.get(t[\"name\"])", tools)

    def test_old_loop_is_frozen_and_reachable_only_by_choice(self):
        """旧控制面只剩"用户显式关掉开关"这一条路：加标注、并锁住弃权条件。"""
        tools = (ROOT / "web" / "assets" / "chat" / "tools.js").read_text(encoding="utf-8")
        render = (ROOT / "web" / "assets" / "chat" / "agent-render.js").read_text(encoding="utf-8")
        self.assertIn("旧控制面", tools)
        self.assertIn("自阶段 4 起冻结", tools)
        # agentSend 的弃权点只允许这三处：模块缺失、开关关掉、连模型失败
        nulls = [line.strip() for line in render.splitlines() if "return null" in line]
        self.assertEqual(len(nulls), 3, nulls)
        self.assertTrue(any("serverAgentEnabled !== " in n or "serverAgentEnabled !==" in n
                            or "serverAgentEnabled" in n for n in nulls))
        # 没模型时要先自己连，不能把这个当成回落理由
        self.assertIn("window.connect", render)

        """重新生成时浏览器不能先 splice+save：会话写入方是服务端，两边都删会打架。"""
        render = (ROOT / "web" / "assets" / "chat" / "render-msg.js").read_text(encoding="utf-8")
        self.assertIn("window.serverAgentEnabled(state && state.settings)", render)
        self.assertIn("await send({ regen: true });", render)
        # 服务端分支必须在 splice 之前返回
        head = render.split("c.messages.splice(ui + 1)")[0]
        self.assertIn("return;", head, "服务端分支要提前 return，别走到本地删除")

    def test_attachments_go_through_upload(self):
        """图片附件必须先上传拿 id，再把 id 发给事件流端点（不再塞 data URL 进请求体）。"""
        render = (ROOT / "web" / "assets" / "chat" / "agent-render.js").read_text(encoding="utf-8")
        client = (ROOT / "web" / "assets" / "chat" / "agent-client.js").read_text(encoding="utf-8")
        self.assertIn("/api/agent/upload", render)
        self.assertIn("attachments: attachmentIds", render)
        self.assertIn("body.attachments", client)

    def test_text_attachments_fall_back(self):
        """服务端只吃图片：带文本附件的提问要主动弃权回旧路径，而不是悄悄丢掉附件。"""
        render = (ROOT / "web" / "assets" / "chat" / "agent-render.js").read_text(encoding="utf-8")
        self.assertIn('a.kind === "text"', render)
        self.assertIn("return null", render)

    def test_approval_decision_is_sent_back(self):
        """审批弹窗的决定必须回传给服务端，否则请求会一直等到超时。"""
        render = (ROOT / "web" / "assets" / "chat" / "agent-render.js").read_text(encoding="utf-8")
        self.assertIn("/api/tools/confirm/decide", render)
        self.assertIn("window.approveTool", render)
        self.assertIn("void handleAgentApproval(action);", render)


if __name__ == "__main__":
    unittest.main()
