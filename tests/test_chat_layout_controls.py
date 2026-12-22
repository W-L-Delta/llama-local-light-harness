# -*- coding: utf-8 -*-
"""DSH 风格行宽拖柄与轮次选择条：静态/接线守卫（行为细测见 tests/js/layout_controls.test.cjs）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "chat-layout.css").read_text(encoding="utf-8")
WIDTH = (ROOT / "web" / "assets" / "chat" / "width-controls.js").read_text(encoding="utf-8")
RAIL = (ROOT / "web" / "assets" / "chat" / "turn-rail.js").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
RENDER = (ROOT / "web" / "assets" / "chat" / "render-msg.js").read_text(encoding="utf-8")


class ChatLayoutControlsTest(unittest.TestCase):
    def test_html_loads_layout_css_and_places_dsh_controls_inside_chat(self):
        self.assertLess(HTML.index('href="/assets/chat-refresh.css"'),
                        HTML.index('href="/assets/chat-layout.css"'))
        self.assertLess(HTML.index('href="/assets/chat-layout.css"'),
                        HTML.index('href="/vendor/katex/katex.min.css"'))
        self.assertIn('<div class="turn-rail" id="turnRail" hidden>', HTML)
        self.assertIn('role="tooltip"', HTML)
        self.assertIn('data-side="left" data-width-handle="left"', HTML)
        self.assertIn('data-side="right" data-width-handle="right"', HTML)
        self.assertLess(HTML.index('id="widthHandleLeft"'), HTML.index('<div class="composer">'))

    def test_width_axis_keeps_old_default_and_follows_dsh_clamp(self):
        self.assertIn("const DEFAULT_WIDTH = 860", WIDTH)
        self.assertIn("const CONTENT_MIN = 640", WIDTH)
        self.assertIn("const CONTENT_EDGE_BUDGET = 176", WIDTH)
        self.assertIn('const WIDTH_KEY = "tlh.conversation.contentWidth"', WIDTH)
        self.assertIn("Math.round(width) + \"px\"", WIDTH)
        self.assertIn(".thread { width: var(--tlh-chat-width, 860px); max-width: 100%;", CSS)
        self.assertIn(".composer .inner { max-width: var(--tlh-chat-width, 860px); }", CSS)
        self.assertIn(".row.assistant > .body { max-width: 100%; }", CSS)

    def test_two_dsh_style_width_handles_with_pointer_capture_and_glow(self):
        self.assertIn('data-side="left"', HTML)
        self.assertIn('data-side="right"', HTML)
        self.assertIn("100% - var(--tlh-chat-width, 860px)) / 2 - 48px", CSS)
        self.assertIn("calc(50% + var(--tlh-chat-width, 860px) / 2 + 24px)", CSS)
        self.assertIn("--tlh-width-glow-y", CSS)
        self.assertIn("linear-gradient(", CSS)
        self.assertIn("cursor: col-resize", CSS)
        for token in ("setPointerCapture", "releasePointerCapture", "lostpointercapture",
                      "data-dragging", "localStorage.setItem", "prefers-reduced-motion"):
            self.assertIn(token, WIDTH + CSS)

    def test_turn_rail_matches_dsh_marks_hover_preview_and_tail_read_position(self):
        self.assertIn("const RAIL_GUTTER_MIN = 74", RAIL)
        self.assertIn("const FOLLOW_THRESHOLD = 25", RAIL)
        self.assertIn("const TURN_OFFSET = 24", RAIL)
        self.assertIn("rows.length >= 2", RAIL)
        self.assertIn("Array.from(thread.querySelectorAll(\".row.user\"))", RAIL)
        self.assertIn("is-active", RAIL)
        self.assertIn("is-preview", RAIL)
        self.assertIn("MutationObserver", RAIL)
        self.assertIn("aria-current", RAIL)
        self.assertIn("aria-label", RAIL)
        self.assertIn("turnRailPreviewPrompt", RAIL)
        self.assertIn("flex: 0 0 10px", CSS)
        self.assertIn("scaleX(.6)", CSS)
        self.assertIn("scaleX(.9)", CSS)
        self.assertIn("scaleX(1)", CSS)
        self.assertIn("width: 300px", CSS)
        self.assertIn("-webkit-line-clamp: 3", CSS)

    def test_history_rows_carry_message_index_for_preview_lookup(self):
        self.assertIn("row.dataset.msgIndex = String(opts.msgIndex)", RENDER)
        self.assertIn("{ container: frag, msgIndex: i }", RENDER)

    def test_new_ui_strings_have_english_translations(self):
        for key, en in (("拖动调整回答宽度", "Drag to resize the answer"),
                        ("轮次选择", "Turn navigator"),
                        ("跳到第 {turn} 轮", "Jump to turn {turn}"),
                        ("第 {turn} 轮", "Turn {turn}")):
            self.assertIn('"%s": "%s"' % (key, en), I18N)

    def test_width_and_rail_do_not_touch_server_data_or_change_tools(self):
        for forbidden in ("apiPost(", "apiGet(", "/api/", "fetch("):
            self.assertNotIn(forbidden, WIDTH)
            self.assertNotIn(forbidden, RAIL)
        self.assertNotIn("tools", WIDTH.lower())


if __name__ == "__main__":
    unittest.main()
