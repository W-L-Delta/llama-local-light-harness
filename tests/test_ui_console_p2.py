# -*- coding: utf-8 -*-
"""控制台 P2 审计修复守卫（审计 2026-12-06 控制台 P2-1～P2-8）。

八条各有一组静态断言，并有一条行为测试（tests/js/console_dropdown.test.cjs）
在 node 的 vm 里把 dropdown.js 完整跑起来验证键盘 / teardown / 滚动行为：

1. P2-1 自绘下拉键盘：Enter/Space/ArrowDown 打开，方向键/Home/End 移动高亮，
   Enter 选择，Esc/Tab 关闭，aria-expanded / aria-activedescendant / roving tabindex。
2. P2-2 动态 select 泄漏：document 级 click/keydown/scroll 只注册一份；
   移除的 wrapper/弹窗要 teardown（删 body 上的 menu、disconnect 选项 observer）。
3. P2-3 日志自动滚动误关下拉：只在按钮真实位置变化时重定位/关闭；
   #logPre / #jobLog 自身滚动不得关菜单；resize / 页面滚动仍处理。
4. P2-4 切模型卡立即 renderTrust() 并清掉 trustDraft，避免 2.5s 内显示上一张卡。
5. P2-5 语言切换只重绘文案/动态选项，不再用 fillForm() 冲掉未保存参数。
6. P2-6 保存失败回填该控件（摘要 / 联网 / SearXNG / 自定义 API …），不留假值。
7. P2-7 应用并重启失败/无 job 成功路径都要写 jobLog，不能停在「正在写入配置…」。
8. P2-8 草稿头文件 placeholder + #sectHint / #tipsMeta 初始中文补 data-i18n。

另外 node 运行时测试要求本机有 node；没有就跳过（与 test_ui_console_p1 一致）。
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source, console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source, console_en

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "assets" / "ui"
DROPDOWN = UI / "dropdown.js"
ACTIONS = actions_source()
I18N = UI / "i18n.js"
RENDER_FORM = UI / "render-form.js"
RENDER_STATUS = UI / "render-status.js"
TRUST = UI / "trust.js"
I18N_EN = console_en()
UI_CSS = ROOT / "panel" / "assets" / "ui.css"
UI_HTML = ROOT / "panel" / "ui.html"
DROPDOWN_NODE_TEST = ROOT / "tests" / "js" / "console_dropdown.test.cjs"
FORM_NODE_TEST = ROOT / "tests" / "js" / "console_form.test.cjs"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def between(text: str, start: str, end: str, offset: int = 0) -> str:
    """取 [start, end) 之间的一段；start 允许出现多次时用 offset 选第几个。"""
    pos = -1
    for _ in range(offset + 1):
        pos = text.index(start, 0 if pos < 0 else pos + 1)
    return text[pos:text.index(end, pos)]


class DropdownKeyboardTest(unittest.TestCase):
    """P2-1：自绘下拉的键盘 / ARIA 支持。"""

    def setUp(self):
        self.js = read(DROPDOWN)

    def test_aria_wiring(self):
        for needle in ('"aria-expanded"', '"aria-activedescendant"', '"aria-controls"',
                       '"aria-haspopup"'):
            self.assertIn(needle, self.js, "自绘下拉缺 %s" % needle)
        self.assertIn('menu.setAttribute("role", "listbox")', self.js)
        self.assertIn('it.setAttribute("role", "option")', self.js)

    def test_keyboard_keys_handled(self):
        for key in ("Enter", "ArrowDown", "ArrowUp", "Home", "End", "Escape", "Tab"):
            self.assertIn('"%s"' % key, self.js, "键盘处理缺 %s" % key)
        # Space 键（老 WebKit 上是 Spacebar）
        self.assertIn('key === " "', self.js)
        # 打开 / 移动 / 选择 / 关闭四类动作都有
        self.assertIn("function openMenu(", self.js)
        self.assertIn("function close(", self.js)
        self.assertIn("function stepActive(", self.js)
        self.assertIn("function chooseActive(", self.js)

    def test_roving_tabindex(self):
        self.assertIn("it.tabIndex = on ? 0 : -1;", self.js,
                      "roving tabindex：只有激活项可聚焦（0），其余 -1")
        self.assertIn('st.menu.setAttribute("aria-activedescendant", item.id || "")', self.js)

    def test_tab_closes_without_swallowing(self):
        # Tab 在 document 级共享监听里关菜单、焦点回按钮，且不能 preventDefault
        handler = between(self.js, "function onDocKeydown(ev)", "// ---- 滚动 / 缩放")
        self.assertIn('key === "Tab"', handler)
        tab_branch = handler.split('key === "Tab"')[1].split("close(openSel, true)")[0]
        self.assertNotIn("ev.preventDefault();", tab_branch,
                         "Tab 分支不能 preventDefault，否则要按两次")


class DropdownLeakTest(unittest.TestCase):
    """P2-2：共享 document 监听 + 移除节点 teardown，反复开关弹窗不累积。"""

    def setUp(self):
        self.js = read(DROPDOWN)

    def test_document_listeners_registered_once(self):
        self.assertEqual(self.js.count('document.addEventListener("click"'), 1,
                         "document click 监听必须只注册一份（共享）")
        self.assertEqual(self.js.count('document.addEventListener("keydown"'), 1,
                         "document keydown 监听必须只注册一份（共享）")
        self.assertEqual(self.js.count('document.addEventListener("scroll"'), 1,
                         "document scroll 监听必须只注册一份（共享）")
        self.assertEqual(self.js.count('window.addEventListener("resize"'), 1,
                         "window resize 监听必须只注册一份（共享）")

    def test_enhance_does_not_add_document_listeners(self):
        enhance = between(self.js, "function enhance(sel)", "// 键盘选中：和鼠标点击走同一套事件语义")
        self.assertNotIn("document.addEventListener", enhance,
                         "每个 select 都往 document 挂监听正是 P2-2 的泄漏源")

    def test_teardown_disconnects_and_removes_menu(self):
        teardown = between(self.js, "function teardown(sel)", "function teardownAll()")
        self.assertIn("st.mo.disconnect()", teardown, "选项 MutationObserver 没 disconnect")
        self.assertIn("st.menu.parentNode.removeChild(st.menu)", teardown,
                      "挂到 body 的 menu 没删掉，反复开关弹窗会持续增长 DOM")
        self.assertIn("delete sel._tlsel", teardown)
        self.assertIn("delete sel.value", teardown, "value 拦截没撤销，重复 enhance 会叠加 defineProperty")
        self.assertIn("function teardownRemoved(", self.js)
        self.assertIn("removedNodes", self.js, "没从 MutationObserver 的 removedNodes 里清理")
        self.assertIn("sweepDetached()", self.js)

    def test_refresh_all_for_language_switch(self):
        self.assertIn("function refreshAll()", self.js)
        self.assertIn("refreshAll: refreshAll", self.js)


class DropdownScrollTest(unittest.TestCase):
    """P2-3：日志自动滚动不得关闭下拉；按钮真移动才重定位。"""

    def setUp(self):
        self.js = read(DROPDOWN)

    def test_scroll_compares_anchor_rect(self):
        handler = between(self.js, "function onScroll()", "function onResize()")
        self.assertIn("st.anchor", handler, "滚动处理应按打开时记下的按钮矩形比较位置")
        self.assertIn("getBoundingClientRect()", handler)
        self.assertIn("placeMenu(openSel)", handler, "按钮位置变了应重定位菜单")
        self.assertNotIn("closeAll", handler, "滚动不应无条件关闭所有菜单")

    def test_internal_scroll_containers_are_ignored(self):
        # 注释里点明 #logPre / #jobLog：内部容器滚动时按钮矩形不变，不该动菜单
        self.assertIn("#logPre", self.js)
        self.assertIn("#jobLog", self.js)

    def test_resize_still_handled(self):
        self.assertIn("function onResize()", self.js)
        self.assertIn("placeMenu(openSel)", between(self.js, "function onResize()", "// ---- 泄漏清理"))

    def test_scrolled_out_button_closes_menu(self):
        handler = between(self.js, "function onScroll()", "function onResize()")
        self.assertIn("r.bottom < 0", handler)
        self.assertIn("close(openSel, false)", handler)


class CardSwitchTrustTest(unittest.TestCase):
    """P2-4：切模型卡立即 renderTrust() 并清掉 trustDraft。"""

    def test_trust_draft_reset_helper(self):
        trust = read(TRUST)
        self.assertIn("function resetTrustDraft()", trust)
        body = between(trust, "function resetTrustDraft()", "function trustCard()")
        self.assertIn("trustDraft = null;", body)

    def test_card_click_rerenders_trust_immediately(self):
        js = ACTIONS
        handler = between(js, '$("#modelList").addEventListener("click"',
                          '$("#nglRange").addEventListener("input"')
        selected = handler.index("state.selected = card.dataset.role;")
        draft = handler.index("resetTrustDraft()")
        rerender = handler.index("renderTrust()")
        self.assertLess(selected, draft, "必须先切 state.selected，再清草稿")
        self.assertLess(selected, rerender, "必须在 state.selected 之后立即 renderTrust()")
        self.assertGreater(rerender, selected, "renderTrust 依赖 state.selected")

    def test_render_trust_clears_stale_draft(self):
        self.assertIn("if (trustDraft && trustDraft.role !== state.selected) trustDraft = null;",
                      read(TRUST))


class LanguageSwitchTest(unittest.TestCase):
    """P2-5：语言切换只重绘文案，不调 fillForm() 冲掉未保存参数。"""

    def setUp(self):
        self.i18n = read(I18N)
        self.form = read(RENDER_FORM)

    def test_i18n_does_not_call_fill_form(self):
        self.assertNotIn("window.fillForm(", self.i18n,
                         "语言切换不能调 fillForm()：它会按服务端状态重写所有输入，冲掉未保存参数")
        self.assertIn("window.renderFormTextsFromState", self.i18n,
                      "语言切换应只重绘文案")

    def test_i18n_rebuilds_dropdown_labels(self):
        self.assertIn("TLSelect.refreshAll", self.i18n,
                      "data-i18n 只改原生 option 文本；自绘下拉按钮/菜单要重建")

    def test_form_split_values_and_texts(self):
        self.assertIn("function fillFormValues(", self.form)
        self.assertIn("function renderFormTexts(", self.form)
        self.assertIn("function renderFormTextsFromState(", self.form)
        fill = between(self.form, "function fillForm()", "function renderFormTextsFromState()")
        self.assertIn("fillFormValues(ctx.d, ctx.m);", fill)
        self.assertIn("renderFormTexts(ctx.d, ctx.m);", fill)

    def test_texts_do_not_touch_user_values(self):
        texts = between(self.form, "function renderFormTexts(d, m)", "let promptTimer = null;")
        for needle in ('$("#ngl").value =', '$("#ctx").value =', '$("#sTemp").value =',
                       '$("#sModelPrompt").value =', '$("#sModelName").value =',
                       '$("#mtpModel").value =', '$("#extraArgs").value ='):
            self.assertNotIn(needle, texts,
                             "renderFormTexts 不能写控件值（%s），否则语言切换还是冲掉未保存参数" % needle)


class SaveFailureRollbackTest(unittest.TestCase):
    """P2-6：保存失败回填控件，不能只 alert 后保留没写进去的假值。"""

    def setUp(self):
        self.form = read(RENDER_FORM)

    def test_chat_config_rollback(self):
        self.assertIn("function revertChatCfgFromState()", self.form)
        save = between(self.form, "async function saveChatCfg(patch)", '$("#sumOn").addEventListener')
        self.assertIn("revertChatCfgFromState();", save, "摘要保存失败没回填")
        self.assertIn("renderFormTextsFromState();", save, "成功/失败后都要按服务端值刷新文案")

    def test_web_config_rollback(self):
        self.assertIn("function revertWebFromState()", self.form)
        save = between(self.form, "async function saveWeb(patch)", '$("#webRender").addEventListener')
        self.assertIn("revertWebFromState();", save, "联网配置保存失败没回填")
        revert = between(self.form, "function revertWebFromState()", "async function saveWeb(")
        for needle in ('$("#webRender").value = web.render', 'wsx.value = web.searxng',
                       'wca.value = web.custom_api'):
            self.assertIn(needle, revert, "保存失败要回填 %s" % needle)

    def test_web_enabled_toggle_removed(self):
        # 联网开关已删除：联网工具改由工具等级 + 权限上限控制，表单不再读写 webEnabled。
        self.assertNotIn('$("#webEnabled")', self.form)
        self.assertNotIn("webEnabled", self.form)
        self.assertIn("联网工具由工具等级与权限控制", self.form)

    def test_no_stale_revert_callback_path(self):
        self.assertNotIn("revertEl", self.form,
                         "旧实现只有 4 个开关带 revert 回调，渲染器/SearXNG 等失败仍留假值")

    def test_trust_tools_rollback(self):
        trust = read(TRUST)
        block = between(trust, "trustToolsSel.addEventListener", '$("#trustSave").addEventListener')
        self.assertIn("renderTrust();", block, "工具权限保存失败要把下拉回填成服务端值")


class ApplyJobLogTest(unittest.TestCase):
    """P2-7：应用失败/无 job 路径都要写 jobLog，不能停在「正在写入配置…」。"""

    def setUp(self):
        self.js = ACTIONS
        self.status = read(RENDER_STATUS)

    def test_no_job_success_writes_message(self):
        apply = between(self.js, "async function doApply()", "async function doRestart()")
        self.assertIn("await refresh();", apply)
        self.assertIn("state.jobNote = doneText;", apply)
        self.assertIn("logEl.textContent = doneText;", apply)
        self.assertIn('T("配置已写入（无需重启）")', apply)

    def test_catch_writes_error_to_job_log(self):
        apply = between(self.js, "async function doApply()", "async function doRestart()")
        catch = apply[apply.index("} catch (e) {"):]
        self.assertIn("state.jobNote = failText;", catch)
        self.assertIn("logEl.textContent = failText;", catch)
        self.assertIn('T("失败：{msg}"', catch)

    def test_render_status_keeps_pinned_note(self):
        self.assertIn("state.jobNote", self.status)
        self.assertIn('if (busy) state.jobNote = "";', self.status,
                      "新任务开始时上一次的说明要作废")
        self.assertIn('if (state.jobNote && !busy)', self.status)

    def test_other_actions_clear_note(self):
        self.assertIn("state.jobNote = \"\";", between(self.js, "async function doRestart()",
                                                      "async function doStop()"))
        self.assertIn("state.jobNote = \"\";", between(self.js, "async function doStop()", "let testBusy"))

    def test_english_entry(self):
        self.assertIn('"配置已写入（无需重启）":', I18N_EN)
        self.assertIn('"失败：{msg}":', I18N_EN)


class I18nPlaceholderTest(unittest.TestCase):
    """P2-8：草稿头文件 placeholder + #sectHint / #tipsMeta 初始中文也要 i18n。"""

    def setUp(self):
        self.html = read(UI_HTML)
        self.en = I18N_EN

    def _tag(self, tag_id: str) -> str:
        start = self.html.index('id="%s"' % tag_id)
        begin = self.html.rindex("<", 0, start)
        return self.html[begin:self.html.index(">", start) + 1]

    def test_draft_head_placeholder_has_i18n(self):
        tag = self._tag("mtpModel")
        self.assertIn("placeholder=", tag)
        self.assertIn("data-i18n-placeholder=", tag, "草稿头文件 placeholder 仍是中文写死")
        self.assertIn("Qwen3.5-0.8B-DSpark.gguf", tag)
        self.assertIn("MTP 可留空=内置头；DSpark / Eagle3 必选", tag)
        self.assertIn('Qwen3.5-0.8B-DSpark.gguf（MTP 可留空=内置头；DSpark / Eagle3 必选）":',
                      self.en, "i18n-en.js 缺草稿头 placeholder 的英文词条")

    def test_sect_hint_has_i18n(self):
        tag = self._tag("sectHint")
        self.assertIn('data-i18n="写入 [gpu] 段"', tag)
        self.assertIn('"写入 [gpu] 段":', self.en)

    def test_tips_card_removed_and_new_status_heading_i18n(self):
        self.assertNotIn('id="tipsCard"', self.html)
        self.assertIn('data-i18n="运行状态与测试"', self.html)
        self.assertIn('"运行状态与测试":', self.en)


class DropdownRuntimeTest(unittest.TestCase):
    """P2-1/2/3 行为：在 node 里跑 tests/js/console_dropdown.test.cjs（vm + 最小 DOM）。"""

    def test_dropdown_runtime(self):
        self.assertTrue(DROPDOWN_NODE_TEST.exists(), "tests/js/console_dropdown.test.cjs 不见了")
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过控制台下拉运行时测试")
        proc = subprocess.run(
            [node, str(DROPDOWN_NODE_TEST)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0,
                         "控制台下拉运行时测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


class FormRuntimeTest(unittest.TestCase):
    """P2-5/6 行为：在 node 里跑 tests/js/console_form.test.cjs（vm + 表单 stub）。"""

    def test_form_runtime(self):
        self.assertTrue(FORM_NODE_TEST.exists(), "tests/js/console_form.test.cjs 不见了")
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过控制台表单运行时测试")
        proc = subprocess.run(
            [node, str(FORM_NODE_TEST)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0,
                         "控制台表单运行时测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
