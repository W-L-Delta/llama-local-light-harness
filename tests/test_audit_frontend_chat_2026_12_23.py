# -*- coding: utf-8 -*-
"""2026-12-23 聊天前端审计修复的静态/接线守卫（行为细测见 tests/js/audit_chat*_2026_12_23.test.cjs）。

- FE-02 首个事件前失败恢复（preStartFail/草稿/附件/返回 false）与失败收尾主动对账；
- FE-03 页面可见时无条件低频轮询 + 列表未变不重建侧栏 + focus 对账；
- FE-06 mdCached 键含 showSpaces；FE-11 approval 跟随会话 + renderAll 接线；
- FE-14 拖柄/轮次条语言监听 + 设置打开时动态提示重译（不写输入值）；
- FE-16 设置弹窗焦点管理（aria-labelledby / tabindex / Tab 陷阱 / 关闭还原）；
- FE-17 ask 卡片挂 #thread（不改回塞气泡）；FE-18 sReset 清 llamaDirty/#sLlamaExe；
- FE-21 发送启动锁 + registerStream 不覆盖同 key；SEC-03 审批弹窗 reason/risks 展示；
- FE-15 外观即时预览层（选色/背景上传/清除不写 state.settings，关闭还原，保存才提交）；
- FE-20 后台会话回合结束把目标会话队列标 paused 并持久化（切回显示已暂停、不自动发）；
- §6 低风险观察项：删 s.skin 无效赋值、宽度拖柄 aria 范围、抽屉 inert、lightbox 对话框语义；
- FE-08 两个 strip_comments 已改成字符串感知（含 accept="image/*" 自测）。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
JS_TESTS = ROOT / "tests" / "js"

try:  # `-m unittest tests.x` 与 `discover -s tests` 两种入口都可用
    from tests.test_chat_i18n_hardcoded import strip_comments as i18n_strip_comments
    from tests.test_frontend_refs import strip_comments as refs_strip_comments
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from test_chat_i18n_hardcoded import strip_comments as i18n_strip_comments
    from test_frontend_refs import strip_comments as refs_strip_comments


def read(name):
    return (CHAT / name).read_text(encoding="utf-8")


def block(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


class Fe02PreStartFailureTest(unittest.TestCase):
    def setUp(self):
        self.ar = read("agent-render.js")

    def test_tracks_started_and_restores_prestart_failure(self):
        self.assertIn("let startedSeen = false;", self.ar)
        self.assertIn("startedSeen = true;", self.ar)
        self.assertIn("const preStartFail = finishReason === \"error\" && !startedSeen;", self.ar)
        # 输入、草稿、待发附件都还回；已重新输入的内容不覆盖
        self.assertIn("convRef.draft = text;", self.ar)
        self.assertIn("if (atts.length && !(window.pendingAtts && window.pendingAtts.length)) {", self.ar)
        self.assertIn("input.value = text;", self.ar)
        self.assertIn("window.pendingAtts = atts.slice();", self.ar)
        # 启动失败返回 false（queueStartNext 才会 queueRestoreFront + 暂停）；rolled_back 仍返回 true
        self.assertIn("return !preStartFail;", self.ar)

    def test_failure_triggers_runs_reconcile(self):
        self.assertIn('if (!attached && finishReason === "error" && typeof window.syncAgentRuns === "function") {', self.ar)
        self.assertIn("window.syncAgentRuns({ force: true });", self.ar)

    def test_queue_module_restores_on_false(self):
        queue = read("queue.js")
        self.assertIn("queueRestoreFront(convId, item);", queue)
        self.assertIn("queueSetPaused(true, convId);", queue)


class Fe03RunsDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.runs = read("agent-runs.js")

    def test_visible_idle_poll_is_unconditional(self):
        self.assertIn("const RUNS_IDLE_POLL_MS = 4000;", self.runs)
        self.assertIn("if (runsRemote.size || runsAttaching.size) return;", self.runs)
        self.assertIn('if (document.visibilityState === "hidden") return;', self.runs)
        # 空闲轮询不依赖 runsRemote.size；focus 也主动对账
        self.assertIn('window.addEventListener("focus", () => {\n    void syncAgentRuns({ force: true });', self.runs)

    def test_render_only_when_runs_changed(self):
        self.assertIn("let gone = false, changed = false;", self.runs)
        self.assertIn("} else if (changed && typeof window.renderConvs === \"function\") {", self.runs)


class Fe06MdCacheKeyTest(unittest.TestCase):
    def test_md_cached_key_includes_show_spaces(self):
        msg = read("render-msg.js")
        self.assertIn('const key = (state && state.settings && state.settings.showSpaces === false ? "0" : "1") + "|" + src;', msg)
        self.assertIn("window.mdCached = mdCached;", msg)


class Fe11ApprovalFollowsConvTest(unittest.TestCase):
    def setUp(self):
        self.policy = read("tools-policy.js")
        self.render = read("render.js")

    def test_approval_state_records_and_checks_conv(self):
        self.assertIn('let approvalState = { conv: "", grants: [], asked: [] };', self.policy)
        self.assertIn('if (String((conv() && conv().id) || "") !== id) return approvalState;', self.policy)
        self.assertIn('if (approvalState.conv && cur && String(approvalState.conv) !== cur) return [];', self.policy)
        self.assertIn("async function refreshApproval()", self.policy)
        self.assertIn("window.refreshApproval = refreshApproval;", self.policy)

    def test_render_all_refreshes_approval(self):
        self.assertIn('if (typeof window.refreshApproval === "function") void window.refreshApproval();', self.render)
        # 既有草稿保护不变
        self.assertIn("if (!settingsOpen) fillSettings();", self.render)


class Fe14LanguageLabelsTest(unittest.TestCase):
    def test_handles_and_rail_listen_for_langchange(self):
        width = read("width-controls.js")
        rail = read("turn-rail.js")
        self.assertIn('document.addEventListener("llama-langchange", relabelWidthHandles);', width)
        self.assertIn('document.addEventListener("llama-langchange", relabelTurnRail);', rail)
        self.assertIn("handle.setAttribute(\"aria-label\", label);", width)
        self.assertIn("handle.setAttribute(\"title\", label);", width)
        self.assertIn('railFrame.setAttribute("aria-label", window.I18N.t("轮次选择"));', rail)

    def test_settings_dynamic_hints_retranslate_without_touching_inputs(self):
        settings = read("settings.js")
        fn = block(settings, "function refreshSettingsTexts()", "// ---- 显式导出")
        for needle in ("accentHint", "accentColorHint", "updateDefaultBackgroundUI",
                       "modelPromptHint", "updateToolHint", "sumHint", "refreshMigrateLegacyBtn",
                       "window.refreshLlamaHint"):
            self.assertIn(needle, fn, "refreshSettingsTexts 缺：" + needle)
        self.assertNotIn(".value =", fn, "重译动态提示不能写任何输入值")
        self.assertIn('else if (typeof window.refreshSettingsTexts === "function") window.refreshSettingsTexts();',
                      read("render.js"))


class Fe16DialogFocusTest(unittest.TestCase):
    def test_shared_focus_helpers_in_dialogs(self):
        d = read("dialogs.js")
        for needle in ("function dialogFocusables(", "function trapDialogTab(", "function focusDialog(",
                       "function restoreDialogFocus(",
                       'role="dialog" aria-modal="true" aria-labelledby="${titleId}" tabindex="-1"',
                       "trapDialogTab(mask, e);", "restoreDialogFocus(prevFocus);", "else focusDialog(mask);",
                       "window.dialogFocusables = dialogFocusables;", "window.trapDialogTab = trapDialogTab;",
                       "window.focusDialog = focusDialog;", "window.restoreDialogFocus = restoreDialogFocus;"):
            self.assertIn(needle, d, "dialogs.js 缺：" + needle)
        # 既有行为保留：最上层 Esc、遮罩关闭
        self.assertIn("if (topDialogMask() !== mask) return;", d)
        self.assertIn('mask.addEventListener("mousedown", (e) => { if (e.target === mask) close(null); });', d)

    def test_settings_dialog_focus_wiring(self):
        ev = read("events-settings.js")
        markup = read("settings-markup.js")
        self.assertIn('id="settingsTitle"', markup)
        self.assertIn('class="dlg settings-dlg" tabindex="-1"', markup)
        self.assertIn('setMask.setAttribute("aria-labelledby", "settingsTitle");', ev)
        self.assertIn("trapDialogTab(setMask, e);", ev)
        self.assertIn('if (typeof focusDialog === "function") focusDialog(setMask, "[data-close]");', ev)
        self.assertIn("let setOpener = null;", ev)
        self.assertIn('const back = setOpener || $("openSettings");', ev)
        self.assertIn("restoreDialogFocus(back);", ev)
        # 既有 Esc / 遮罩 / 子对话框行为不变
        self.assertIn("if (otherDialogOpen()) return;", ev)
        self.assertIn("setMask.addEventListener(\"mousedown\", (e) => { if (e.target === setMask) setClose(); });", ev)
        self.assertIn('setMask.querySelector("[data-close]").onclick = setClose;', ev)


class Fe17AskCardThreadTest(unittest.TestCase):
    def test_live_ask_card_is_mounted_on_thread_not_bubble(self):
        ui = read("tools-ui.js")
        self.assertIn("thread.appendChild(built.wrap);", ui)
        self.assertNotIn("bubble.appendChild(built.wrap);", ui)
        self.assertIn('const root = (document.getElementById && document.getElementById("thread")) || bubble;', ui)
        self.assertIn("old.dataset.callId === callId", ui, "重放同一 call_id 不重复挂卡")
        self.assertIn('card.className = "ask-card"', ui)
        self.assertIn('wrap.className = "trace-row ask-row"', ui)


class Fe18ResetLlamaDirtyTest(unittest.TestCase):
    def test_sreset_clears_llama_dirty_and_input(self):
        ev = read("events-settings.js")
        reset = block(ev, '$("sReset").onclick = () => {', "// ---- 显式导出")
        self.assertIn("llamaDirty = false;", reset)
        self.assertIn('const llamaExe = $("sLlamaExe");', reset)
        self.assertIn('if (llamaExe) llamaExe.value = "";', reset)
        self.assertIn("loadLlamaInfo();", reset)
        self.assertLess(reset.index("llamaDirty = false;"), reset.index("save(); syncSkinCfg();"),
                        "必须在 save/renderAll 之前清掉 dirty 与输入")
        # 保存路径仍按 llamaDirty 决定是否写 server_exe（正常输入仍能保存）
        save = block(ev, '$("sSave").onclick = async () => {', '$("sReset").onclick')
        self.assertIn("if (llamaDirty) {", save)
        self.assertIn("await doSaveLlama(false, true);", save)


class Fe15AppearancePreviewTest(unittest.TestCase):
    """FE-15：外观即时预览只进 window.__appearancePreview，关闭还原，保存才写 state/sidecar。"""

    def setUp(self):
        self.ev = read("events.js")
        self.es = read("events-settings.js")
        self.set = read("settings.js")
        self.core = read("core.js")
        self.skins = read("skins.js")
        self.i18n = read("i18n.js")

    def test_accent_handlers_write_preview_not_state(self):
        block1 = block(self.ev, '$("sAccent").addEventListener("input"', '$("sAccentAuto").onclick')
        self.assertIn('setAppearancePreview({ accent: $("sAccent").value || "" });', block1)
        self.assertNotIn("state.settings.accent =", block1)
        self.assertNotIn("s.accent =", block1)
        auto = block(self.ev, '$("sAccentAuto").onclick', '$("sAccentColor").addEventListener')
        self.assertIn('setAppearancePreview({ accent: "" });', auto)
        self.assertNotIn("state.settings.accent =", auto)
        color = block(self.ev, '$("sAccentColor").addEventListener("input"', '$("sAccentColorAuto").onclick')
        self.assertIn('setAppearancePreview({ accentColor: $("sAccentColor").value || "" });', color)
        self.assertNotIn("state.settings.accentColor =", color)
        color_auto = block(self.ev, '$("sAccentColorAuto").onclick', "// ---- 发送 / 停止")
        self.assertIn('setAppearancePreview({ accentColor: "" });', color_auto)
        self.assertNotIn("state.settings.accentColor =", color_auto)

    def test_preview_helpers_and_sync_merge(self):
        self.assertIn("function setAppearancePreview(patch)", self.set)
        self.assertIn("Object.assign(pv, patch || {});", self.set)
        self.assertIn("syncSkinCfg();", self.set)
        self.assertIn("function resetAppearancePreview()", self.set)
        self.assertIn("window.__appearancePreview = null;", self.set)
        self.assertIn("window.setAppearancePreview = setAppearancePreview;", self.set)
        self.assertIn("window.resetAppearancePreview = resetAppearancePreview;", self.set)
        self.assertIn("const pv = window.__appearancePreview || null;", self.core)
        self.assertIn('accent: hasPv("accent") ? pv.accent : (st.accent || "")', self.core)
        self.assertIn('accentColor: hasPv("accentColor") ? pv.accentColor : (st.accentColor || "")', self.core)
        self.assertIn('background: previewBg ? "" : (st.background || "")', self.core)
        # 背景预览期间不暴露旧 rev（避免先闪旧图），skins.tick 用预览 data URL 直接铺图。
        self.assertIn("const appearancePreview = window.__appearancePreview || null;", self.skins)
        self.assertIn("appearancePreview.backgroundDataUrl", self.skins)
        self.assertIn("previewBg || (cfg.background", self.skins)
        self.assertIn("window.__hasModelBackground = !!imageUrl;", self.skins)

    def test_background_upload_and_clear_only_preview(self):
        up = block(self.es, '$("bgImageFile").addEventListener("change"', '$("btnBgImageReset").onclick')
        self.assertIn("setAppearancePreview({ backgroundDataUrl: dataUrl, backgroundCleared: false });", up)
        self.assertIn("updateDefaultBackgroundUI();", up)
        self.assertNotIn("saveDefaultBackground", up, "上传预览阶段不能 POST sidecar")
        self.assertNotIn("state.settings.background =", up, "上传预览不能改 state.settings")
        clear = block(self.es, '$("btnBgImageReset").onclick', "// 纯浏览器里没有外壳工具栏")
        self.assertIn('setAppearancePreview({ backgroundDataUrl: "", backgroundCleared: true });', clear)
        self.assertNotIn("saveDefaultBackground", clear, "清除预览阶段不能 POST sidecar")
        self.assertNotIn("state.settings.background =", clear)
        # 设置弹窗背景预览优先读预览层；提示随预览状态变化
        self.assertIn("bgImg.src = pv.backgroundDataUrl;", self.set)
        self.assertIn('if (pvUpload) bgHint.textContent = I18N.t("已选择背景图（保存后生效）");', self.set)
        self.assertIn('else if (pvClear) bgHint.textContent = I18N.t("已清除背景图（保存后生效）");', self.set)
        self.assertIn('else bgHint.textContent = s.background ? I18N.t("已设置自定义背景") : I18N.t("未设置：使用主题渐变");', self.set)

    def test_close_open_reset_discard_preview(self):
        close = block(self.es, "const setClose = () => {", "// Esc 关闭设置弹窗")
        self.assertIn("resetAppearancePreview();", close)
        self.assertLess(close.index("setMask.style.display"), close.index("resetAppearancePreview();"))
        opened = block(self.es, 'bindActivate($("openSettings"), () => {', "// 旧路径工作区迁入入口")
        self.assertIn("resetAppearancePreview();", opened)
        self.assertLess(opened.index("resetAppearancePreview();"), opened.index("fillSettings();"))
        reset = block(self.es, '$("sReset").onclick = () => {', "// ---- 显式导出")
        self.assertIn("resetAppearancePreview();", reset)
        self.assertLess(reset.index("resetAppearancePreview();"), reset.index("state.settings = Object.assign("))

    def test_save_commits_background_then_settings(self):
        save = block(self.es, '$("sSave").onclick = async () => {', '$("sReset").onclick')
        self.assertIn('const pv = window.__appearancePreview || {};', save)
        self.assertIn("if (pv.backgroundDataUrl || pv.backgroundCleared) {", save)
        self.assertIn('const dataUrl = pv.backgroundDataUrl || "";', save)
        self.assertIn('await saveDefaultBackground({ role: "__default__", clear: true })', save)
        self.assertIn('await saveDefaultBackground({ role: "__default__", background: dataUrl })', save)
        self.assertIn('s.background = bgCleared ? "" : ((j.look && j.look.bg) || "");', save)
        self.assertIn('$("sBgHint").textContent = I18N.t("保存失败：{msg}", { msg });', save)
        self.assertIn('toast(I18N.t("保存失败：{msg}", { msg }));', save)
        # 失败要在写任何 settings 字段 / save() 之前 return
        self.assertLess(save.index("if (pv.backgroundDataUrl || pv.backgroundCleared) {"),
                        save.index("s.system = draft.system;"))
        fail = save[save.index("} catch (e) {"):save.index("s.system = draft.system;")]
        self.assertIn("return;", fail, "背景保存失败要 return，不能继续提交其它设置")
        self.assertIn("save(); syncSkinCfg(); renderAll({ noScroll: true }); connect(); setClose();", save)
        self.assertIn('I18N.t("{done}；{msg}", { done: savedText,', save)
        self.assertIn('msg: I18N.t(bgCleared ? "已清除背景图" : "背景图已更新")', save)
        self.assertNotIn("s.skin = draft.skin;", self.es, "draft 没有 skin 键，这个赋值会把 settings.skin 置 undefined")
        self.assertNotIn("s.skin = draft.skin;", save)

    def test_hints_preview_aware_and_i18n_keys(self):
        fn = block(self.set, "function refreshSettingsTexts()", "// 只刷新全局背景的预览/状态")
        self.assertIn('const pv = window.__appearancePreview || null;', fn)
        self.assertIn('(pv && typeof pv.accent === "string") ? !!pv.accent : !!s.accent', fn)
        self.assertIn('(pv && typeof pv.accentColor === "string") ? !!pv.accentColor : !!s.accentColor', fn)
        for key in ("已选择背景图（保存后生效）", "已清除背景图（保存后生效）"):
            self.assertIn(f'"{key}":', self.i18n, key)


class Fe20BackgroundQueuePauseTest(unittest.TestCase):
    """FE-20：后台回合结束时把目标会话队列标 paused 并持久化（不自动发、消息不丢）。"""

    def test_queue_after_turn_pauses_target_conv_when_not_current(self):
        q = read("queue.js")
        fn = block(q, "function queueAfterTurn(", "function renderQueue()")
        self.assertNotIn("if (!conv() || conv().id !== cid) return;", fn,
                         "切换后不能直接 return：那样队列既不自动发也不显示已暂停")
        off = fn[fn.index("if (!conv() || conv().id !== cid) {"):]
        self.assertIn("queueSetPaused(true, cid);", off)
        self.assertIn("return;", off)
        # queueSetPaused 会 save()（会话元数据随整份 state 落盘）并重绘
        setter = block(q, "function queueSetPaused(on, convId)", "function queueEnqueue")
        self.assertIn("c.queuePaused = !!on;", setter)
        self.assertIn("save();", setter)
        self.assertIn("renderQueue();", setter)
        state = read("state.js")
        self.assertIn("queuePaused: !!c.queuePaused", state)
        self.assertIn("copy.workspaces = (state.workspaces || []).map", state)
        self.assertIn("copy.uiOnly = true;", state)


class Section6ObservationGuardsTest(unittest.TestCase):
    """§6 其它观察里的低风险修复守卫。"""

    def test_width_handle_aria_range_tracks_clamp(self):
        w = read("width-controls.js")
        self.assertIn("const maxWidth = Math.max(CONTENT_MIN, column - CONTENT_EDGE_BUDGET);", w)
        self.assertIn('h.setAttribute("aria-valuemin", String(CONTENT_MIN));', w)
        self.assertIn('h.setAttribute("aria-valuemax", String(Math.round(maxWidth)));', w)
        self.assertIn('h.setAttribute("aria-valuenow", String(Math.round(width)));', w)

    def test_mobile_drawer_inert_when_closed(self):
        init = read("init.js")
        self.assertIn('const menu = $("mobileMenu"), scrim = $("sideScrim"), sidebar = $("sidebar");', init)
        self.assertIn("function syncSidebarA11y(open)", init)
        self.assertIn('sidebar.setAttribute("inert", "");', init)
        self.assertIn('sidebar.setAttribute("aria-hidden", "true");', init)
        self.assertIn('sidebar.removeAttribute("inert");', init)
        self.assertIn('sidebar.removeAttribute("aria-hidden");', init)
        self.assertIn("syncSidebarA11y(false);", init)
        self.assertIn("syncSidebarA11y(!!open);", init)

    def test_lightbox_dialog_semantics_and_keyboard(self):
        send = read("send.js")
        # dialog 语义由 send.js 在模块加载时补到 #lightbox（不改 chat.html 容器标记）。
        self.assertIn("function initLightboxSemantics()", send)
        self.assertIn('lb.setAttribute("role", "dialog");', send)
        self.assertIn('lb.setAttribute("aria-modal", "true");', send)
        self.assertIn('lb.setAttribute("tabindex", "-1");', send)
        self.assertIn("function closeLightbox()", send)
        self.assertIn('lb.setAttribute("aria-label", I18N.t("图片预览"));', send)
        self.assertIn('if (e.key === "Escape" && lb.classList.contains("show"))', send)
        self.assertIn('attImg.setAttribute("tabindex", "0");', send)
        self.assertIn('attImg.setAttribute("role", "button");', send)
        self.assertIn('attImg.setAttribute("aria-label", I18N.t("查看图片"));', send)
        self.assertIn('if (!isActivateKey(e)) return;', send)
        i18n = read("i18n.js")
        for key in ("图片预览", "查看图片"):
            self.assertIn(f'"{key}":', i18n, key)


class Fe21SendLockTest(unittest.TestCase):
    def test_agent_send_starting_lock_and_register_stream_refusal(self):
        ar = read("agent-render.js")
        core = read("core.js")
        self.assertIn("const sendingConvs = new Set();", ar)
        self.assertIn("if (sendingConvs.has(sendKey)) return false;", ar)
        self.assertIn("sendingConvs.add(sendKey);", ar)
        self.assertIn("sendingConvs.delete(sendKey);", ar)
        self.assertIn("if (streams.has(key)) return null;", core)


class Sec03ApprovalVerdictTest(unittest.TestCase):
    def test_approve_tool_renders_server_reason_and_risks(self):
        ui = read("tools-ui.js")
        for needle in ("const reason = String(v.reason || \"\").trim();",
                       "const risks = Array.isArray(v.risks) ? v.risks.map((x) => String(x || \"\")).filter(Boolean) : [];",
                       "const serverHigh = risks.length > 0 || /越出工作区|越界|超限|强制|上限/.test(reason);",
                       "const risk = v.risk || (serverHigh ? \"high\" : riskOf(name, args));",
                       "const outside = typeof v.outside === \"boolean\" ? v.outside",
                       "const kind = v.toolKind || (KIND_LABEL[v.kind] ? v.kind : \"\") || toolKind(name);",
                       'class="approve-reason"', 'class="approve-risks"', 'class="approve-risk"',
                       "esc(reason)", "risks.map((r) =>", "esc(r)"):
            self.assertIn(needle, ui, "tools-ui.js 缺：" + needle)

    def test_action_is_passed_through_to_approve_tool(self):
        ar = read("agent-render.js")
        self.assertIn("window.approveTool(action.name, action.arguments || {}, action)", ar)
        self.assertNotIn("window.approveTool(action.name, action.arguments || {},\n          { reason: action.reason, risks: action.risks || [] })", ar)
        self.assertIn("reason: data.reason || \"\", risks: data.risks || []", ar)


class Fe08StripCommentsTest(unittest.TestCase):
    def test_both_strip_comments_are_string_aware(self):
        sample = ('const tpl = `<input type="file" accept="image/*">\n'
                  '<span>模板后文中文</span>`;\n'
                  'const t = I18N.t("界面文案"); // 注释里的 I18N.t("注释键")\n'
                  '/* 块注释里的中文 */\n')
        for fn in (i18n_strip_comments, refs_strip_comments):
            out = fn(sample)
            self.assertIn('accept="image/*"', out, "字符串里的 /* 被当成块注释")
            self.assertIn("模板后文中文", out, "模板后文被吞")
            self.assertIn('I18N.t("界面文案")', out)
            self.assertNotIn("注释键", out)
            self.assertNotIn("块注释里的中文", out)
        # 真实拆分模板：settings-markup.js 的初值提示仍能被扫描到（不再被整段跳过）
        self.assertIn("未设置（白）", i18n_strip_comments(read("settings-markup.js")))
        # accept="image/*" 之后的同行 I18N.t 也要留在 refs 扫描结果里
        after = 'const x = `<input accept="image/*">`; I18N.t("同行词条");\n'
        self.assertIn('I18N.t("同行词条")', refs_strip_comments(after))


class AuditChatNodeBehaviorTest(unittest.TestCase):
    """把新增的 Node 行为测试接进 unittest（node 不在时跳过，与既有 JS 测试同口径）。"""

    def test_new_audit_chat_node_tests(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过聊天前端行为测试")
        for name in ("audit_chat_2026_12_23.test.cjs", "audit_chat_ui_2026_12_23.test.cjs",
                     "audit_appearance_preview_2026_12_23.test.cjs",
                     "lightbox_a11y_2026_12_23.test.cjs"):
            script = JS_TESTS / name
            self.assertTrue(script.exists(), "缺少行为测试：" + name)
            proc = subprocess.run([node, str(script)], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=180)
            self.assertEqual(proc.returncode, 0, f"{name} 失败：\n{proc.stdout}\n{proc.stderr}")
            self.assertIn("全部通过", proc.stdout, name)


if __name__ == "__main__":
    unittest.main()
