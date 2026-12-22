# -*- coding: utf-8 -*-
"""控制台前端审计（2026-12-23）静态/结构守卫。

行为级断言（FE-01/04/05/07/09/10/12/13 的 vm 运行）在
`tests/js/audit_console_2026_12_23.test.cjs` 与 `tests/js/audit_console_render_2026_12_23.test.cjs`
（共用 `tests/_audit_console_env.cjs` 的 vm/DOM stub）；本文件守结构与文案接线：
- FE-12 模型卡动作可聚焦 + 键盘委托存在；FE-07 点击委托不穿透；
- FE-13 问号圈 aria-label 随语言、控制台 data-i18n* 键都在词表里；
- FE-19 控制台 prefers-reduced-motion 降级与键盘焦点样式；
- FE-08 / QA-10 清理掉的 TIP_TEXT/TIP_META 死数据与死词条不再回来。

文件读取全部按目录 glob：后续 console split 拆 `render-card.js`/`ui.css`/`i18n-en.js`
时这些守卫仍能覆盖拆分后的模块（不绑定单一物理文件）。
"""
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
UI_HTML = PANEL / "ui.html"
UI_DIR = PANEL / "assets" / "ui"
SHARED_I18N = ROOT / "web" / "assets" / "i18n.js"

CJK = re.compile(r"[\u3400-\u9fff\u3000-\u303f\uff01-\uff60]")
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', re.M)
KV_PAIR = re.compile(r'"((?:[^"\\]|\\.)*)"\s*:\s*"((?:[^"\\]|\\.)*)"')


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def ui_js_files():
    return sorted(UI_DIR.rglob("*.js"))


def ui_js_text() -> str:
    return "\n".join(read(p) for p in ui_js_files())


def css_text() -> str:
    files = sorted((PANEL / "assets").glob("ui*.css")) + sorted(UI_DIR.rglob("*.css"))
    return "\n".join(read(p) for p in files)


def i18n_files():
    return sorted(UI_DIR.rglob("i18n*.js"))


def js_unescape(text: str) -> str:
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt == "n":
                out.append("\n"); i += 2; continue
            if nxt == "t":
                out.append("\t"); i += 2; continue
            if nxt in ('"', "'", "\\", "/"):
                out.append(nxt); i += 2; continue
            if nxt == "u" and i + 5 < len(text):
                try:
                    out.append(chr(int(text[i + 2:i + 6], 16))); i += 6; continue
                except ValueError:
                    pass
        out.append(ch); i += 1
    return "".join(out)


def dict_keys():
    keys = set()
    for path in i18n_files():
        for m in KEY_LINE.finditer(read(path)):
            keys.add(js_unescape(m.group(1)))
    return keys


def dict_values():
    """key → 英文译文（跨 i18n*.js 合并；仅用于新词条的英文存在性/非中文断言）。"""
    values = {}
    for path in i18n_files():
        for m in KV_PAIR.finditer(read(path)):
            values[js_unescape(m.group(1))] = js_unescape(m.group(2))
    return values


class _TagCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs), self.getpos()[0]))


def ui_tags():
    parser = _TagCollector()
    parser.feed(read(UI_HTML))
    return parser.tags


class ConsoleKeyboardAndClickGuardTest(unittest.TestCase):
    """FE-07 / FE-12：模型卡键盘可达、点「常驻/×」不穿透到切卡。"""

    def test_model_card_actions_are_focusable_buttons(self):
        js = ui_js_text()
        for cls in ("m-del", "m-rename", "m-copy"):
            m = re.search(r'<span class="%s"[^>]*>' % cls, js)
            self.assertIsNotNone(m, "找不到 .%s 的卡片模板" % cls)
            tag = m.group(0)
            self.assertIn('role="button"', tag, ".%s 应声明 role=button" % cls)
            self.assertIn('tabindex="0"', tag, ".%s 应可用 Tab 聚焦" % cls)
        # × 是符号按钮，读屏要有可译名字
        self.assertRegex(js, r'<span class="m-del"[^>]*aria-label="\$\{esc\(T\("删除这张模型卡"\)\)\}"')

    def test_model_card_keydown_delegation_exists(self):
        js = ui_js_text()
        self.assertIn('$("#modelList").addEventListener("keydown"', js)
        self.assertIn('ev.key !== "Enter"', js)
        self.assertIn('ev.key !== " "', js)
        self.assertIn('closest(".m-rename, .m-copy, .m-del")', js)
        self.assertIn("action.click()", js)
        self.assertIn("card.click()", js)

    def test_click_guards_run_before_card_switch(self):
        js = ui_js_text()
        pool_box = js.index('const poolBox = ev.target.closest("[data-pool]");')
        pool_guard = js.index('if (ev.target.closest(".m-pool")) return;')
        del_guard = js.index('if (ev.target.closest("[data-del]")) return;')
        rename = js.index('const rename = ev.target.closest("[data-rename]");')
        card = js.index('const card = ev.target.closest(".model");')
        # checkbox 分支必须最先处理（否则勾常驻本身被 .m-pool 守卫吞掉）
        self.assertLess(pool_box, pool_guard)
        self.assertLess(pool_guard, del_guard)
        self.assertLess(del_guard, rename)
        self.assertLess(rename, card)
        self.assertIn('const card = ev.target.closest(".model");', js)


class ConsoleI18nAriaTest(unittest.TestCase):
    """FE-13：英文模式下问号圈 aria-label / mirostat / seed / n_predict / sThinkMax 不再漏中文。"""

    def test_help_dots_have_aria_i18n_label(self):
        tags = ui_tags()
        help_dots = [(t, a, ln) for t, a, ln in tags if "help-dot" in (a.get("class") or "").split()]
        self.assertGreaterEqual(len(help_dots), 35, "控制台问号圈数量应 >= 35")
        bad = [(ln, a.get("aria-label")) for _, a, ln in help_dots
               if a.get("aria-label") and a.get("data-i18n-aria-label") != a.get("aria-label")]
        self.assertEqual([], bad, "帮助点 aria-label 未挂 data-i18n-aria-label：%r" % bad)
        labelled = [a for _, a, _ in help_dots
                    if a.get("aria-label") and a.get("data-i18n-aria-label") == a.get("aria-label")]
        self.assertGreaterEqual(len(labelled), 35,
                                "至少 35 个问号圈的 aria-label 应由 data-i18n-aria-label 接管")

    def test_shared_apply_supports_aria_label(self):
        src = read(SHARED_I18N)
        start = src.index("function apply(root)")
        block = src[start:src.index("function setLang(", start)]
        self.assertIn('querySelectorAll("[data-i18n-aria-label]")', block)
        self.assertIn('el.setAttribute("aria-label", t(el.getAttribute("data-i18n-aria-label")))', block)

    def test_known_chinese_controls_are_wired(self):
        html = read(UI_HTML)
        self.assertIn('<option value="0" data-i18n="0 = 关闭">0 = 关闭</option>', html)
        for ident, key in (("sSeed", "空=随机"), ("sNPredict", "-1=不限"), ("sThinkMax", "0=不限")):
            m = re.search(r'<input[^>]*\bid="%s"[^>]*>' % ident, html)
            self.assertIsNotNone(m, "找不到 #%s" % ident)
            tag = m.group(0)
            self.assertIn('placeholder="%s"' % key, tag)
            self.assertIn('data-i18n-placeholder="%s"' % key, tag)
        think_title = "思考长度上限（token）：0 = 不限；启动参数 --reasoning-budget，改完需应用并重启"
        tag = re.search(r'<input[^>]*\bid="sThinkMax"[^>]*>', html).group(0)
        self.assertIn('title="%s"' % think_title, tag)
        self.assertIn('data-i18n-title="%s"' % think_title, tag)

    def test_every_data_i18n_key_exists_in_dictionary(self):
        keys = dict_keys()
        missing = []
        for tag, attrs, line in ui_tags():
            for attr in ("data-i18n", "data-i18n-title", "data-i18n-placeholder",
                         "data-i18n-aria-label"):
                val = attrs.get(attr)
                if val is not None and val not in keys:
                    missing.append("ui.html:%d <%s %s=%r>" % (line, tag, attr, val))
        self.assertEqual([], missing, "ui.html 的 data-i18n* 键缺词条：\n  " + "\n  ".join(missing))

    def test_no_chinese_aria_label_without_i18n_attr(self):
        bad = []
        for tag, attrs, line in ui_tags():
            val = attrs.get("aria-label")
            if val and CJK.search(val) and attrs.get("data-i18n-aria-label") != val:
                bad.append("ui.html:%d <%s aria-label=%r>" % (line, tag, val))
        self.assertEqual([], bad, "这些 aria-label 在英文模式仍是中文：\n  " + "\n  ".join(bad))

    def test_new_english_entries_exist_and_are_not_chinese(self):
        values = dict_values()
        expected = {
            "说明": "Help",
            "0 = 关闭": "0 = off",
            "空=随机": "Empty = random",
            "-1=不限": "-1 = unlimited",
            "0=不限": "0 = unlimited",
            "思考长度上限（token）：0 = 不限；启动参数 --reasoning-budget，改完需应用并重启":
                "Thinking token limit: 0 = unlimited; launch parameter --reasoning-budget; "
                "apply and restart the model after changing",
        }
        for key, value in expected.items():
            self.assertEqual(value, values.get(key), "缺少/写错英文词条：%r" % key)
            self.assertFalse(CJK.search(value), "英文词条里出现中文：%r" % key)


class ConsoleI18nDynamicRefreshTest(unittest.TestCase):
    """§6：控制台切语言后 rerenderDynamic 补沙箱状态刷新与 trustAuto 的安全重绘。"""

    def test_rerender_dynamic_refreshes_sandbox_and_trust_auto(self):
        js = read(UI_DIR / "i18n.js")
        fn = js[js.index("function rerenderDynamic()"):js.index('document.addEventListener("llama-langchange"')]
        self.assertIn('typeof window.loadSandbox === "function"', fn)
        self.assertIn('document.getElementById("sandboxStatus")', fn)
        self.assertIn("window.loadSandbox();", fn)
        self.assertIn('typeof window.renderTrustAuto === "function"', fn)
        self.assertIn('document.getElementById("trustAuto")', fn)
        self.assertIn('typeof state !== "undefined"', fn)
        self.assertIn("window.renderTrustAuto(state.selected, trustModels[state.selected] || {});", fn)


class ConsoleNewModelCardDialogTest(unittest.TestCase):
    """§6：新建模型卡弹窗补 dialog 语义 + Esc 关闭（不抢打开的自绘下拉的 Esc）。"""

    def test_new_model_card_has_dialog_semantics_and_esc_close(self):
        js = ui_js_text()
        self.assertIn('mask.setAttribute("role", "dialog");', js)
        self.assertIn('mask.setAttribute("aria-modal", "true");', js)
        self.assertIn('mask.setAttribute("aria-labelledby", "nmTitle");', js)
        self.assertIn('<div class="mcard-title" id="nmTitle">', js)
        self.assertIn("const onMaskKey = (e) => {", js)
        self.assertIn('if (e.key !== "Escape" || e.isComposing || e.keyCode === 229) return;', js)
        self.assertIn('document.addEventListener("keydown", onMaskKey);', js)
        self.assertIn('document.removeEventListener("keydown", onMaskKey);', js)
        self.assertIn("if (mask.parentNode === null) return;", js)
        self.assertNotIn("capture: true", js[js.index("const onMaskKey"):js.index("document.removeEventListener", js.index("const onMaskKey"))],
                         "Esc 走冒泡阶段，自绘下拉在 capture 阶段 stopPropagation 时不会误关整张弹窗")


class ConsoleReducedMotionTest(unittest.TestCase):
    """FE-19：控制台 CSS 在 prefers-reduced-motion 下停掉 pulse 动画与过渡。"""

    def test_reduced_motion_block_covers_pulse_and_transitions(self):
        css = css_text()
        marker = "@media (prefers-reduced-motion: reduce)"
        self.assertIn(marker, css, "控制台 CSS 缺 prefers-reduced-motion 降级")
        block = css[css.index(marker):]
        self.assertIn("animation-duration: .001ms !important", block)
        self.assertIn("transition-duration: .001ms !important", block)
        self.assertIn("animation: none !important", block)
        self.assertIn(".pill.on::before, .pill.busy::before, .run-dot", block)

    def test_keyboard_focus_ring_for_model_card_actions(self):
        css = css_text()
        for sel in (".model:focus-visible", ".model .m-rename:focus-visible",
                    ".model .m-copy:focus-visible", ".model .m-del:focus-visible"):
            self.assertIn(sel, css, "缺键盘焦点样式：%s" % sel)
        self.assertIn("outline: 2px solid var(--accent-border)", css)


class TipsDeadDataCleanupTest(unittest.TestCase):
    """FE-08 / QA-10：TIP_TEXT/TIP_META 死数据、只由它存活的 22 词条、4 个宽松兜底死键。"""

    REMOVED_TIP_META_KEYS = [
        "未选择模型。",
        "未检测到可用 NVIDIA 显卡；以下建议只适用于 CPU 推理。",
        "-ngl 已是全部 {layers} 层上 GPU；再往上加没有收益，往下调通常省不了多少显存、却会明显掉速度。",
        "-ngl 当前只 {ngl}/{layers} 层上 GPU；显存有余量时优先提高它，接近上限时再考虑降低（速度会掉）。",
        "模型层数未知；先按当前值和实测显存调整。",
        "显存已用 {used}/{total} MiB（{pct}%）；优先降 ctx 或 KV 量化，再考虑降 ngl / 换量化。",
        "显存还有余量（约 {free}/{total} MiB）；可以尝试提高 ngl 或上下文，再用测速验证。",
        "上下文 {ctx} 超过模型训练上下文 {train}；建议降到 {train} 以内。",
        "当前上下文 {ctx} tokens，KV 估算约 {kv} MiB（混合注意力只算全注意力层）；长上下文先看 KV 占用。",
        "当前 KV 估算约 {kv} MiB（{ctk}/{ctv}）；显存紧张可试 q8_0→q4_0，质量略降。",
        "KV 已经是 {ctk}/{ctv}，继续压缩空间有限；优先降 ctx。",
        "Flash Attn 关闭；llama.cpp 支持时开启通常更省显存、更快。",
        "检测到 MoE（{experts} experts）；可试 --n-cpu-moe 把专家放内存，显存降、速度也会降。",
        "已启用 CPU MoE（--cpu-moe / --n-cpu-moe）：专家在 CPU，优先保证注意力层在 GPU。",
        "并发 {parallel} × 每会话 ctx = 总上下文 {ctx}；并发越高总 KV 越大。",
        "检测到 Engram 表（{size} GB），但 `engram_mode` 没配：现在按普通权重估算；设为 ssd / ram / vram 后预算才分开。",
        "Engram 表按 SSD 分页（{size} GB）：显存/内存都不计整张表，只留 {cache} MiB 行缓存（OS page cache 另算）。",
        "Engram 表常驻内存（{size} GB）：内存预算已加回。",
        "Engram 表常驻显存（{size} GB）：显存预算已加回，可能放不下；放不下会启动失败，建议改 SSD / 内存。",
        "最近一次测速：{tps} tok/s（短文本单次测速，实测深度约 {depth} tokens；不代表长上下文速度）。",
        "需要按用途 / 质量 / 并发重算一套具体数值：点右上角「一键推荐」。",
        "本机 {gpu} · 显存已用 {used}/{total} MiB · {model} · ngl {ngl}/{layers} · ctx {ctx}",
    ]
    # QA-10：只靠 test_frontend_i18n_tables 宽松子串兜底存活、console 侧无精确引用的 4 个键
    QA10_DEAD_KEYS = ["启动参数", "模型外观", "运行状态", "调参参考"]

    def test_tip_dead_data_is_removed_but_empty_entrypoints_kept(self):
        js = ui_js_text()
        for needle in ("TIP_TEXT", "TIP_META", "tipsLast", "tipsSeq"):
            self.assertNotIn(needle, js, "调参参考死数据 %s 应已清理" % needle)
        self.assertIn("function renderTips() {}", js, "renderTips 空入口仍需保留（旧调用/改版守卫）")
        self.assertIn("async function refreshTips() {}", js, "refreshTips 空入口仍需保留")
        self.assertNotIn("调参参考条目", "\n".join(read(p) for p in i18n_files()))

    def test_tip_dead_keys_are_gone_from_dictionary(self):
        keys = dict_keys()
        still = [k for k in self.REMOVED_TIP_META_KEYS if k in keys]
        self.assertEqual([], still, "TIP_TEXT/TIP_META 死词条仍留在词表：\n  " + "\n  ".join(still))
        self.assertIn("未检测到", keys, "「未检测到」仍被别处使用，不能误删")

    def test_qa10_loose_fallback_keys_are_gone(self):
        keys = dict_keys()
        still = [k for k in self.QA10_DEAD_KEYS if k in keys]
        self.assertEqual([], still, "只靠宽松子串兜底存活的死键仍在词表：%r" % still)

    def test_dead_key_guard_no_longer_uses_substring_fallback(self):
        src = read(ROOT / "tests" / "test_frontend_i18n_tables.py")
        self.assertIn("if key in backend_strings:", src)
        self.assertNotIn("any(key " + "in s for s in backend_strings)", src,
                         "后端兜底不能退回宽松子串匹配")


class SamplingRefillGuardTest(unittest.TestCase):
    """FE-01：高级采样回填必须无条件清空/赋值（行为测试在 JS 文件里）。"""

    def test_adv_map_refills_unconditionally_with_empty_fallback(self):
        js = ui_js_text()
        self.assertIn('if (el) el.value = s[k] ?? "";', js, "advMap 应无条件回填，空值回落空串")
        self.assertNotIn('if (el && s[k] != null && s[k] !== "") el.value = s[k];', js,
                         "旧的「仅非空才赋值」会导致切卡残留上一张卡的高级采样")


if __name__ == "__main__":
    unittest.main()
