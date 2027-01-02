# -*- coding: utf-8 -*-
"""聊天页：流式传输开关、增量追加与删除确认期间的重绘冻结。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
CORE = (CHAT / "core.js").read_text(encoding="utf-8")
SETTINGS = (CHAT / "settings.js").read_text(encoding="utf-8")
# 设置弹窗源码 = markup（settings-markup.js，先加载）+ handlers（events-settings.js）。
DIALOG = ((CHAT / "settings-markup.js").read_text(encoding="utf-8") + "\n" +
          (CHAT / "events-settings.js").read_text(encoding="utf-8"))
RENDER = (CHAT / "agent-render.js").read_text(encoding="utf-8")
MSG = (CHAT / "render-msg.js").read_text(encoding="utf-8")
I18N = (CHAT / "i18n.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
REFRESH_CSS = (ROOT / "web" / "assets" / "chat-refresh.css").read_text(encoding="utf-8")


class ChatStreamSettingTest(unittest.TestCase):
    def test_default_is_on(self):
        self.assertIn("stream: true", CORE)
        self.assertIn('$("sStream").checked = s.stream !== false;', SETTINGS)

    def test_settings_dialog_has_switch_and_hint(self):
        self.assertIn('id="sStream"', DIALOG)
        self.assertIn('data-i18n="流式传输"', DIALOG)
        self.assertIn('data-i18n-title="默认开启；关闭后回答完成再一次性显示"', DIALOG)
        self.assertIn('"流式传输": "Streaming"', I18N)
        self.assertIn('"默认开启；关闭后回答完成再一次性显示":', I18N)

    def test_save_persists_the_switch(self):
        self.assertIn('stream: $("sStream").checked', DIALOG)
        self.assertIn("s.stream = draft.stream", DIALOG)


class IncrementalRenderTest(unittest.TestCase):
    def test_raw_append_and_final_markdown(self):
        self.assertNotIn("PAINT_MS", RENDER)
        self.assertIn("appendData", RENDER)
        self.assertIn('answerSpan.className = "stream-raw"', RENDER)
        self.assertIn("window.md(text)", RENDER)
        self.assertIn("window.enhanceCode(target)", RENDER)
        self.assertIn(".bub .stream-raw{", CSS)


class StreamingAnswerFadeTest(unittest.TestCase):
    def test_new_answer_chunks_use_own_fade_span(self):
        self.assertIn("function appendStreamChunk(span, text)", RENDER)
        self.assertIn('chunk.className = "stream-chunk"', RENDER)
        self.assertIn("span.appendChild(chunk)", RENDER)
        self.assertIn("if (answerSpan) appendStreamChunk(answerSpan, text)", RENDER)
        self.assertIn(".bub .stream-raw .stream-chunk { animation: streamChunkIn", REFRESH_CSS)
        self.assertIn("@keyframes streamChunkIn", REFRESH_CSS)
        self.assertIn("from { opacity: .26; } to { opacity: 1; }", REFRESH_CSS)
        # 旧路径不能每帧整段替换正文，否则整条回答会重播动画（Strata 踩过的闪烁坑）
        self.assertNotIn("answerSpan.innerHTML", RENDER)
        self.assertNotIn("bubble.innerHTML = md(", RENDER)

    def test_reasoning_stays_plain_text_and_is_not_faded(self):
        self.assertIn("thinkText.appendData(text)", RENDER)
        self.assertNotIn("thinkText.className", RENDER)
        self.assertNotIn("stream-chunk", RENDER[RENDER.index("const ensureThink"):RENDER.index("const ensureAnswer")])

    def test_reduced_motion_turns_chunk_fade_off(self):
        self.assertIn("@media (prefers-reduced-motion: reduce)", REFRESH_CSS)
        self.assertIn(".bub .stream-raw .stream-chunk { animation: none !important; opacity: 1 !important; }", REFRESH_CSS)


class DeleteConfirmFreezeTest(unittest.TestCase):
    def test_render_is_frozen_while_confirming(self):
        self.assertIn("let pendingTurnDelete = false;", MSG)
        self.assertIn("if (pendingTurnDelete && !(opts && opts.force)) return;", MSG)
        self.assertIn("renderChat({ force: true })", MSG)

    def test_turn_index_is_recomputed_after_reload(self):
        self.assertIn("function findTurnIndex(c, target)", MSG)
        self.assertIn("const idx = findTurnIndex(c, userMsg);", MSG)
        self.assertIn("pendingTurnDelete = false;", MSG)

    def test_dangling_last_user_still_has_delete_entry(self):
        self.assertIn("const dangling = !next && i === c.messages.length - 1;", MSG)
        self.assertIn("appendUserMeta(bub, m, dangling", MSG)

    def test_last_turn_stuck_on_tool_chain_has_user_delete_entry(self):
        self.assertIn("function lastTurnCompleted(c)", MSG)
        self.assertIn("const lastUser = lastUserIndex(c);", MSG)
        self.assertIn("const unfinished = i === lastUser && !lastTurnCompleted(c);", MSG)
        self.assertIn("dangling || unfinished", MSG)
        self.assertIn('tail.role === "assistant" && !tail.tool_calls', MSG)
        self.assertIn("!tail.interrupted && !tail.failed && tail.meta", MSG)

    def test_stream_stays_busy_until_reload_finishes(self):
        self.assertIn("const releaseStream = () =>", RENDER)
        self.assertLess(RENDER.index("await window.reloadAfterTurn"),
                        RENDER.index("releaseStream();"))
        self.assertIn("window.renderChat({ noScroll: true })", RENDER)


if __name__ == "__main__":
    unittest.main()
