# -*- coding: utf-8 -*-
"""UI 回归守卫：四个「看得见」的坑，各留一条静态断言，避免改回去。

1. 清单胶囊白字白底：--accent-text 必须按**主题**深浅算，不能按强调色亮度 +55
   （浅色强调色 +55 会被裁成纯白，浅色主题上就看不见了）。
2. 输入区按键不对齐：maxtok 提示必须在下面 .meta 行，不能塞在 .inputcol 里把行撑高。
3. 浮出的控制台标题栏不跟主题：控制台页必须把 theme 消息发给外壳。
4. 切英文后原生菜单仍旧中文：语言切换必须通知外壳。
"""
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source, console_css, render_card_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source, console_css, render_card_source

ROOT = Path(__file__).resolve().parents[1]
from _chat_assets import loaded_urls
SKINS = (ROOT / "web" / "assets" / "chat" / "skins.js").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
CHAT_CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
CONSOLE_THEME = (ROOT / "panel" / "assets" / "ui" / "theme.js").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "assets" / "i18n.js").read_text(encoding="utf-8")
# 外壳源码已按类拆成多个 .cs 文件（Program/Dwm/WindowMemory/MainForm/ConsoleForm/DarkMenuRenderer），
# 断言按「整个外壳源码」拼接后检查，语义不变。
SHELL_SRC = ROOT / "chat-app" / "src"
PROGRAM = "\n".join(p.read_text(encoding="utf-8-sig") for p in sorted(SHELL_SRC.glob("*.cs")))


class AccentTextTest(unittest.TestCase):
    def test_accent_text_uses_theme_lightness(self):
        self.assertIn("function accentTextFor(", SKINS)
        self.assertIn('vars["--accent-text"] = accentTextFor(hex, themeIsLight);', SKINS)
        self.assertIn("applyAccent(vars, accentColor, themeIsLight)", SKINS)

    def test_no_white_clamping_for_accent_text(self):
        # 旧写法：浅色强调色 +55 → 裁到 #ffffff → 白底白字
        self.assertNotIn('"--accent-text": light ? shade(accent, -42) : shade(accent, 55)', SKINS)
        self.assertNotIn('vars["--accent-text"] = light ? shade(hex, -42) : shade(hex, 55);', SKINS)

    def test_accent_text_helper_guards_near_white(self):
        block = SKINS[SKINS.index("function accentTextFor("):]
        block = block[:block.index("\n  }") + 4]
        self.assertIn("relLum(", block, "深色主题下要把过亮的颜色压回来")


class ComposerLayoutTest(unittest.TestCase):
    def test_maxtok_is_not_inside_inputrow(self):
        row = CHAT_HTML[CHAT_HTML.index('class="inputrow"'):]
        row = row[:row.index('class="meta"')]
        self.assertNotIn("maxtokInfo", row, "maxtok 提示会撑高 .inputrow，导致按钮不对齐")

    def test_maxtok_is_in_meta_row(self):
        meta = CHAT_HTML[CHAT_HTML.index('class="meta"'):]
        meta = meta[:meta.index("</div>", meta.index("btnSum"))]
        self.assertIn("maxtokInfo", meta)

    def test_inputrow_centers_children(self):
        self.assertIn(".inputrow{display:flex;gap:8px;align-items:center}", CHAT_CSS)


class ConsoleTitleBarTest(unittest.TestCase):
    def test_console_page_posts_theme(self):
        self.assertIn("function postTheme(", CONSOLE_THEME)
        self.assertGreaterEqual(CONSOLE_THEME.count("postTheme("), 2, "apply 和 reset 都要发")

    def test_shell_routes_messages_by_type(self):
        # W4-27/B-14：聊天页与控制台都改为解析 JSON 的 type 字段（不再用 IndexOf 猜）
        self.assertIn("internal static string MsgType(", PROGRAM)
        self.assertEqual(PROGRAM.count("string kind = Program.MsgType(raw);"), 3,
                         "聊天页、内嵌控制台与浮出控制台都要按 type 分发")
        self.assertIn('if (kind == "theme")', PROGRAM)
        self.assertIn('if (kind == "open-console")', PROGRAM)
        self.assertIn('if (kind == "open-chat")', PROGRAM)
        self.assertIn("Dwm.ApplyColors", PROGRAM)
        self.assertIn("ApplyMenuTheme", PROGRAM)


class DefaultAppearanceTest(unittest.TestCase):
    """新账户未设置时的默认外观：白色主题 + 蓝色强调色（v0.2.4 起）。"""

    def test_chat_defaults_are_white_and_blue(self):
        core = (ROOT / "web" / "assets" / "chat" / "core.js").read_text(encoding="utf-8")
        self.assertIn('const DEFAULT_THEME = "#ffffff";', core)
        self.assertIn('const DEFAULT_ACCENT = "#4d6aff";', core)
        skins = (ROOT / "web" / "assets" / "chat" / "skins.js").read_text(encoding="utf-8")
        self.assertIn('(poolOn ? "" : custom.theme) || cfg.accent || window.DEFAULT_THEME', skins)
        self.assertIn('(poolOn ? "" : custom.accent) || cfg.accentColor || window.DEFAULT_ACCENT', skins)

    def test_console_defaults_are_white_and_blue(self):
        theme = (ROOT / "panel" / "assets" / "ui" / "theme.js").read_text(encoding="utf-8")
        self.assertIn('const DEFAULT_THEME = "#ffffff";', theme)
        self.assertIn('const DEFAULT_ACCENT = "#4d6aff";', theme)
        self.assertIn("norm(themeHex) || norm(DEFAULT_THEME)", theme)

    def test_settings_labels_no_longer_say_black(self):
        html = (ROOT / "web" / "assets" / "chat" / "settings-markup.js").read_text(encoding="utf-8")
        self.assertNotIn("恢复默认（黑）", html)
        self.assertNotIn("跟随主题色", html)
        self.assertIn("恢复默认（白）", html)
        self.assertIn("默认蓝色", html)


class ShellLangTest(unittest.TestCase):
    def test_i18n_notifies_shell(self):
        self.assertIn('type: "lang"', I18N)

    def test_shell_has_apply_lang(self):
        self.assertIn("internal void ApplyLang(bool en)", PROGRAM)
        self.assertIn('if (kind == "lang")', PROGRAM, "语言切换也要按 type == lang 分发，不能嗅探字面量")
        self.assertIn("ReadLangEn()", PROGRAM)


class ThemeBootTest(unittest.TestCase):
    """刷新 / 重启不该先闪一下黑色：首屏配色必须同步来自缓存。"""

    def test_boot_script_runs_in_head(self):
        head = CHAT_HTML.split("</head>")[0]
        self.assertIn('<script src="/assets/chat/theme-boot.js"></script>', head)

    def test_boot_reads_cached_palette(self):
        boot = (ROOT / "web/assets/chat/theme-boot.js").read_text(encoding="utf-8")
        self.assertIn('localStorage.getItem("llama-palette")', boot)

    def test_skins_saves_palette_cache(self):
        self.assertIn('localStorage.setItem("llama-palette"', SKINS)

    def test_root_defaults_are_light(self):
        # 兜底色必须是白/蓝默认值，不能再退回旧的深色主题（否则首屏就是黑的）
        self.assertIn("--bg:#ffffff", CHAT_CSS)
        self.assertNotIn("--bg:#0b0e14", CHAT_CSS)

    def test_shell_remembers_theme(self):
        self.assertIn("ReadTheme()", PROGRAM)
        self.assertIn("RememberTheme(", PROGRAM)
        self.assertIn("theme.txt", PROGRAM)


class GradientDirectionTest(unittest.TestCase):
    """渐变统一为「从上到下逐渐变浅」：左右/上下混用过好几次，钉住方向免得再漂。"""

    def test_chat_bubbles_are_vertical(self):
        self.assertIn("linear-gradient(180deg, var(--accent-soft), var(--accent-faint))", CHAT_CSS)
        self.assertNotIn("linear-gradient(90deg, var(--accent-soft)", CHAT_CSS)

    def test_console_bubbles_are_vertical(self):
        css = console_css()
        self.assertIn("linear-gradient(180deg, var(--accent-soft), var(--accent-faint))", css)
        self.assertNotIn("linear-gradient(90deg, var(--accent-soft)", css)

    def test_shell_menu_is_vertical(self):
        renderer = (SHELL_SRC / "DarkMenuRenderer.cs").read_text(encoding="utf-8")
        self.assertIn("start, end, 90f", renderer)


class ConvTitleTest(unittest.TestCase):
    """会话标题：短名字居中、长名字左对齐、悬停滚动；图标可随时换成图片。"""

    def test_markup_has_centered_inner_span(self):
        js = (ROOT / "web/assets/chat/render-sidebar.js").read_text(encoding="utf-8")
        self.assertIn('<span class="t"><span class="tt">', js)
        self.assertIn("function fitConvTitles(", js)

    def test_icon_is_a_swap_point(self):
        js = (ROOT / "web/assets/chat/render-sidebar.js").read_text(encoding="utf-8")
        self.assertIn("const WS_ICON =", js)

    def test_css_centers_and_scrolls(self):
        self.assertIn("justify-content:center", CHAT_CSS)
        self.assertIn(".conv .t.long{justify-content:flex-start", CHAT_CSS)
        self.assertIn("@keyframes conv-marquee", CHAT_CSS)

    def test_center_leaves_room_for_actions(self):
        # 居中要扣掉右边 ✎/× 的位置，否则名字会贴到按钮下面
        self.assertIn("white-space:nowrap;margin-right:34px}", CHAT_CSS)


class ComposerFocusTest(unittest.TestCase):
    """发送后输入框要能继续打字：不能再被 disabled，收尾时焦点交还输入框。"""

    def test_input_not_disabled_while_busy(self):
        send = (ROOT / "web/assets/chat/send.js").read_text(encoding="utf-8")
        self.assertNotIn('$("input").disabled = on', send)
        self.assertIn('$("input").focus();', send)

    def test_typed_text_during_wait_is_kept(self):
        # 阶段 4：这一轮由 agent-render 负责，逻辑不变：只有输入框还是原话才清空
        render = (ROOT / "web/assets/chat/agent-render.js").read_text(encoding="utf-8")
        self.assertIn("const untouched = input && input.value.trim() === text;", render)
        self.assertIn("input.focus();", render)


class QueueTest(unittest.TestCase):
    """提前布置任务：忙碌时排队、本轮结束自动发下一条、停止暂停。"""

    def test_dock_and_script_present(self):
        self.assertIn('id="queueDock"', CHAT_HTML)
        self.assertIn("/assets/chat/queue.js", loaded_urls())

    def test_busy_send_enqueues(self):
        events = (ROOT / "web/assets/chat/events.js").read_text(encoding="utf-8")
        self.assertIn("queueEnqueue(text)", events)
        self.assertIn("排队暂不支持附件", events)

    def test_send_accepts_queue_payload(self):
        # 阶段 4：队列入口与收尾钩子都在 agent-render（send 只是委托）
        render = (ROOT / "web/assets/chat/agent-render.js").read_text(encoding="utf-8")
        self.assertIn("fromQueue", render)
        # P2-16：收尾钩子必须带「这一轮所属会话 id」和 abort/failed 标记
        self.assertIn("queueAfterTurn(finishReason === \"abort\", convRef.id,", render)

    def test_backend_persists_queue(self):
        sess = (ROOT / "panel/core/panelsess.py").read_text(encoding="utf-8")
        keys = sess.split("_META_KEYS = (", 1)[1].split(")", 1)[0]
        self.assertIn('"queue"', keys)
        self.assertIn('"toolsSig"', keys)

    def test_queue_module_conventions(self):
        js = (ROOT / "web/assets/chat/queue.js").read_text(encoding="utf-8")
        self.assertIn("window.queueEnqueue = queueEnqueue;", js)
        self.assertIn("window.renderQueue = renderQueue;", js)


class InterruptedTurnTest(unittest.TestCase):
    """半路停止：落一条 interrupted 占位（含半截回答和思考）、提问上可整轮删除、提问有时间+复制。"""

    def test_stop_saves_partial_and_marks_user(self):
        # 阶段 4：中断落库在服务端（loop 写占位 + sessions 标记提问）
        loop = (ROOT / "panel" / "agent" / "loop.py").read_text(encoding="utf-8")
        finalize = (ROOT / "panel" / "agent" / "loop_finalize.py").read_text(encoding="utf-8")
        self.assertIn("def _abort_message(", finalize)
        self.assertIn("\"interrupted\": True", finalize)
        sessions = (ROOT / "panel" / "agent" / "sessions.py").read_text(encoding="utf-8")
        self.assertIn("def mark_last_user_interrupted(", sessions)

    def test_render_has_user_meta_and_delete(self):
        js = ((ROOT / "web/assets/chat/render-meta.js").read_text(encoding="utf-8") + "\n" +
              (ROOT / "web/assets/chat/render-msg.js").read_text(encoding="utf-8"))  # 底栏在 meta，删除在 msg
        self.assertIn("function appendUserMeta(", js)
        self.assertIn("function deleteInterruptedTurn(", js)
        self.assertIn(".interrupted-mark", CHAT_CSS)
        self.assertIn(".umsg-meta", CHAT_CSS)

    def test_api_marks_interrupted_answer(self):
        js = (ROOT / "web/assets/chat/render-meta.js").read_text(encoding="utf-8")
        self.assertIn("操作者中断了这一轮，上面的回答没有写完", js)

    def test_delete_tooltip_explains_context(self):
        js = (ROOT / "web/assets/chat/render-meta.js").read_text(encoding="utf-8")
        self.assertIn("删除这条提问和未完成的回答，避免污染上下文", js)


class TooltipTest(unittest.TestCase):
    """原生 title 黑框换成主题化胶囊提示：两个页面都要加载，标题要摘下来防黑框。"""

    def test_pages_load_tooltip_script(self):
        self.assertIn("/assets/chat/tooltip.js", loaded_urls())
        ui_html = (ROOT / "panel/ui.html").read_text(encoding="utf-8")
        self.assertIn("/ui-assets/ui/tooltip.js", ui_html)

    def test_style_is_accent_pill(self):
        self.assertIn(".tip{position:fixed", CHAT_CSS)
        self.assertIn("border-radius:999px", CHAT_CSS)
        self.assertIn("linear-gradient(180deg,var(--accent-soft),var(--accent-faint))", CHAT_CSS)
        self.assertIn("border:1px solid var(--accent)", CHAT_CSS)

    def test_title_moves_to_data_tip(self):
        js = (ROOT / "web/assets/chat/tooltip.js").read_text(encoding="utf-8")
        self.assertIn('el.setAttribute("data-tip", title)', js)
        self.assertIn('el.removeAttribute("title")', js)
        self.assertIn('window.hideTooltip = hideTooltip;', js)


class MenuPillAdaptiveTextTest(unittest.TestCase):
    """菜单泡泡保持原来的渐变/描边，但文字颜色要自适应（深色强调色下也看得清）。"""

    def test_text_color_is_adaptive(self):
        renderer = (SHELL_SRC / "DarkMenuRenderer.cs").read_text(encoding="utf-8")
        self.assertIn("private Color TextOn(", renderer)
        self.assertIn("TextOn(Blend(bg, accent, hot ? 0.40 : 0.24))", renderer)

    def test_gradient_stays_original(self):
        renderer = (SHELL_SRC / "DarkMenuRenderer.cs").read_text(encoding="utf-8")
        self.assertIn("Blend(bg, accent, hot ? 0.40 : 0.24)", renderer)
        self.assertIn("Blend(bg, accent, hot ? 0.18 : 0.05)", renderer)


class ConsoleFirstPaintTest(unittest.TestCase):
    """控制台刷新/浮出不能先闪黑：<head> 同步贴缓存 + 兜底白/蓝 + 窗口底色跟主题。"""

    def test_console_boot_script_in_head(self):
        ui = (ROOT / "panel/ui.html").read_text(encoding="utf-8")
        self.assertIn("/ui-assets/ui/theme-boot.js", ui.split("</head>")[0])

    def test_theme_writes_palette_cache(self):
        theme = (ROOT / "panel/assets/ui/theme.js").read_text(encoding="utf-8")
        self.assertIn("llama-console-palette", theme)

    def test_console_root_defaults_are_white(self):
        css = console_css()
        self.assertIn("--bg: #ffffff;", css)
        self.assertNotIn("--bg: #0b0f14;", css)

    def test_console_window_uses_saved_theme(self):
        form = (SHELL_SRC / "ConsoleForm.cs").read_text(encoding="utf-8")
        self.assertIn("Program.ReadTheme()", form)
        self.assertIn("DefaultBackgroundColor = startBg", form)


class ConsoleLookDefaultsTest(unittest.TestCase):
    """模型卡没配外观时，控制台拾色器显示默认白/蓝而不是黑色。"""

    def test_no_black_fallback(self):
        js = (ROOT / "panel/assets/ui/render-look.js").read_text(encoding="utf-8")
        self.assertNotIn('|| "#000000"', js)
        self.assertIn("window.DEFAULT_THEME", js)
        self.assertIn("window.DEFAULT_ACCENT", js)


class PoolForcesDefaultThemeTest(unittest.TestCase):
    """多模型常驻时全局主题/强调色强制用设置默认（模型卡只保留背景）。"""

    def test_skins_ignores_model_look_when_pool_on(self):
        js = (ROOT / "web/assets/chat/skins.js").read_text(encoding="utf-8")
        self.assertIn("const poolOn = !!(window.poolCfg && window.poolCfg.enabled);", js)
        self.assertIn('(poolOn ? "" : custom.theme)', js)
        self.assertIn('(poolOn ? "" : custom.accent)', js)


class ConsoleSectionOrderTest(unittest.TestCase):
    """控制台卡片顺序：命令审计跟在调参参考下面（右栏），运行日志仍是全宽在最后。"""

    def test_diag_remains_last_after_tips_removed(self):
        ui = (ROOT / "panel/ui.html").read_text(encoding="utf-8")
        self.assertNotIn('id="tipsCard"', ui, "调参参考卡按改版要求删除")
        audit = ui.index('id="auditCard"')
        logs = ui.index('id="logsCard"')
        self.assertLess(audit, logs, "命令审计应在运行日志之前")
        self.assertLess(ui.index('id="harnessGroup"'), audit, "诊断全宽底栏应在左右两栏之后")


class NewCardManualPathTest(unittest.TestCase):
    "新建模型卡的手填路径：支持绝对路径、去掉粘贴带来的引号。"

    def test_manual_path_hint_and_quote_strip(self):
        js = render_card_source()
        self.assertIn("支持绝对路径", js)
        self.assertIn("复制为路径", js)


class MtpUiTest(unittest.TestCase):
    """模型卡 UI：草稿头开关/类型/文件/extra_args 必须真的接到 apply 上。"""

    def test_ui_has_controls(self):
        ui = (ROOT / "panel/ui.html").read_text(encoding="utf-8")
        for needle in ('id="mtp"', 'id="mtpModel"', 'id="extraArgs"', 'id="mtpVramHint"',
                       'id="draftType"', 'id="draftTypeHint"'):
            self.assertIn(needle, ui)
        # 主模型下拉过滤 f.mtp（DSpark 草稿头也带 mtp=true）
        self.assertIn("!f.mmproj && !f.mtp", render_card_source())

    def test_apply_sends_fields(self):
        js = actions_source()
        self.assertIn('extra_args: $("#extraArgs").value.trim()', js)
        self.assertIn('mtp: $("#mtp").checked', js)
        self.assertIn('mtp_model: $("#mtpModel").value.trim()', js)
        self.assertIn('draft_type: $("#draftType").value', js)

    def test_form_fills_fields(self):
        js = (ROOT / "panel/assets/ui/render-form.js").read_text(encoding="utf-8")
        for needle in ("mtpEl.checked = !!m.mtp", '$("#mtpVramHint").textContent',
                       'draftTypeEl.value = m.draft_type || "mtp"'):
            self.assertIn(needle, js)


class MmprojMetadataGuardTest(unittest.TestCase):
    """自动配对必须读 GGUF 元数据校验维度，并且同目录优先。"""

    def test_route_checks_dimension_and_dir_priority(self):
        src = "".join(
            (ROOT / "panel/api" / name).read_text(encoding="utf-8")
            for name in ("post_models_cards.py", "post_models_meta.py")
        )
        self.assertIn("投影维度与模型不匹配", src)
        self.assertIn("同目录优先", src)
        self.assertIn("mmproj_dim_ok", src)

    def test_build_models_reports_dim_reason(self):
        src = (ROOT / "panel/modelcards_fields.py").read_text(encoding="utf-8")  # modelcards 薄门面后的实现归属
        self.assertIn("mmproj_dim_ok", src)
        self.assertIn("维度匹配", src)


class AutoMmprojUiTest(unittest.TestCase):
    """视觉投影自动配对：按钮、接口、新建卡手填路径先扫同目录。"""

    def test_button_and_api(self):
        ui = (ROOT / "panel/ui.html").read_text(encoding="utf-8")
        self.assertIn('id="btnAutoMmproj"', ui)
        js = actions_source()
        self.assertIn("/api/model-auto-mmproj", js)

    def test_new_card_scans_typed_dir(self):
        js = render_card_source()
        self.assertIn("scanNearPath", js)
        self.assertIn("/api/models/scan?dir=", js)


class CardModalThemeTest(unittest.TestCase):
    """新建模型卡弹窗必须跟主题走：不能用写死的深色，也不能在浅色主题下变黑块。"""

    def test_modal_has_no_hardcoded_dark_colors(self):
        js = render_card_source()
        for bad in ("#161d27", "#2a3644", "#dbe4ef", "background:rgba(0,0,0,.6)"):
            self.assertNotIn(bad, js, f"弹窗还在用写死的深色：{bad}")

    def test_modal_uses_theme_vars(self):
        css = console_css()
        self.assertIn(".mcard-dlg{", css)
        self.assertIn("background:var(--panel)", css)
        self.assertIn(".mcard-mask{", css)

    def test_inputs_without_type_follow_theme(self):
        css = console_css()
        self.assertIn("input:not([type])", css, "没写 type 的 input 也要吃主题样式")
        self.assertIn("::placeholder", css)

    def test_modal_inputs_have_explicit_type(self):
        js = render_card_source()
        for name in ("nmKey", "nmLabel", "nmPath"):
            self.assertIn('id="%s" type="text"' % name, js)

    def test_modal_uses_class_not_inline_colors(self):
        js = render_card_source()
        self.assertIn('mask.className = "mcard-mask"', js)
        self.assertIn('<div class="mcard-dlg">', js)


class MessageRoutingGuardTest(unittest.TestCase):
    """B-14：聊天 WebView 也走 Program.MsgType / StrField，不用 IndexOf / HexValue 嗅探。"""

    def test_no_indexof_message_sniffing(self):
        for needle in ('IndexOf("\\"open-console\\"")',
                       'IndexOf("\\"lang\\"")',
                       'IndexOf("\\"theme\\"")'):
            self.assertNotIn(needle, PROGRAM, f"外壳仍在用 IndexOf 嗅探消息：{needle}")
        self.assertNotIn("HexValue", PROGRAM, "旧手写 JSON 扫描 HexValue 应已删除")
        self.assertIn("WebMessage.Kind(raw)", PROGRAM)
        self.assertIn("WebMessage.Field(raw, key)", PROGRAM)

    def test_chat_handler_uses_msgtype_and_strfield(self):
        chat = (SHELL_SRC / "MainForm.cs").read_text(encoding="utf-8-sig")
        marker = "chatView.CoreWebView2.WebMessageReceived"
        block = chat[chat.index(marker):chat.index("consoleView.CoreWebView2.WebMessageReceived")]
        self.assertIn("string kind = Program.MsgType(raw);", block)
        self.assertIn('if (kind == "open-console")', block)
        self.assertIn('if (kind == "lang")', block)
        self.assertIn("Program.StrField(raw, \"caption\")", block)
        self.assertIn("Program.StrField(raw, \"accent\")", block)
        self.assertNotIn("IndexOf(", block, "聊天处理器不能再手写 IndexOf 扫描")

    def test_csharp_test_covers_value_containing_open_console(self):
        # 行为级用例在 MiniJsonTests.cs（CI 的 build.ps1 -Test 会编译运行）：
        # type=notice 而 text 含 open-console 时，Kind 必须是 notice，不能误触发切控制台。
        tests = (ROOT / "chat-app" / "tests" / "MiniJsonTests.cs").read_text(encoding="utf-8-sig")
        self.assertIn("WebMessage.Kind", tests)
        self.assertIn('Eq("msg.open-console-in-value"', tests)
        self.assertIn("please click open-console now", tests)
        self.assertIn("\"notice\"", tests)
        self.assertIn("PythonFinder.Find", tests)
        self.assertIn("MiniJson.Bool", tests)


class ConsoleNavRetryTest(unittest.TestCase):
    """B-15：内嵌控制台导航失败重试，consoleLoaded 只在成功后置真。"""

    def test_shared_retry_helper(self):
        program = (SHELL_SRC / "Program.cs").read_text(encoding="utf-8-sig")
        self.assertIn("ConsoleRetryAttempts = 20", program)
        self.assertIn("ConsoleRetryDelayMs = 1500", program)
        self.assertIn("RetryConsoleNavigateAsync", program)
        console = (SHELL_SRC / "ConsoleForm.cs").read_text(encoding="utf-8-sig")
        self.assertIn("Program.RetryConsoleNavigateAsync", console)
        self.assertNotIn("for (int i = 0; i < 20; i++)", console,
                         "浮出控制台应复用公共重试，不再各自写死 20 次循环")

    def test_embedded_console_retries_and_sets_loaded_on_success(self):
        form = (SHELL_SRC / "MainForm.cs").read_text(encoding="utf-8-sig")
        self.assertIn("consoleView.CoreWebView2.NavigationCompleted", form)
        self.assertIn("Program.RetryConsoleNavigateAsync", form)
        start = form.index("private void EnsureConsoleLoaded()")
        end = form.index("\n        }\n", start)
        block = form[start:end]
        self.assertNotIn("consoleLoaded = true", block,
                         "consoleLoaded 只能在 NavigationCompleted 成功后置真")
        self.assertIn("consoleLoading = true", block)
        nav = form[form.index("consoleView.CoreWebView2.NavigationCompleted"):]
        self.assertIn("consoleLoaded = false;", nav)
        self.assertIn("consoleLoaded = recovered;", nav)

    def test_float_console_cancels_embedded_retry(self):
        form = (SHELL_SRC / "MainForm.cs").read_text(encoding="utf-8-sig")
        block = form[form.index("internal void FloatConsole()"):]
        self.assertIn('Navigate("about:blank")', block)
        self.assertIn("consoleNavSeq++", block)
        self.assertIn("consoleLoaded = false", block)
        self.assertIn("consoleLoading = false", block)


class PanelStartupGuardTest(unittest.TestCase):
    """B-16：面板起不来要有界面可见提示；FindPython 覆盖 Store/py -3；Ping 校验 JSON 特征。"""

    def test_ensure_panel_failure_is_surfaced(self):
        main = (SHELL_SRC / "MainForm.cs").read_text(encoding="utf-8-sig")
        self.assertIn("bool panelReady = await Program.EnsurePanelAsync();", main)
        self.assertIn("if (!panelReady)", main)
        self.assertIn("ShowPanelProblem(Program.LastPanelError)", main)
        self.assertIn("MessageBox.Show", main)
        program = (SHELL_SRC / "Program.cs").read_text(encoding="utf-8-sig")
        for needle in ("LastPanelError", "LogShell", "ShellLogPath", "找不到 Python", "被其它程序占用"):
            self.assertIn(needle, program)

    def test_find_python_covers_store_and_py3(self):
        finder = (SHELL_SRC / "PythonFinder.cs").read_text(encoding="utf-8-sig")
        for needle in ("WindowsApps", "pyw.exe", "py.exe", '"-3"', "pythonw.exe", "python3.exe"):
            self.assertIn(needle, finder)
        program = (SHELL_SRC / "Program.cs").read_text(encoding="utf-8-sig")
        self.assertIn("PythonFinder.Find()", program)
        self.assertIn("BuildPanelArgs", program)
        self.assertIn('internal static string FindPythonw()', program)

    def test_ping_checks_json_ok_not_just_200(self):
        program = (SHELL_SRC / "Program.cs").read_text(encoding="utf-8-sig")
        probe = program[program.index("internal static PanelProbeResult ProbePanel"):
                        program.index("internal static bool Ping")]
        self.assertIn('MiniJson.Bool(MiniJson.ParseObject(body), "ok")', probe)
        self.assertIn("PanelProbeResult.Foreign", probe)
        self.assertNotIn("return (int)resp.StatusCode == 200;", probe,
                         "ProbePanel 不能只看 200，必须校验 {\"ok\": true}")
        ping = program[program.index("internal static bool Ping("):]
        ping = ping[:ping.index("internal static string StrField")]
        self.assertIn("PanelProbeResult.Unauthorized", ping, "旧面板 401 仍视为活着（兼容）")
        self.assertIn("IsPanelPing", ping)

    def test_watchdog_logs_failures(self):
        main = (SHELL_SRC / "MainForm.cs").read_text(encoding="utf-8-sig")
        wd = main[main.index("private void StartPanelWatchdog()"):]
        self.assertIn("Program.LogShell", wd)
        self.assertIn("/api/ping 失败", wd)
        self.assertIn("尝试重新拉起", wd)
        self.assertIn("面板已恢复", wd)


class ShellDeadCodeCleanupTest(unittest.TestCase):
    """B-20/§4.1：StateUrl、HexValue、2 参 DarkMenuRenderer、未读 fg、defaultMaximized 清理。"""

    def test_dead_symbols_removed(self):
        program = (SHELL_SRC / "Program.cs").read_text(encoding="utf-8-sig")
        self.assertNotIn("StateUrl", program, "StateUrl 死常量已删（W4-24 验收）")
        self.assertNotIn("HexValue", PROGRAM, "HexValue 旧手写扫描已删（B-14）")
        renderer = (SHELL_SRC / "DarkMenuRenderer.cs").read_text(encoding="utf-8-sig")
        self.assertNotIn("DarkMenuRenderer(Color bg, Color fg)", renderer)
        self.assertNotIn("this.fg = fg", renderer)
        self.assertNotIn("private readonly Color fg;", renderer)
        self.assertIn("public DarkMenuRenderer(Color bg, Color accent)", renderer)
        window = (SHELL_SRC / "WindowMemory.cs").read_text(encoding="utf-8-sig")
        self.assertNotIn("bool defaultMaximized", window)
        self.assertNotIn("!applied && defaultMaximized", window)
        self.assertIn("public static void Restore(Form f, string name)", window)
        main = (SHELL_SRC / "MainForm.cs").read_text(encoding="utf-8-sig")
        self.assertIn('WindowMemory.Restore(this, "window");', main)
        self.assertIn("new DarkMenuRenderer(startBg, startAccent)", main)
        self.assertIn("new DarkMenuRenderer(bg, accent)", main)
        console = (SHELL_SRC / "ConsoleForm.cs").read_text(encoding="utf-8-sig")
        self.assertIn('WindowMemory.Restore(this, "console");', console)

    def test_console_accent_fallback_kept_as_documented_shim(self):
        # W4-28 口径：accent 缺失时回落 border 是旧页面兼容垫片（P2-BRIEF §4.3 有意保留），
        # 不是未清理的死代码；注释已写明，文档按「保留垫片」表述（见 p2-launcher-cs 报告）。
        console = (SHELL_SRC / "ConsoleForm.cs").read_text(encoding="utf-8-sig")
        self.assertIn('if (acc.Length == 0) acc = Program.StrField(raw, "border");', console)
        self.assertIn("兼容垫片", console)


class ShellMenuOrderTest(unittest.TestCase):
    def test_windows_menu_matches_gtk_toolbar_order(self):
        main = (SHELL_SRC / "MainForm.cs").read_text(encoding="utf-8-sig")
        order = [
            main.index("menu.Items.Add(miRefresh)"),
            main.index("menu.Items.Add(miChat)"),
            main.index("menu.Items.Add(miConsole)"),
            main.index("menu.Items.Add(floatItem)"),
        ]
        self.assertEqual(order, sorted(order),
                         "Windows 菜单顺序应与 GTK 工具栏一致：刷新 / 聊天 / 控制台 / 浮出")
        self.assertNotIn("ToolStripSeparator", main)

if __name__ == "__main__":
    unittest.main()
