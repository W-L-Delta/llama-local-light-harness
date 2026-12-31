# -*- coding: utf-8 -*-
"""前端事件渲染层的可测层：把 tests/js/agent_render.test.cjs 接进 unittest。

`web/assets/chat/agent-render.js` 里能纯测的是 `planAgentEvent()`（事件 → 渲染动作）；
DOM 应用层 `agentSend()` 靠无头浏览器冒烟验证（`tests/test_browser_sse_smoke.py`）。
这里额外做一组静态守卫：阶段 4 之后浏览器只剩一条控制面，别让它悄悄长回来。
"""
import re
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


def strip_js_comments(text: str) -> str:
    """注释里会写「旧 XXX 已删除」，死代码检查只看真实代码。"""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)(?<!:)//[^\n]*", "", text)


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
        for gone in ("streamRound", "permissionSignature", "finalizeInterrupted"):
            self.assertNotIn(gone, tools, f"{gone} 还在 tools.js 里")
        # DC-01/02/04/06：旧控制面残留的导出/helper 已删，不能再从任何前端模块回流
        banned = {
            "pure.js": ("capReasoning", "thinkingKwargs", "permissionNotice", "parseSseLine",
                        "mergeToolCalls", "isAbortError", "abortError", "decodeTps",
                        "countTurns", "splitIndex", "MAX_REASONING"),
            "render-msg.js": ("shortModel", "clipToolOutput", "toolBudgetLeft"),
            "render-meta.js": ("shortModel", "clipToolOutput", "toolBudgetLeft"),
            "events-model.js": ("lastAssistantModel",),
            "send.js": ("visionOk",),
            "tools-policy.js": ("autoApproved",),
            "agent-render.js": ("noteAgentFallback", "__agentFallbacks"),
            "tools-ui.js": ("trimWrittenArgs", "TRIM_KEEP"),
            "events-input.js": ("CODE_LANG",),
        }
        for fname, names in banned.items():
            text = strip_js_comments(read(fname))
            for name in names:
                self.assertNotIn(name, text, f"{name} 还在 {fname} 里（死代码应随 DC 清理删除）")

    def test_switch_is_retired(self):
        """阶段 4：开关已退役，设置面板与客户端都不该再出现它。"""
        for name in ("events-settings.js", "settings-markup.js", "settings.js", "core.js", "agent-client.js"):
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
        tools = (ROOT / "panel" / "tools_catalog.py").read_text(encoding="utf-8")
        self.assertIn("t.desc_en", policy)
        self.assertIn("function toolDesc(t)", policy)
        self.assertIn('def tools_for(level: str, lang: str = "zh")', tools)

    def test_agent_send_has_no_old_loop_abstention(self):
        """弃权只提示未连上模型，不再返回 null 去走已删除的旧循环。"""
        render = read("agent-render.js")
        self.assertNotIn("return null", render)
        self.assertIn("模型还没连上，稍后再试", render)
        self.assertIn("window.connect", render)

    def test_regenerate_drops_the_old_answer_locally(self):
        """重新生成沿用迁移前的顺序：先本地去掉旧回答、重画，再请求服务端。

        浏览器**不保存**（保存仍是服务端的事），所以只 splice 视图 + renderChat，
        然后 `send({ regen: true })`；服务端 regen 分支自己会 drop_after_last_user()。
        """
        render = read("render-msg.js")
        block = render.split("async function regenerateAnswer")[-1].split("async function deleteRound")[0]
        self.assertIn("c.messages.splice(ui + 1)", block, "旧回答要先从视图里去掉")
        self.assertIn("await send({ regen: true });", block)
        self.assertNotIn("\n    save();", block, "浏览器不写会话，保存归服务端")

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

    def test_stream_appends_raw_and_finalizes_once(self):
        """流式期间增量追加纯文本；回答结束/换轮时统一 md 重排。

        不再按 PAINT_MS 定时整段重绘，避免每个刷新周期重复跑 Markdown/KaTeX；
        收尾仍要保留公式、代码增强、思考块重建与 sanitizeAnswer。
        """
        render = read("agent-render.js")
        self.assertNotIn("PAINT_MS", render, "50ms 整段重绘已移除")
        self.assertIn("appendData", render, "流式期间应增量追加文本节点")
        self.assertIn("stream-raw", render, "增量文本容器")
        self.assertIn("window.md(text)", render, "收尾必须用 md 重排（公式）")
        self.assertIn("window.enhanceCode(target)", render, "收尾要跑代码块增强")
        self.assertIn("window.buildThink(reasoning)", render, "思考块要整段重建")
        self.assertIn("window.sanitizeAnswer(answer)", render, "收尾要清 think 残片")
        self.assertIn("stream === false", render, "设置关闭时只累计不增量显示")
        # 服务端 meta（含 tok/s）要直接用在流式结束那一帧，别等重绘
        self.assertIn("serverMeta = action.message.meta", render)
        # 截断提示与空回复兜底也别丢
        self.assertIn('finishReason === "length"', render)
        self.assertIn("（空回复，可能是 max_tokens 太小被思考吃光）", render)

    def test_message_rows_show_who_is_speaking(self):
        """气泡上方要有名字行（QQ 群聊样式）：模型用卡上的显示名，提问方用设置里的名字。

        旧实现把 label 算出来又从没插进 DOM，名字只能靠头像 title 悬停看到。
        """
        render = read("render-msg.js")
        css = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
        self.assertIn('class="name"', render, "气泡上方没有名字元素")
        self.assertIn("esc(label)", render, "名字没有真的渲染出来")
        self.assertIn("const label = isUser ? userName : (nameFor(model) || \"AI\")", render)
        self.assertIn(".row .name{", css)
        self.assertIn(".row.user .name{text-align:right}", css)

    def test_custom_display_name_is_only_for_message_bubble_header(self):
        """显示名只在气泡头像旁的名字行生效；模型下拉/侧栏标题/toast 用真实模型名。"""
        settings = read("settings.js")
        self.assertIn("if (m.display_name) names[m.alias] = m.display_name;", settings)
        self.assertIn("label: m.label || m.alias", settings,
                      "modelCatalog.label 必须是真实模型名（不混入 display_name）")
        render = read("render-msg.js")
        self.assertIn("return cfgNames[t] || (c && c.label) || t;", render, "气泡名字行仍用显示名")
        self.assertIn("function modelNameFor(id)", render)
        self.assertIn("return (c && c.label) || t;", render)
        self.assertIn("window.modelNameFor = modelNameFor;", render)
        chat_render = read("render.js")
        self.assertNotIn("cfgNames[c.id] || c.id", chat_render, "模型下拉不再用显示名")
        self.assertNotIn("cfgNames[c.id] || \"\"", chat_render, "显示名不进入下拉签名")
        self.assertIn("o.textContent = c.id + poolTag", chat_render)
        self.assertIn("o.textContent = c.id + (inst && inst.running", chat_render)
        self.assertIn("window.modelNameFor(modelId)", read("render-sidebar.js"),
                      "侧栏状态标题用真实模型名")
        events_model = read("events-model.js")
        self.assertNotIn("nameFor(next)", events_model, "toast/提示不应显示自定义显示名")
        self.assertIn("modelNameFor(next)", events_model)

    def test_approval_decision_is_sent_back(self):
        """审批弹窗的决定必须回传给服务端，否则请求会一直等到超时。"""
        render = read("agent-render.js")
        self.assertIn("/api/tools/confirm/decide", render)
        self.assertIn("window.approveTool", render)
        self.assertIn("void handleAgentApproval(action);", render)


if __name__ == "__main__":
    unittest.main()
