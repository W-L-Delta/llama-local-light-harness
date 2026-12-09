# -*- coding: utf-8 -*-
"""v0.3 卫生项守卫（静态断言）：死代码、加载顺序、焦点、轮询、渲染缓存、无障碍。

这些都是「改回去也没人报错」的地方，用断言钉住（审计 P2-18 / P3-16~P3-24）。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
CSS = (CHAT.parent / "chat.css").read_text(encoding="utf-8")
INIT = (CHAT / "init.js").read_text(encoding="utf-8")
TOOLS_JS = (CHAT / "tools.js").read_text(encoding="utf-8")
QUEUE_JS = (CHAT / "queue.js").read_text(encoding="utf-8")
CORE = (CHAT / "core.js").read_text(encoding="utf-8")
RENDER_MSG = (CHAT / "render-msg.js").read_text(encoding="utf-8")
EVENTS = (CHAT / "events.js").read_text(encoding="utf-8")
SETTINGS = (CHAT / "events-settings.js").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
CONSOLE_HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
THEME_JS = (ROOT / "panel" / "assets" / "ui" / "theme.js").read_text(encoding="utf-8")


class DeadCodeTest(unittest.TestCase):
    def test_stream_conv_is_gone(self):
        self.assertNotIn("streamConv", TOOLS_JS)

    def test_queue_id_param_is_gone(self):
        self.assertNotIn("queueId", QUEUE_JS)

    def test_multi_model_css_is_gone(self):
        for selector in (".sm-opt", ".models-flyout", ".mf-body", ".mf-row"):
            self.assertNotIn(selector, CSS)


class StreamControllerTest(unittest.TestCase):
    def test_stream_round_takes_caller_signal(self):
        self.assertIn("async function streamRound(messages, bub, tools, signal)", TOOLS_JS)
        self.assertIn("signal: signal,", TOOLS_JS)
        self.assertNotIn("signal: ctrl.signal", TOOLS_JS)
        self.assertIn("streamRound(msgs, bub, roundTools, myCtrl.signal)", TOOLS_JS)

    def test_turn_files_declared_before_finalizer(self):
        self.assertLess(TOOLS_JS.index("const turnFiles = [];"),
                        TOOLS_JS.index("const finalizeInterrupted ="))


class FocusPollingTest(unittest.TestCase):
    def test_single_focus_listener(self):
        self.assertEqual(INIT.count('window.addEventListener("focus"'), 1)
        self.assertEqual(INIT.count("function refreshPeripheral"), 1)

    def test_hidden_tab_does_not_poll(self):
        self.assertIn('document.visibilityState !== "hidden"', INIT)
        self.assertIn("refreshPeripheral(); }, 20000)", INIT)


class RenderCacheTest(unittest.TestCase):
    def test_markdown_result_is_cached(self):
        self.assertIn("function mdCached(", RENDER_MSG)
        self.assertIn("mdCached(text || \"\")", RENDER_MSG)
        self.assertNotIn('bub.innerHTML = md(text || "")', RENDER_MSG)


class SettingsOrderGuardTest(unittest.TestCase):
    def test_settings_owner_loads_before_events(self):
        self.assertLess(CHAT_HTML.index("events-settings.js"), CHAT_HTML.index("events.js"))

    def test_events_has_null_guard(self):
        self.assertIn('if ($("sAccent") && $("sAccentColor"))', EVENTS)


class A11yTest(unittest.TestCase):
    def test_toast_is_live_region(self):
        self.assertIn('id="toast" role="status" aria-live="polite"', CHAT_HTML)
        self.assertIn('id="toast" role="status" aria-live="polite"', CONSOLE_HTML)

    def test_dialog_has_role_and_focus_trap(self):
        self.assertIn('role="dialog" aria-modal="true"', CORE)
        self.assertIn('e.key === "Tab"', CORE)
        self.assertIn('setAttribute("aria-modal", "true")', SETTINGS)


class ResponsiveTest(unittest.TestCase):
    def test_responsive_and_reduced_motion(self):
        self.assertIn("@media (max-width: 900px)", CSS)
        self.assertIn("@media (prefers-reduced-motion: reduce)", CSS)


class ThemeAccentTest(unittest.TestCase):
    def test_console_sends_explicit_accent(self):
        self.assertIn("accent: accent || border,", THEME_JS)
        self.assertIn("postTheme(shade(base, light ? 4 : -6), ink, accent, accent);", THEME_JS)


if __name__ == "__main__":
    unittest.main()
