# -*- coding: utf-8 -*-
"""服务端控制面流式渲染：重新生成顺序 + 工具轨迹位置（2026-12-13 实测反馈）。

迁移前（浏览器控制面）的行为：
- 「重新生成」= 先 `splice(ui + 1)` 丢掉旧回答 → `renderChat()` → 再 `send({regen:true})`，
  所以旧回答在重新生成开始前就消失；
- 每一轮上游请求一个 assistant 气泡，`renderTrace()` 把工具轨迹追加到 #thread，
  下一轮再开新气泡，轨迹自然落在两轮文字之间。

迁移后回归成了「一个气泡跑完整轮」+「先重新生成、结束时才删旧的」。这里用静态守卫
把两个顺序钉住，防止再退回去。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 消息渲染源码 = render-meta.js（先加载：底栏/失败提示/复制）+ render-msg.js（气泡/线程/欢迎态）。
RENDER_MSG = "\n".join(
    (ROOT / "web" / "assets" / "chat" / name).read_text(encoding="utf-8")
    for name in ("render-meta.js", "render-msg.js")
)
AGENT_RENDER = (ROOT / "web" / "assets" / "chat" / "agent-render.js").read_text(encoding="utf-8")


class RegenerateOrderTest(unittest.TestCase):
    def test_old_answer_is_dropped_before_sending(self):
        start = RENDER_MSG.index("async function regenerateAnswer()")
        block = RENDER_MSG[start:start + 1200]
        splice_at = block.index("c.messages.splice(ui + 1)")
        render_at = block.index('if (typeof renderChat === "function") renderChat();')
        send_at = block.index("await send({ regen: true })")
        self.assertLess(splice_at, render_at, "先丢掉旧回答，再重画")
        self.assertLess(render_at, send_at, "重画完成后才开始重新生成")

    def test_browser_does_not_save_the_dropped_round(self):
        """会话写入方是服务端：浏览器只同步视图，不能自己 save()。"""
        start = RENDER_MSG.index("async function regenerateAnswer()")
        block = RENDER_MSG[start:start + 1200]
        self.assertNotIn("save()", block)


class ToolTracePlacementTest(unittest.TestCase):
    def test_one_bubble_per_round(self):
        self.assertIn("let bubble = window.addRow(\"assistant\"", AGENT_RENDER)
        self.assertIn("const startRound = () =>", AGENT_RENDER)
        self.assertIn("if (roundDone) startRound();", AGENT_RENDER)
        self.assertIn("let roundDone = false;", AGENT_RENDER)

    def test_tool_trace_is_appended_between_rounds(self):
        """renderTrace 追加到 #thread（下一轮的新气泡会排在它后面），不能塞进气泡里。"""
        self.assertIn("window.renderTrace(bubble, tc, action.output)", AGENT_RENDER)
        self.assertIn("roundDone = true;", AGENT_RENDER)

    def test_text_buffers_are_per_round(self):
        self.assertIn("roundReasoning += action.text", AGENT_RENDER)
        self.assertIn("roundAnswer += action.text", AGENT_RENDER)

    def test_meta_only_on_the_last_bubble(self):
        self.assertIn("window.appendMsgMeta(bubble, meta, roundAnswer, liveMeta, liveMeta)",
                      AGENT_RENDER)
        self.assertNotIn("appendMsgMeta(bub,", AGENT_RENDER)

    def test_no_stale_single_bubble_reference(self):
        """旧的单气泡变量叫 bub；留着任何一处都会把工具轨迹又写回底部/被覆盖。"""
        self.assertNotIn("bub.innerHTML", AGENT_RENDER)
        self.assertNotIn("renderTrace(bub,", AGENT_RENDER)


class FailureHintTest(unittest.TestCase):
    """输出被截断时要有「怎么办」的提示（旧 catch 里的 failure-hint）。"""

    def test_truncated_failure_adds_a_hint(self):
        self.assertIn("FAILURE_TRUNCATED_RE", RENDER_MSG)
        self.assertIn("failure-hint", RENDER_MSG)
        self.assertIn("看起来是模型输出被截断", RENDER_MSG)
        i18n = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
        self.assertIn("看起来是模型输出被截断", i18n, "英文词条也要在（i18n.js 里已有）")


class CreatedFilePillTest(unittest.TestCase):
    """写完文件要立刻有药丸可点（旧 settle 里的 renderFilePill）。"""

    def test_streaming_path_renders_the_pill(self):
        self.assertIn("window.createdPath", AGENT_RENDER)
        self.assertIn("window.renderFilePill", AGENT_RENDER)


class AbortRollbackUiTest(unittest.TestCase):
    """「请求还没发出就被停」时，输入框和待发附件要还回去（旧 rollbackBeforeStart）。"""

    def test_rolled_back_turn_restores_the_composer(self):
        self.assertIn("action.message.rolled_back", AGENT_RENDER)
        self.assertIn("window.pendingAtts = atts.slice()", AGENT_RENDER)
        self.assertIn('input.value = text', AGENT_RENDER)


class AttachmentChipTest(unittest.TestCase):
    """文本附件发送时也要带展示元数据，否则气泡下没有「📄 名称（N 字）」芯片。"""

    def test_live_user_row_carries_files_metadata(self):
        self.assertIn("const fileMeta = textFiles.length", AGENT_RENDER)
        self.assertIn('window.addRow("user", text, imageUrls.length ? imageUrls : null, fileMeta', AGENT_RENDER)


class SessionTitleUiTest(unittest.TestCase):
    """第一轮提问定标题（2026-12-13 回归）：发送路径必须调用 autoTitle。

    不调用的话浏览器整包保存会把服务端标题覆盖回「新会话」，服务端下一轮又用最新
    提问命名 → 会话标题变成最后一次提问。
    """

    def test_agent_send_sets_the_title_on_first_message(self):
        self.assertIn("window.autoTitle(convRef", AGENT_RENDER)
        send = (ROOT / "web" / "assets" / "chat" / "send.js").read_text(encoding="utf-8")
        # 默认标题哨兵由 state.js 统一判断；显示层按当前语言翻译，存储仍保留「新会话」。
        self.assertIn("if (window.isDefaultConvTitle(c.title))", send)
        self.assertIn("window.LEGACY_DEFAULTS.convTitle", send)


if __name__ == "__main__":
    unittest.main()
