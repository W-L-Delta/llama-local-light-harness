# -*- coding: utf-8 -*-
"""v0.3.1 P0 chat visual refresh guards: welcome, sidebar, composer, mobile, code palette."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
CSS = ((ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8") + "\n" +
       (ROOT / "web" / "assets" / "chat-refresh.css").read_text(encoding="utf-8"))
HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")


def read(name):
    return (CHAT / name).read_text(encoding="utf-8")


def settings_src():
    """设置弹窗源码：markup 已拆到 settings-markup.js，与 events-settings.js 的 handlers 合并检查。"""
    return read("settings-markup.js") + "\n" + read("events-settings.js")


class WelcomeStateTest(unittest.TestCase):
    def test_empty_state_uses_penrose_mark_and_large_heading(self):
        src = read("render-msg.js")
        self.assertIn('class="empty welcome"', src)
        self.assertIn('src="/assets/app.png"', src)
        self.assertIn('class="welcome-mark"', src)
        self.assertIn('class="welcome-eyebrow"', src)
        self.assertIn('I18N.t("你好，这里是 TL Harness")', src)
        self.assertIn(".empty.welcome b", CSS)
        self.assertIn("font-size: clamp(28px, 4vw, 38px)", CSS)

    def test_penrose_shows_in_every_welcome_state(self):
        # 彭罗斯三角是空会话的默认标记：有没有模型卡背景图都显示，只有离开欢迎空态才不显示。
        render = read("render-msg.js")
        self.assertIn('app.classList.toggle("welcome-empty", !!thread.querySelector(".empty"));', render)
        self.assertNotIn('!!thread.querySelector(".empty") && !window.__hasModelBackground', render)
        self.assertIn(".empty.welcome .welcome-mark { display: block;", CSS)
        self.assertNotIn(".empty.welcome .welcome-mark { display: none;", CSS)
        self.assertNotIn("#app.welcome-empty .empty.welcome .welcome-mark", CSS)

    def test_background_is_blurred_while_empty_and_clears_when_content_arrives(self):
        render = read("render-msg.js")
        skins = read("skins.js")
        # class 只看会话是否为空；has-model-bg 只决定背景是磨砂背景图还是主题渐变
        self.assertIn('app.classList.toggle("has-model-bg", !!window.__hasModelBackground);', render)
        self.assertIn("window.__hasModelBackground = !!imageUrl", skins)
        self.assertIn("window.syncWelcomeState", skins)
        # 空会话里背景图层整体模糊并外扩盖住边缘；撤掉 welcome-empty 后 filter/transform 过渡回清晰
        self.assertIn(".bglayer { transition: opacity .9s ease, filter .9s ease, transform .9s ease; }", CSS)
        self.assertIn("#app.welcome-empty.has-model-bg .bglayer { filter: blur(20px); transform: scale(1.12); }", CSS)
        # 有背景图且空会话时：欢迎层不再用不透明主题渐变盖住背景，改为半透明薄纱
        self.assertIn("#app.welcome-empty.has-model-bg .welcome-ambient { background:", CSS)
        self.assertIn("#app.welcome-empty.has-model-bg .welcome-ambient::before", CSS)
        self.assertIn("opacity: .22;", CSS)
        # 无背景图的空会话仍是原来的主题渐变氛围
        self.assertIn("#app.welcome-empty .welcome-ambient { opacity: 1; }", CSS)
        self.assertIn("#app:not(.welcome-empty) #tint { opacity: 0 !important; }", CSS)
        self.assertIn("transition: opacity .6s ease", CSS)
        # reduced-motion 下背景模糊也不做过渡动画
        self.assertIn(".welcome-ambient, .bglayer, .chat::after, .new-chat, #btnSend, .conv, .ws { transition-duration: .001ms !important; }", CSS)

    def test_custom_background_feathers_edges_into_theme_color(self):
        # 自定义背景图在 .chat 四边用主题色(--bg0)向透明渐变羽化；只在 has-model-bg 且非欢迎空态时显示，
        # 有内容后随 welcome-empty 移除淡入，且不遮住 z2 的聊天内容、不做边缘高斯模糊。
        self.assertIn('.chat::after { content: ""; position: absolute; inset: 0; z-index: 1; pointer-events: none; opacity: 0; transition: opacity .9s ease; background:', CSS)
        self.assertIn("linear-gradient(to right, var(--bg0) 0%, transparent 7%)", CSS)
        self.assertIn("linear-gradient(to left, var(--bg0) 0%, transparent 7%)", CSS)
        self.assertIn("linear-gradient(to bottom, var(--bg0) 0%, transparent 5%)", CSS)
        self.assertIn("linear-gradient(to top, var(--bg0) 0%, transparent 8%)", CSS)
        self.assertIn("#app.has-model-bg:not(.welcome-empty) .chat::after { opacity: 1; }", CSS)
        self.assertNotIn("#app.has-model-bg .chat::after { opacity: 1; }", CSS)
        self.assertNotIn("#app.welcome-empty .chat::after", CSS)
        self.assertIn(".chat-scroll{position:relative;z-index:2;", CSS)

    def test_default_user_label_is_me_and_welcome_says_here_is(self):
        self.assertIn('I18N.t("我")', read("render-msg.js"))
        self.assertIn('data-i18n-placeholder="我"', settings_src())
        self.assertIn('"我": "Me"', read("i18n.js"))
        self.assertNotIn('"这里是": "This is me"', read("i18n.js"))
        self.assertIn('I18N.t("你好，这里是 TL Harness")', read("render-msg.js"))
        self.assertIn('"你好，这里是 TL Harness": "Hi, this is TL Harness"', read("i18n.js"))

    def test_welcome_text_is_not_selectable_or_draggable(self):
        self.assertIn(".empty.welcome, .empty.welcome * { -webkit-user-select: none; user-select: none; }", CSS)
        self.assertIn("pointer-events: none; -webkit-user-drag: none;", CSS)
        self.assertIn('draggable="false"', read("render-msg.js"))

    def test_penrose_mark_rotates_slowly_clockwise(self):
        self.assertIn("animation: welcomeSpin 24s linear infinite", CSS)
        self.assertIn("@keyframes welcomeSpin", CSS)
        self.assertIn("to { transform: rotate(360deg); }", CSS)

    def test_welcome_does_not_add_suggestion_cards(self):
        src = read("render-msg.js") + HTML
        self.assertNotIn("suggest-grid", src)
        self.assertNotIn("suggest-card", src)

    def test_add_row_still_clears_empty_placeholder(self):
        src = read("render-msg.js")
        block = src[src.index("function addRow("):]
        block = block[:2000]
        self.assertIn('.querySelector(".empty")', block)
        self.assertIn("empty.remove()", block)
        self.assertIn("syncWelcomeState()", block)


class SidebarRefreshTest(unittest.TestCase):
    def test_new_chat_button_and_kbd_hint(self):
        self.assertIn('class="new-chat" id="convNew"', HTML)
        self.assertIn('data-i18n="新建会话"', HTML)
        self.assertIn("<kbd>Ctrl K</kbd>", HTML)
        self.assertNotIn('id="convNew" title="新建会话" data-i18n-title="新建会话">＋', HTML)

    def test_conversation_section_has_plus_button_to_create_in_active_workspace(self):
        self.assertIn('id="convNewHead" type="button" title="新建会话" data-i18n-title="新建会话"', HTML)
        header = HTML[HTML.index('class="side-head" style="margin-top:10px"'):HTML.index('<div id="convList">')]
        self.assertIn('id="convHead" data-i18n="会话"', header)
        self.assertIn('id="convNewHead"', header)
        events = read("events.js")
        self.assertIn("function newConversation() {", events)
        self.assertIn('$("convNew").addEventListener("click", newConversation);', events)
        self.assertIn('convNewHead.addEventListener("click", newConversation);', events)
        block = events[events.index("function newConversation() {"):events.index('$("convNew").addEventListener')]
        self.assertIn("ws().convs.unshift(c);", block)
        self.assertIn("state.activeConv = c.id;", block)
        init = read("init.js")
        self.assertIn('const newHead = $("convNewHead");', init)
        self.assertIn('newHead.addEventListener("click", closeOnPick);', init)
        self.assertIn(".side-head .iconbtn { width: 23px; height: 23px;", CSS)

    def test_directory_listing_feature_and_controls_are_removed(self):
        self.assertNotIn("chipListing", HTML)
        self.assertNotIn('id="sWsListing"', settings_src())
        self.assertNotIn("includeListing", read("state.js") + read("events.js") + settings_src() + read("settings.js"))
        self.assertNotIn("chipListing", read("render-sidebar.js") + read("events.js") + read("settings.js"))
        runtime = (ROOT / "panel" / "agent" / "runtime.py").read_text(encoding="utf-8")
        view = (ROOT / "panel" / "agent" / "view.py").read_text(encoding="utf-8")
        send = read("send.js")
        self.assertNotIn("include_listing", runtime + view)
        self.assertNotIn("listing_text", runtime)
        self.assertNotIn("dirListing", send)
        self.assertNotIn("includeListing", send)
        self.assertNotIn("listingCache", send)

    def test_conversation_preview_and_relative_time(self):
        src = read("render-sidebar.js")
        self.assertIn("function convPreviewText(", src)
        self.assertIn("function fmtRelativeTime(", src)
        self.assertIn('class="conv-glyph"', src)
        self.assertIn('class="conv-sub"', src)
        self.assertIn('I18N.t("刚刚")', src)
        self.assertIn(".conv-sub", CSS)

    def test_status_card_and_mobile_drawer(self):
        src = read("render-sidebar.js")
        render = read("render.js")
        init = read("init.js")
        self.assertIn('id="sideStatus"', HTML)
        self.assertIn('id="sync"', HTML)
        self.assertIn('id="sideScrim"', HTML)
        self.assertIn('id="mobileMenu"', HTML)
        self.assertIn("window.renderSideStatus = renderSideStatus", src)
        self.assertIn("window.renderSideStatus()", render)
        self.assertIn('document.body.classList.toggle("sidebar-open"', init)
        self.assertIn("e.key !== \"k\"", init)
        self.assertIn("@media (max-width: 960px)", CSS)
        self.assertIn("@media (max-height: 720px)", CSS)

    def test_icons_are_inline_svg_not_glyph_swap_points(self):
        src = read("render-sidebar.js")
        self.assertIn("const WS_ICON = '<span class=\"ws-ico\" aria-hidden=\"true\"><svg", src)
        self.assertIn("const ICON_RENAME = '<svg", src)
        self.assertIn("const ICON_DELETE = '<svg", src)
        self.assertIn("<svg viewBox=\"0 0 24 24\" width=\"15\" height=\"15\"", HTML)


class ThemeBootGateTest(unittest.TestCase):
    def test_console_theme_does_not_apply_default_before_settings(self):
        theme = (ROOT / "panel" / "assets" / "ui" / "theme.js").read_text(encoding="utf-8")
        self.assertNotIn("  apply(DEFAULT_THEME, DEFAULT_ACCENT);\n\n  load();", theme)
        self.assertIn("let lastKey = null;", theme)
        self.assertIn("if (!ok) return;", theme)
        self.assertIn("apply(s.accent, s.accentColor);", theme)
        self.assertIn("const s = settings || {};", theme)

    def test_skins_wait_for_state_and_model_look_before_first_apply(self):
        skins = read("skins.js")
        init = read("init.js")
        self.assertIn("let ready = false;", skins)
        self.assertIn("if (!ready) return;", skins)
        self.assertIn("window.__enableSkins = enableSkins;", skins)
        self.assertIn('if (typeof window.__enableSkins === "function") window.__enableSkins();', init)
        a = init.index("await loadModelLook();")
        b = init.index("window.__enableSkins();", a)
        self.assertLess(a, b)
        # 状态到了之后首屏缓存写回仍由 applySkin 负责
        self.assertIn('localStorage.setItem("llama-palette"', skins)


class VisualTokenTest(unittest.TestCase):
    def test_both_bubbles_use_transparent_accent_gradient(self):
        # 提问与 AI 的框都回到最初提问框的高透明 accent 渐变，文字改由背景图亮点自适应。
        self.assertIn(".row.user .bub { border-color: var(--accent-border); border-radius: 17px 17px 6px 17px; background: linear-gradient(135deg, var(--accent-soft), var(--accent-faint)); }", CSS)
        self.assertIn(".row.assistant .bub { border-color: var(--line); border-radius: 6px 17px 17px 17px; background: linear-gradient(135deg, var(--accent-soft), var(--accent-faint)); }", CSS)
        self.assertNotIn("background-color: var(--user-bg); background-image:", CSS)
        self.assertNotIn("border-radius: 6px 17px 17px 17px; background: var(--panel2); }", CSS)

    def test_custom_background_adapts_chat_text_color(self):
        skins = read("skins.js")
        self.assertIn("function analyzeBgInk(url)", skins)
        self.assertIn("analyzeBgInk(next_url);", skins)
        self.assertIn('app.classList.toggle("bg-ink-light", kind === "light");', skins)
        self.assertIn('app.classList.toggle("bg-ink-dark", kind === "dark");', skins)
        self.assertIn("ctx.getImageData(0, 0, n, n).data", skins)
        self.assertIn('darkOk >= lightOk ? "dark" : "light"', skins)
        self.assertIn('window.__bgInk = kind || "";', skins)
        self.assertIn("setBgInk(\"\");", skins)
        self.assertIn("if (seq !== inkSeq || url !== curImage) return;", skins)
        self.assertIn('vars["--theme-text"] = vars["--text"];', skins)
        self.assertIn('vars["--theme-dim"] = vars["--dim"];', skins)
        self.assertIn('vars["--theme-dim2"] = vars["--dim2"];', skins)
        self.assertIn('vars["--theme-accent-text"] = vars["--accent-text"];', skins)
        self.assertIn('vars["--accent-text-on-dark"] = accentTextFor(_bgAccent, false);', skins)
        self.assertIn('vars["--accent-text-on-light"] = accentTextFor(_bgAccent, true);', skins)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat { --text: #f7f9fc;", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-dark .chat { --text: #0f1115;", CSS)
        self.assertIn("--accent-text: var(--accent-text-on-dark);", CSS)
        self.assertIn("--accent-text: var(--accent-text-on-light);", CSS)
        # 不透明岛复位：代码块/思考框/表头/行内代码/审批参数/头像用回主题原字色并去掉阴影
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .bub pre,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .bub .code-wrap,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .bub details.think,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .bub table th,", CSS)
        # 底栏的 copy / act 按钮（截图里「删除这条提问」等）底是不透明主题 --field，全部复位主题字色
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .amsg-meta .copy,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .umsg-meta .copy,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .amsg-meta .act,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .umsg-meta .act,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-dark .chat .umsg-meta .act,", CSS)
        self.assertNotIn(".amsg-meta .act:hover,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .bub :not(pre) > code,", CSS)
        self.assertIn("--text: var(--theme-text); --dim: var(--theme-dim); --dim2: var(--theme-dim2); --accent-text: var(--theme-accent-text); text-shadow: none;", CSS)
        self.assertIn("color: var(--theme-text); }", CSS)
        # 代码块底色仍是不透明的 --code-bg、文字仍用自己的 --code-text
        self.assertIn("background: var(--code-bg); color: var(--code-text);", CSS)

    def test_adaptive_text_uses_faint_glyph_outline_not_background_chips(self):
        render = read("render-msg.js")
        skins = read("skins.js")
        # 色块方案已撤回：不再包 span、不再有 ink-chip/底色块样式；改用字周围多向 text-shadow 轮廓。
        self.assertNotIn("decorateInkChips", render)
        self.assertNotIn("ink-chip", render)
        self.assertNotIn("decorateInkChips", skins)
        self.assertNotIn("--ink-chip-bg", CSS)
        self.assertNotIn(".ink-chip", CSS)
        self.assertNotIn(".chat .stream-chunk { background", CSS)
        # 深底浅字 → 字周围淡暗轮廓+柔光；浅底深字 → 字周围淡亮轮廓+柔光（8 方向 1px，低不透明度）
        self.assertIn("text-shadow: 0 0 1px rgba(0,0,0,.55), 0 0 3px rgba(0,0,0,.26), 1px 0 0 rgba(0,0,0,.3), -1px 0 0 rgba(0,0,0,.3), 0 1px 0 rgba(0,0,0,.3), 0 -1px 0 rgba(0,0,0,.3), 1px 1px 0 rgba(0,0,0,.13), -1px -1px 0 rgba(0,0,0,.13), 1px -1px 0 rgba(0,0,0,.13), -1px 1px 0 rgba(0,0,0,.13);", CSS)
        self.assertIn("text-shadow: 0 0 1px rgba(255,255,255,.6), 0 0 3px rgba(255,255,255,.3), 1px 0 0 rgba(255,255,255,.32), -1px 0 0 rgba(255,255,255,.32), 0 1px 0 rgba(255,255,255,.32), 0 -1px 0 rgba(255,255,255,.32), 1px 1px 0 rgba(255,255,255,.14), -1px -1px 0 rgba(255,255,255,.14), 1px -1px 0 rgba(255,255,255,.14), -1px 1px 0 rgba(255,255,255,.14);", CSS)
        # 不透明岛仍复位主题字色并去掉轮廓
        self.assertIn("--accent-text: var(--theme-accent-text); text-shadow: none; }", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-light .chat .file-pill,", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-dark .chat .file-pill,", CSS)
        self.assertIn(".bub .stream-raw .stream-chunk {", CSS)
        # 流式代码仍不必修改（轮廓是继承的 text-shadow；agent-render 因 ask_user 接线、
        # prompt.progress 映射与启动锁/失败恢复；v2 事件映射已拆到 agent-events-v2.js）
        renderer = read("agent-render.js")
        self.assertNotIn("decorateInkChips", renderer)
        self.assertLess(len(renderer.encode("utf-8")), 24_000)

    def test_text_outline_setting_toggle_default_off(self):
        core = read("core.js")
        self.assertIn("textOutline: false", core)
        self.assertNotIn("textOutline: true", core)
        settings_ui = settings_src()
        self.assertIn('id="sTextOutline"', settings_ui)
        self.assertIn('data-i18n="背景图文字加淡轮廓"', settings_ui)
        self.assertIn('data-i18n-title="关闭后仍按背景明暗自动切换黑/白字"', settings_ui)
        self.assertIn('textOutline: $("sTextOutline").checked,', settings_ui)
        self.assertIn("s.textOutline = draft.textOutline;", settings_ui)
        self.assertIn('$("sTextOutline").checked = s.textOutline === true;', read("settings.js"))
        render = read("render-msg.js")
        self.assertIn('app.classList.toggle("no-text-outline", !(state && state.settings && state.settings.textOutline === true));', render)
        self.assertIn("#app.has-model-bg:not(.no-text-outline).bg-ink-light .chat { text-shadow:", CSS)
        self.assertIn("#app.has-model-bg:not(.no-text-outline).bg-ink-dark .chat { text-shadow:", CSS)
        # 关掉轮廓只移除 text-shadow；字色自适应仍照常保留（不含 text-shadow 的变量规则仍在）
        self.assertIn("#app.has-model-bg.bg-ink-light .chat { --text: #f7f9fc; --dim: rgba(247,249,252,.82); --dim2: rgba(247,249,252,.66); --accent-text: var(--accent-text-on-dark); --red: #f85149; --amber: #d29922; --green: #3fb950; color: var(--text); }", CSS)
        self.assertIn("#app.has-model-bg.bg-ink-dark .chat { --text: #0f1115; --dim: rgba(15,17,21,.78); --dim2: rgba(15,17,21,.58); --accent-text: var(--accent-text-on-light); --red: #b42318; --amber: #8a5a00; --green: #1a7f37; color: var(--text); }", CSS)
        self.assertIn('"背景图文字加淡轮廓": "Add a faint outline to chat text over the background image"', read("i18n.js"))
        self.assertIn('"关闭后仍按背景明暗自动切换黑/白字": "When off, text still switches between dark and light with the background"', read("i18n.js"))

    def test_settings_rowline_spacing_keeps_llama_path_actions_apart(self):
        # 设置→llama.cpp 可执行文件：输入行和下面的「保存路径 / 保存并重启」要分开一点，
        # 否则下方按钮会贴到输入框的焦点描边上；水平也留 10px。
        self.assertIn(".fld .rowline{display:flex;gap:10px}", CSS)
        self.assertIn(".fld .rowline + .rowline{margin-top:10px}", CSS)
        self.assertIn('id="sSaveLlama"', settings_src())
        self.assertIn('id="sSaveRestartLlama"', settings_src())

    def test_settings_checkboxes_render_as_toggle_switches(self):
        ui = settings_src()
        self.assertIn('setMask.id = "settingsMask";', ui)
        for cid in ("sSysOverride", "sShowSpaces", "sTextOutline", "sStream"):
            self.assertIn('id="%s"' % cid, ui)
        # 原生 checkbox 保留（checked/键盘/保存逻辑不变），只用 appearance:none 画成拨动开关。
        self.assertIn('#settingsMask label.dlg-tip { cursor: pointer; }', CSS)
        self.assertIn('#settingsMask input[type="checkbox"] { -webkit-appearance: none; appearance: none; position: relative; flex: 0 0 38px; width: 38px; height: 22px;', CSS)
        self.assertIn('border-radius: 999px; background: var(--sunken); cursor: pointer;', CSS)
        self.assertIn('#settingsMask input[type="checkbox"]::after { content: ""; position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 50%;', CSS)
        self.assertIn('#settingsMask input[type="checkbox"]:checked { border-color: var(--accent); background: var(--accent); }', CSS)
        self.assertIn('#settingsMask input[type="checkbox"]:checked::after { transform: translateX(16px); background: var(--accent-fg); }', CSS)
        self.assertIn('#settingsMask input[type="checkbox"]:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }', CSS)

    def test_tables_fill_their_scroll_border(self):
        markdown = read("markdown.js")
        self.assertIn('class="table-scroll"><table>', markdown)
        self.assertIn("</table></div>", markdown)
        self.assertIn(".bub .table-scroll { width: 100%;", CSS)
        self.assertIn(".bub .table-scroll table { display: table; width: 100%;", CSS)

    def test_table_dividers_use_the_theme_accent_instead_of_faint_lines(self):
        self.assertIn(".bub .table-scroll { width: 100%; margin: 8px 0; border: 1px solid var(--accent);", CSS)
        self.assertIn(".bub table { border-collapse: collapse; border: 1px solid var(--accent);", CSS)
        self.assertIn(".bub table th, .bub table td { padding: 8px 11px; border: 0; border-bottom: 1px solid var(--accent);",
                      CSS)
        self.assertNotIn(".bub table th, .bub table td { padding: 8px 11px; border: 0; border-bottom: 1px solid var(--line);",
                         CSS)
        self.assertNotIn(".bub .table-scroll { width: 100%; margin: 8px 0; border: 1px solid var(--line);", CSS)

    def test_message_and_composer_token_refresh_present(self):
        self.assertIn("border-radius: 17px 17px 6px 17px", CSS)
        self.assertIn(".composer .inner {", CSS)
        self.assertIn("box-shadow: 0 10px 38px var(--accent-soft)", CSS)
        self.assertIn(".bub details.think {", CSS)
        self.assertIn("background: var(--panel2)", CSS)
        self.assertIn('class="composer-foot"', HTML)
        # 底部重复的快捷键提示已删除；占位符仍保留同一句提示。
        self.assertNotIn("kbd-hint", HTML)
        self.assertNotIn("Enter 换行 · Ctrl+Enter 发送", HTML)

    def test_composer_chrome_is_not_selectable_but_real_draft_is(self):
        self.assertIn(".composer .inner, .composer .inner * { -webkit-user-select: none; user-select: none; }", CSS)
        self.assertIn(".composer textarea#input:not(:placeholder-shown)", CSS)
        self.assertIn("-webkit-user-select: text; user-select: text;", CSS)

    def test_composer_controls_are_rearranged(self):
        self.assertIn('id="maxtokInfo" class="maxtok-pill maxtok-info" type="button" aria-expanded="false" aria-controls="maxtokMenu"', HTML)
        self.assertIn('id="maxtokMenu" class="maxtok-menu"', HTML)
        self.assertIn('id="maxTokEdit" type="number" min="16" max="131072" step="1"', HTML)
        self.assertIn('id="maxTokChips"', HTML)
        self.assertIn("MAXTOK_STEPS", read("settings.js"))
        self.assertIn("131072", read("settings.js"))
        self.assertIn('id="maxTokSave"', HTML)
        self.assertIn(".maxtok-menu { position: absolute; bottom: calc(100% + 12px);", CSS)
        self.assertIn(".composer .inner input", CSS)
        top = HTML[HTML.index('<div class="top">'):HTML.index('<div class="chat">')]
        tools = HTML[HTML.index('<div class="composer-tools">'):HTML.index('<div class="meta">')]
        self.assertNotIn('id="btnPerm"', top)
        self.assertIn('id="btnPerm"', tools)
        self.assertNotIn('id="btnCode"', HTML)
        self.assertNotIn("wrapAsCode", read("events-input.js"))
        self.assertIn("function openMaxTokMenu()", read("settings.js"))
        self.assertIn("async function saveMaxTokens()", read("settings.js"))
        self.assertNotIn("await dialog({", read("settings.js"))
        self.assertIn('apiPost("/api/model/request-params", { model: entry.role, max_tokens: n })', read("settings.js"))
        self.assertIn("window.cfgMaxTok[String(entry.id)] = Number((r && r.max_tokens) || n);", read("settings.js"))
        self.assertIn("window.editMaxTokens = editMaxTokens;", read("settings.js"))
        self.assertIn("initMaxTokButton", read("init.js"))
        self.assertIn('$("maxTokEdit")', read("settings.js"))
        self.assertIn("window.openMaxTokMenu = openMaxTokMenu;", read("settings.js"))
        self.assertIn("function closeMaxTokMenu(restoreFocus)", read("settings.js"))
        self.assertIn("menu.hidden = false;", read("settings.js"))
        self.assertIn('if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;', read("init.js"))
        self.assertIn('e.target.closest("#maxtokMenu")', read("init.js"))
        self.assertIn("window.closeMaxTokMenu();", read("init.js"))
        self.assertIn(".maxtok-pill { display: inline-flex;", CSS)
        self.assertIn("max-width: 260px; padding: 0 13px; font-size: 11px; line-height: 1;", CSS)
        self.assertIn("#btnSum { display: inline-flex; align-items: center; justify-content: center; height: 26px;", CSS)
        self.assertIn("border: 1px solid var(--line); border-radius: 999px; background: var(--field);", CSS)

    def test_enter_behavior_is_unchanged(self):
        self.assertIn('placeholder="发消息…（Enter 换行，Ctrl+Enter 发送）"', HTML)
        events = read("events-input.js")
        self.assertIn('e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.shiftKey', events)

    def test_code_block_palette_follows_skin_tokens(self):
        skins = read("skins.js")
        self.assertIn("function codePalette(light)", skins)
        for token in ('"--code-bg"', '"--code-text"', '"--tok-kw"', '"--tok-str"'):
            self.assertIn(token, skins)
        self.assertIn(".bub .code-wrap pre {", CSS)
        self.assertIn("background: var(--code-bg)", CSS)
        self.assertIn("color: var(--tok-kw)", CSS)
        self.assertNotIn("background:#1e1e1e", CSS.split("v0.3.1 P0")[1])


class PickerConsistencyTest(unittest.TestCase):
    def test_app_folder_picker_has_shared_visual_class_and_svg_rows(self):
        src = read("dialogs.js")
        self.assertIn("className = \"\"", src)
        self.assertIn('className: "picker-dlg"', src)
        self.assertIn('class="ico" aria-hidden="true"><svg', src)
        self.assertIn(".dlg.picker-dlg", CSS)
        self.assertIn(".pick-list {", CSS)


if __name__ == "__main__":
    unittest.main()
