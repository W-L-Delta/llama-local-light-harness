# -*- coding: utf-8 -*-
"""刷新续传的静态守卫：壳走软刷新、前端重连/取消接线、首字前状态与设置草稿保护。"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"


def read_chat(name):
    return (CHAT / name).read_text(encoding="utf-8")


class ShellRefreshContractTest(unittest.TestCase):
    def test_windows_shell_refresh_sends_soft_refresh_to_chat_page(self):
        text = (ROOT / "chat-app" / "src" / "MainForm.cs").read_text(encoding="utf-8-sig")
        block = text.split("private void ReloadCurrent()", 1)[1].split("private void ToggleFloat()", 1)[0]
        self.assertIn('PostWebMessageAsJson("{\\"type\\":\\"soft-refresh\\"}")', block)
        self.assertIn("cur == chatView && chatLoaded", block)
        self.assertIn("cur.CoreWebView2.Reload()", block, "控制台/未加载时仍保留整页重载")
        self.assertLess(block.index("PostWebMessageAsJson"), block.index("cur.CoreWebView2.Reload()"),
                        "聊天页先走软刷新，不能先整页 Reload")

    def test_linux_shell_refresh_soft_for_chat_only(self):
        text = (ROOT / "shell" / "tlh_shell.py").read_text(encoding="utf-8")
        block = text.split("def reload_current():", 1)[1].split("header = Gtk.HeaderBar()", 1)[0]
        self.assertIn("chat.run_javascript(\"window.tlhSoftRefresh&&window.tlhSoftRefresh()\"", block)
        self.assertIn("console.reload()", block)
        self.assertNotIn("(console if idx == 1 else chat).reload()", block)


class FrontendResumeContractTest(unittest.TestCase):
    def test_new_modules_are_imported_in_dependency_order(self):
        main = read_chat("main.js")
        names = ["agent-client.js", "agent-status.js", "agent-render.js", "agent-runs.js",
                 "soft-refresh.js", "init.js"]
        positions = [main.index('import "./%s"' % name) for name in names]
        self.assertEqual(positions, sorted(positions))

    def test_remote_runs_participate_in_busy_lookup(self):
        core = read_chat("core.js")
        self.assertIn("window.localStreamForConv = localStreamForConv", core)
        self.assertIn("window.remoteRunForConv", core)
        self.assertIn("window.remoteRunList", core)

    def test_reload_reattaches_and_soft_refresh_hooks_exist(self):
        render = read_chat("render.js")
        self.assertIn("window.agentAfterRender", render)
        init = read_chat("init.js")
        self.assertIn("window.initAgentRuns", init)
        runs = read_chat("agent-runs.js")
        for needle in ("/api/agent/runs", "window.agentSend({ attach: entry })", "trimPersistedTurnTail",
                       "loadState({ preserveActive: true })"):
            self.assertIn(needle, runs)

    def test_stop_uses_explicit_cancel_not_disconnect(self):
        send = read_chat("send.js")
        block = send.split("async function stopStream(convId)", 1)[1].split("// ---------------- 图片附件", 1)[0]
        self.assertIn('"/api/agent/cancel"', block)
        self.assertNotIn(".abort()", block)
        client = read_chat("agent-client.js")
        self.assertIn('"/api/agent/attach"', client)
        self.assertIn("registerStream(convRef.id, { convId: convRef.id, model: turnModel, ctrl: myCtrl", read_chat("agent-render.js"))

    def test_settings_form_is_not_reset_by_render_while_open(self):
        render = read_chat("render.js")
        block = render.split("function renderAll(opts)", 1)[1].split("window.renderAll = renderAll", 1)[0]
        self.assertIn("const settingsOpen", block)
        self.assertIn("if (!settingsOpen) fillSettings();", block)
        self.assertIn("const keepScroll = !!(opts && opts.noScroll) || settingsOpen;", block)
        self.assertIn("renderChat(keepScroll ? { noScroll: true } : undefined);", block)
        settings = read_chat("events-settings.js")
        self.assertIn('renderAll({ noScroll: true }); fillSettings(); connect(); toast(I18N.t("已恢复默认设置"))', settings)

    def test_queue_paused_flag_survives_reload(self):
        self.assertIn("queuePaused: !!c.queuePaused", read_chat("state.js"))
        self.assertIn("c.queuePaused = !!on;", read_chat("queue.js"))
        sess = (ROOT / "panel" / "core" / "panelsess.py").read_text(encoding="utf-8")
        keys = sess.split("_META_KEYS = (", 1)[1].split(")", 1)[0]
        self.assertIn('"queuePaused"', keys)

    def test_soft_refresh_does_not_rebuild_the_document(self):
        js = read_chat("soft-refresh.js")
        for banned in ("location.reload", "renderAll(", "loadState(", "innerHTML ="):
            self.assertNotIn(banned, js)
        self.assertIn('msg.type === "soft-refresh"', js)
        self.assertIn("window.tlhSoftRefresh = tlhSoftRefresh", js)
        self.assertIn("loadPanelDefaults", js)
        self.assertIn("syncAgentRuns", js)


class PendingStatusContractTest(unittest.TestCase):
    def test_renderer_shows_status_for_every_waiting_phase(self):
        render = read_chat("agent-render.js")
        for needle in ('setTurnPending(bubble, "prepare")', 'setTurnPending(bubble, "context")',
                       'setTurnPending(bubble, "tool", action.name)',
                       'setTurnPending(bubble, "continue")', 'setTurnPending(bubble, "generating")',
                       "clearTurnPending(bubble)"):
            self.assertIn(needle, render)
        self.assertIn('else if (action.kind === "toolCall")', render)
        self.assertGreater(render.index('setTurnPending(bubble, "tool", action.name)'),
                           render.index('else if (action.kind === "toolCall")'))

    def test_pending_status_survives_stream_off_and_clears_on_finish(self):
        render = read_chat("agent-render.js")
        self.assertIn('if (!liveStream && typeof window.setTurnPending === "function")', render)
        self.assertIn("if (typeof window.clearTurnPending === \"function\") window.clearTurnPending(bubble);\n    // ---- 流式结束", render)

    def test_status_module_and_css_cover_accessibility_and_reduced_motion(self):
        js = read_chat("agent-status.js")
        self.assertIn('el.setAttribute("role", "status")', js)
        self.assertIn('el.setAttribute("aria-live", "polite")', js)
        self.assertIn('window.turnPendingLabel = turnPendingLabel', js)
        css = (ROOT / "web" / "assets" / "chat-refresh.css").read_text(encoding="utf-8")
        self.assertIn(".bub .turn-pending {", css)
        self.assertIn("@keyframes turnPendingDot", css)
        self.assertIn(".bub .turn-pending-dots i { animation: none; opacity: .62; }", css)
        i18n = read_chat("i18n.js")
        for key in ("正在准备请求…", "正在处理上下文（Prefill）…", "正在调用工具：{name}…",
                    "正在继续生成回答…", "正在生成回答…", "界面数据已刷新", "停止失败：{msg}"):
            self.assertIn('"%s"' % key, i18n, key)


if __name__ == "__main__":
    unittest.main()
