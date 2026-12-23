# -*- coding: utf-8 -*-
"""控制台 / GTK 外壳 P1 审计修复守卫（审计 2026-12-06：UI-01 / UI-02 / UI-03 / GTK-01）。

四件事各有一组静态（+ 一条运行时）断言，防止改回去：

1. **UI-01**：自绘下拉以前只派发 change，监听 input 的 `trust.js` 自定义草稿收不到更新，
   选完「只问高危」2.5s 后又被轮询顶回服务端旧值。现在点击选项同时派发 input + change。
2. **UI-02**：`theme.js` 的 FIELDS/vars 缺 `--panel2/--line2/--dim2`，深色主题下
   权限说明（自动判定 / 工具权限上限 / 只对这张卡生效）几乎看不见；现在按 skins.js 的
   明暗公式生成，并由 `tests/js/console_theme.test.cjs` 在 vm 里真跑一遍校验对比度。
3. **UI-03**：`/api/state.warning` 从未显示，`#confBanner` 是死元素。现在 refresh 读
   `d.warning`、去 hidden，颜色走主题变量，中英文都有词条。
4. **GTK-01**：外壳启动后没点「控制台」就直接「浮出」→ 空白 WebKit；浮出时刷新刷的是
   聊天页。现在 `do_float` / `switch_console` / 浮出刷新都先按需 `load_uri(CONSOLE_URL)`。
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css, console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css, console_en

ROOT = Path(__file__).resolve().parents[1]
DROPDOWN = ROOT / "panel" / "assets" / "ui" / "dropdown.js"
TRUST = ROOT / "panel" / "assets" / "ui" / "trust.js"
THEME = ROOT / "panel" / "assets" / "ui" / "theme.js"
RENDER = ROOT / "panel" / "assets" / "ui" / "render.js"
UI_CSS = console_css()
UI_HTML = ROOT / "panel" / "ui.html"
I18N_EN = console_en()
SKINS = ROOT / "web" / "assets" / "chat" / "skins.js"
SHELL = ROOT / "shell" / "tlh_shell.py"
THEME_NODE_TEST = ROOT / "tests" / "js" / "console_theme.test.cjs"

# 后端 panel/ctl.py 的 warn 原句（中文源文作 i18n key，{conf} 是配置路径）
WARNING_KEY = ("配置文件为空或无法解析：{conf}"
               "（当前按默认值显示；写配置前请先检查该文件是否损坏）")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def block_between(text: str, start_marker: str, end_marker: str) -> str:
    start = text.index(start_marker)
    return text[start:text.index(end_marker, start)]


class DropdownNativeEventsTest(unittest.TestCase):
    """UI-01：自绘下拉要模拟原生 <select> 的选择（input + change 都冒泡）。"""

    def setUp(self):
        self.js = read(DROPDOWN)
        self.trust = read(TRUST)

    def test_click_dispatches_input_then_change(self):
        inp = self.js.find('dispatchEvent(new Event("input"')
        chg = self.js.find('dispatchEvent(new Event("change"')
        self.assertGreaterEqual(inp, 0, "选项点击必须派发 input（信任草稿监听的是 input）")
        self.assertGreaterEqual(chg, 0, "选项点击还必须派发 change（原有接口不能丢）")
        self.assertLess(inp, chg, "事件顺序要和原生 select 一致：先 input 后 change")
        self.assertIn('new Event("input", { bubbles: true })', self.js)
        self.assertIn('new Event("change", { bubbles: true })', self.js)

    def test_dispatch_lives_in_the_option_click_handler(self):
        # 两个事件都必须来自选项 click（而不是别处的“顺手补一行”），否则点菜单还是没反应
        start = self.js.index('it.addEventListener("click"')
        end = self.js.index("});", self.js.index('dispatchEvent(new Event("change"', start))
        click_handler = self.js[start:end]
        self.assertIn('new Event("input"', click_handler)
        self.assertIn('new Event("change"', click_handler)

    def test_trust_draft_updates_and_survives_poll(self):
        # 草稿要真的更新：input 监听里写回 trustDraft.ask / steps
        # 自定义草稿：ask 用 change（要过 never 确认），限额用 input
        self.assertIn('askEl.addEventListener("change"', self.trust)
        self.assertIn('limitsEl.addEventListener("input"', self.trust)
        self.assertIn("trustDraft.ask = askEl.value", self.trust)
        self.assertIn("trustDraft.limits = collectLimits()", self.trust)
        # 轮询重绘时要优先用草稿，否则 2.5s 后又被服务端旧值盖掉
        self.assertIn("trustDraft ? trustDraft.ask", self.trust)
        self.assertIn('$("#trustAsk").value = ask;', self.trust)


class ThemeAliasVarsTest(unittest.TestCase):
    """UI-02：深色主题必须补齐 --panel2 / --line2 / --dim2（权限说明可读）。"""

    def test_fields_cover_alias_vars(self):
        theme = read(THEME)
        start = theme.index("const FIELDS = [")
        fields = theme[start:theme.index("];", start)]
        for name in ("--panel2", "--line2", "--dim2"):
            self.assertIn('"%s"' % name, fields,
                          "theme.js 的 FIELDS 缺 %s：apply() 不会写它，深色主题落回浅色默认值" % name)

    def test_vars_follow_skins_formulas(self):
        theme = read(THEME)
        # 明暗公式必须和聊天页 skins.js 对齐（两份实现刻意重复，但取值不能各写一套）
        self.assertIn('"--panel2": fade(shade(base, light ? 3 : -9), 0.82)', theme)
        self.assertIn('"--line2": light ? "rgba(15,17,21,0.24)" : "rgba(247,249,252,0.24)"', theme)
        self.assertIn('"--dim2": light ? "rgba(15,17,21,0.52)" : "rgba(247,249,252,0.52)"', theme)
        skins = read(SKINS)
        self.assertIn('"--panel2": fade(shade(base, light ? 3 : -9)', skins)
        self.assertIn('"--line2": light ? "rgba(15,17,21,0.24)" : "rgba(247,249,252,0.24)"', skins)
        self.assertIn('"--dim2": light ? "rgba(15,17,21,0.52)" : "rgba(247,249,252,0.52)"', skins)

    def test_alias_vars_are_used_by_console_css(self):
        # 这几个变量的使用点是权限说明 / 边框；只改 theme.js 不写用法也谈不上可读
        css = UI_CSS
        for needle in ("color: var(--dim2)", "border: 1px solid var(--line2)",
                       "background:var(--panel2)"):
            self.assertIn(needle, css)


class ThemeRuntimeTest(unittest.TestCase):
    """UI-02 运行时：在 node 的 vm 里把 theme.js 完整跑起来，校验深色主题的变量取值。"""

    def test_theme_engine_light_and_dark(self):
        self.assertTrue(THEME_NODE_TEST.exists(), "tests/js/console_theme.test.cjs 不见了")
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过控制台主题运行时测试")
        proc = subprocess.run(
            [node, str(THEME_NODE_TEST)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0,
                         "控制台主题运行时测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


class ConfigBannerTest(unittest.TestCase):
    """UI-03：/api/state.warning 必须显示到 #confBanner，颜色走主题变量。"""

    def test_banner_element_exists(self):
        html = read(UI_HTML)
        self.assertRegex(html, r'<div class="banner hidden" id="confBanner"[^>]*>')
        self.assertNotIn('id="confBanner" hidden', html)

    def test_refresh_reads_warning(self):
        js = read(RENDER)
        self.assertIn("function confWarningText(", js)
        self.assertIn("function renderConfBanner(", js)
        self.assertIn("renderConfBanner(d && d.warning);", js, "refresh() 没读 /api/state.warning")
        self.assertIn('el.classList.remove("hidden")', js)
        self.assertIn('el.classList.add("hidden")', js)
        # 空 warning 时清掉文字并藏起来，不能留个空横幅占位
        banner = js[js.index("function renderConfBanner("):]
        banner = banner[:banner.index("\n  }") + 4]
        self.assertIn('el.textContent = ""', banner)

    def test_warning_has_english_entry(self):
        js = read(RENDER)
        en = I18N_EN
        self.assertIn('T("%s"' % WARNING_KEY, js)
        self.assertIn('"%s":' % WARNING_KEY, en,
                      "i18n-en.js 缺 warning 的英文词条（英文界面会漏出中文）")

    def test_warning_template_matches_backend(self):
        """ctl.py 的原句是前端正则/词条的来源：后端改文案时必须同步改前端。"""
        ctl = read(ROOT / "panel" / "ctl.py")
        self.assertIn("配置文件为空或无法解析：{CONF}", ctl)
        self.assertIn("（当前按默认值显示；写配置前请先检查该文件是否损坏）", ctl)

    def test_banner_colors_use_theme_vars(self):
        css = UI_CSS
        start = css.index(".banner {")
        banner = css[start:css.index("}", start) + 1]
        for name in ("--banner-bg", "--banner-line", "--banner-fg"):
            self.assertIn("var(%s)" % name, banner, "#confBanner 还有写死颜色（%s）" % name)
        # 旧实现：#e8c382 浅金在浅色页上几乎看不见
        self.assertNotIn("#e8c382", banner)
        root = css[css.index(":root {"):]
        root = root[:root.index("}")]
        for name in ("--banner-bg", "--banner-line", "--banner-fg"):
            self.assertIn("%s:" % name, root, "ui.css 的 :root 缺 %s 默认值" % name)


class GtkConsoleLazyLoadTest(unittest.TestCase):
    """GTK-01：外壳按需加载控制台；浮出时刷新刷控制台，且不重复 load_uri。"""

    def setUp(self):
        self.src = read(SHELL)

    def _block(self, start_marker: str, end_marker: str) -> str:
        return block_between(self.src, start_marker, end_marker)

    def _ensure_block(self) -> str:
        return self._block("def ensure_console_loaded():", "def on_switch(")

    def test_single_load_site_with_guard(self):
        ensure = self._ensure_block()
        self.assertIn('if console_state["loaded"]:', ensure, "没有挡重复加载的判断")
        self.assertIn("return", ensure)
        self.assertIn('console_state["loaded"] = True', ensure)
        self.assertIn("console.load_uri(login_url(CONSOLE_URL, token))", ensure)
        # 全文件只允许这一个加载点（登录包装后仍是唯一 console.load_uri）：切页/浮出/刷新都复用它
        self.assertEqual(self.src.count("console.load_uri(login_url(CONSOLE_URL, token))"), 1,
                         "控制台只该有一个加载点（ensure_console_loaded），不要在别处再 load")

    def test_switch_page_uses_ensure(self):
        on_switch = self._block("def on_switch(", 'nb.connect("switch-page"')
        self.assertIn("ensure_console_loaded()", on_switch)
        self.assertNotIn("load_uri", on_switch, "切页里应走 ensure_console_loaded()，别再直接 load_uri")

    def test_float_loads_console_first(self):
        do_float = self._block("def do_float():", "def do_dock():")
        self.assertIn("ensure_console_loaded()", do_float, "没点过「控制台」就点「浮出」会是空白页")
        # 必须先加载再摘 WebView，否则摘下来的是还没 load 过的空白页
        self.assertLess(do_float.index("ensure_console_loaded()"),
                        do_float.index("console.get_parent().remove(console)"))

    def test_switch_console_uses_ensure(self):
        block = self._block("def switch_console():", "def reload_current():")
        self.assertIn("ensure_console_loaded()", block)
        self.assertIn("nb.set_current_page(1)", block)

    def test_float_refresh_reloads_console(self):
        block = self._block("def reload_current():", "header = Gtk.HeaderBar()")
        self.assertIn('if float_win["win"] is not None:', block,
                      "浮出状态下刷新要认浮出窗口")
        self.assertIn("ensure_console_loaded()", block)
        self.assertIn("console.reload()", block)
        # 没浮出时控制台仍整页重载；聊天页改为软刷新，不能打断后台回合或关闭弹窗
        self.assertIn("if idx == 1:\n                console.reload()", block)
        self.assertIn("chat.run_javascript(\"window.tlhSoftRefresh&&window.tlhSoftRefresh()\"", block)
        self.assertIn("except Exception:\n                    chat.reload()", block)
        self.assertNotIn("(console if idx == 1 else chat).reload()", block)


if __name__ == "__main__":
    unittest.main()
