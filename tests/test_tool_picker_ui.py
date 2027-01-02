# -*- coding: utf-8 -*-
"""P0 §8.3/§8.5/§8.6：自定义模式工具选择浮窗的静态守卫。

覆盖入口（TLH + 自定义才显示）、浮窗 DOM/可访问性、脚本顺序、DOM id 接线、
i18n 覆盖、浮窗确认/取消与 tool-surface 草稿的衔接，以及 node --check。
真正的搜索/筛选/互斥/重叠/导入/估算/确认取消清空语义在
``tests/js/tool_picker.test.cjs`` 里用纯函数验证。
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_HTML = ROOT / "panel" / "ui.html"
UI_DIR = ROOT / "panel" / "assets" / "ui"
CORE = UI_DIR / "tool-picker-core.js"
PICKER = UI_DIR / "tool-picker.js"
SURFACE = UI_DIR / "tool-surface.js"
DICT = UI_DIR / "i18n-en-console.js"
CSS = ROOT / "panel" / "assets" / "ui-console.css"
CONSOLE_DICTS = [
    UI_DIR / "i18n-en.js",
    UI_DIR / "i18n-en-console.js",
    UI_DIR / "i18n-advice.js",
]

KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')
T_CALL = re.compile(r'\bT\("((?:[^"\\]|\\.)+)"')
DATA_I18N = re.compile(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"')

# 浮窗与入口的新增 id：全部必须由真实 JS 引用，不能只留在 HTML。
ENTRY_IDS = ("tsCustomSummary", "tsCustomPick", "tsCustomTools")
PICKER_IDS = (
    "tsToolPickerMask", "tsToolPicker", "tsToolPickerCount", "tsToolPickerClose",
    "tsToolPickerSearch", "tsToolPickerTabs", "tsToolPickerWarn",
    "tsToolPickerOverlaps", "tsToolPickerList", "tsToolPickerStats",
    "tsToolPickerEstimate", "tsToolPickerTierHint", "tsToolPickerSelected",
    "tsToolPickerUnselected", "tsToolPickerImport", "tsToolPickerClear",
    "tsToolPickerNew", "tsToolPickerCancel", "tsToolPickerOk",
)


def read(path):
    return path.read_text(encoding="utf-8")


def dict_keys(paths):
    keys = set()
    for path in paths:
        for line in read(path).splitlines():
            match = KEY_LINE.match(line)
            if match:
                keys.add(match.group(1))
    return keys


def picker_chunk(html):
    start = html.index('id="tsToolPickerMask"')
    return html[start:]


def custom_box_chunk(html):
    start = html.index('id="tsCustomBox"')
    end = html.index('id="tsMcpBox"', start)
    return html[start:end]


class ToolPickerStaticTest(unittest.TestCase):
    def setUp(self):
        self.html = read(UI_HTML)
        self.core = read(CORE)
        self.picker = read(PICKER)
        self.surface = read(SURFACE)
        self.css = read(CSS)

    def test_scripts_loaded_once_in_order(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+)"', self.html)
        core = "/ui-assets/ui/tool-picker-core.js"
        picker = "/ui-assets/ui/tool-picker.js"
        self.assertEqual(scripts.count(core), 1)
        self.assertEqual(scripts.count(picker), 1)
        self.assertLess(scripts.index("/ui-assets/ui/tool-surface.js"), scripts.index(core))
        self.assertLess(scripts.index(core), scripts.index(picker))
        self.assertLess(scripts.index(picker), scripts.index("/ui-assets/ui/trust.js"))
        self.assertLess(scripts.index(picker), scripts.index("/ui-assets/ui/init.js"))

    def test_card_face_has_summary_and_picker_entry(self):
        chunk = custom_box_chunk(self.html)
        self.assertIn('id="tsCustomSummary"', chunk)
        self.assertIn('id="tsCustomPick"', chunk)
        self.assertIn('data-i18n="选择工具…"', chunk)
        self.assertIn('id="tsCustomTools" hidden', chunk)
        # 卡面不再铺开全部工具复选框，浮窗才是勾选处。
        self.assertNotIn('<label style=', chunk)
        self.assertIn('tsCustomPickBtn.addEventListener("click", tsOpenCustomPicker)',
                      self.surface)
        self.assertIn('customBox.style.display = !isMcp && isCustom ? "block" : "none";',
                      self.surface)
        self.assertIn('const isMcp = cur.source === "mcp";', self.surface)
        # 保存仍从隐藏复选框读取 tools_custom；tsSave 仍走原 /api/trust 链路。
        self.assertIn('document.querySelectorAll("#tsCustomTools input[data-ts-tool]")',
                      self.surface)
        self.assertIn('tools_custom: d.custom_tools', self.surface)
        self.assertIn('tools_mode: d.mode', self.surface)
        self.assertIn('tools_tier: d.tier', self.surface)

    def test_picker_dialog_markup_is_accessible(self):
        chunk = picker_chunk(self.html)
        self.assertIn('id="tsToolPickerMask"', chunk)
        self.assertIn('role="dialog"', chunk)
        self.assertIn('aria-modal="true"', chunk)
        self.assertIn('aria-label="选择工具"', chunk)
        for key in ("选择工具", "全部", "标准", "办公", "代码", "已选", "内置", "我的工具"):
            self.assertIn('data-i18n="%s"' % key, chunk, key)
        for ident in ("tsToolPickerSearch", "tsToolPickerImport", "tsToolPickerClear",
                      "tsToolPickerNew", "tsToolPickerCancel", "tsToolPickerOk"):
            self.assertIn('id="%s"' % ident, chunk, ident)
        for key in ("从用途包导入当前档位", "清空", "取消", "确认",
                    "没有合适的？新建自定义工具"):
            self.assertIn('data-i18n="%s"' % key, chunk, key)
        self.assertIn('data-i18n-placeholder="搜索工具名称或说明"', chunk)
        self.assertIn("ts-picker-mask", chunk)

    def test_every_new_dom_id_is_referenced_by_script(self):
        for ident in ENTRY_IDS:
            self.assertIn('id="%s"' % ident, self.html, ident)
            self.assertIn('"#%s"' % ident, self.surface, ident)
        for ident in PICKER_IDS:
            self.assertIn('id="%s"' % ident, self.html, ident)
            self.assertIn('"%s"' % ident, self.picker + self.surface, ident)
        # 浮窗脚本真的接上了按钮与键盘。
        for needle in ('bindClick("tsToolPickerOk", confirm)',
                       'bindClick("tsToolPickerCancel", cancel)',
                       'bindClick("tsToolPickerClear", clearSelection)',
                       'bindClick("tsToolPickerImport", importTier)',
                       'bindClick("tsToolPickerNew", openMyTools)',
                       'document.addEventListener("keydown", keyListener, true)',
                       'document.removeEventListener("keydown", keyListener, true)',
                       'Core.keyIntent(event)',
                       'trapFocus(event)',
                       'session.toggle(name, !!target.checked)'):
            self.assertIn(needle, self.picker, needle)

    def test_confirm_cancel_and_context_reset_semantics(self):
        # 确认：core 写入 confirmed，控制器只把结果回调给 tool-surface 草稿，不 POST。
        self.assertIn("const names = session.confirm();", self.picker)
        self.assertIn("const callback = context && context.onConfirm;", self.picker)
        self.assertIn("close(true);\n    if (typeof callback === \"function\") callback(names);",
                      self.picker.replace("\r\n", "\n"))
        self.assertNotIn("/api/trust", self.picker)
        self.assertNotIn("fetch(", self.picker)
        # 取消：恢复草稿并关闭，不调用 onConfirm。
        cancel_block = self.picker[self.picker.index("function cancel()"):]
        cancel_block = cancel_block[:cancel_block.index("function confirm()")]
        self.assertIn("session.cancel()", cancel_block)
        self.assertIn("close(true)", cancel_block)
        self.assertNotIn("onConfirm", cancel_block)
        # tool-surface 确认后写回隐藏复选框 + 草稿并刷新摘要/预览；切卡/来源/模式重置浮窗。
        self.assertIn("function tsApplyCustomSelection(names)", self.surface)
        self.assertIn("tsRenderChecks(names || []);", self.surface)
        self.assertIn("tsDraft = tsCollectDraft();", self.surface)
        self.assertIn('window.TLToolPicker.close();', self.surface)
        self.assertIn("const ctxSig = [state.selected, cur.source, cur.mode].join(\"|\");",
                      self.surface)
        # 浮窗打开时从当前 d.custom_tools 初始化，trustLimits 来自当前卡。
        self.assertIn("selected: d.custom_tools.slice()", self.surface)
        self.assertIn("trustLimits: m.trust_limits || {}", self.surface)
        self.assertIn("toolTiers: (state.data && state.data.toolTiers) || []", self.surface)
        # 清空/导入只改浮窗草稿，仍需确认。
        self.assertIn("session.clear();", self.picker)
        self.assertIn("session.importTier();", self.picker)

    def test_open_my_tools_entry_expands_and_scrolls(self):
        self.assertIn('id="myToolsSection"', self.html)
        self.assertIn('id="myToolsToggle"', self.html)
        self.assertIn('const section = q("myToolsSection");', self.picker)
        self.assertIn("section.scrollIntoView", self.picker)
        self.assertIn("node.tagName === \"DETAILS\"", self.picker)
        self.assertIn("toggle.click()", self.picker)

    def test_i18n_covers_picker_markup_and_scripts(self):
        keys = dict_keys(CONSOLE_DICTS)
        for key in DATA_I18N.findall(picker_chunk(self.html)):
            self.assertIn(key, keys, key)
        for key in DATA_I18N.findall(custom_box_chunk(self.html)):
            self.assertIn(key, keys, key)
        for key in T_CALL.findall(self.picker):
            self.assertIn(key, keys, key)
        for key in ("选择工具…", "选择工具", "已选 {n} 个工具",
                    "没有合适的？新建自定义工具", "从用途包导入当前档位",
                    "重叠提醒（可同时选择，不阻止）", "已选工具", "未选工具",
                    "全部", "已选", "内置", "确认", "清空", "筛选工具",
                    "当前档位参考：{tier} · {n} 个工具 · schema ≈ {chars} 字符 · 估算 ≈ {tokens} token",
                    "schema ≈ {chars} 字符 · 估算 ≈ {tokens} token（字符数 ÷ 3.5 向上取整）"):
            self.assertIn('"%s":' % key, read(DICT), key)
        # 不需要新英文词条的既有键不应被重复写入（重复键测试也会兜底）。
        rows = [line for line in read(DICT).splitlines() if KEY_LINE.match(line)]
        self.assertEqual(len(rows), len(set(rows)), "i18n-en-console.js 存在重复词条")

    def test_no_forbidden_identity_wording_in_new_text(self):
        forbidden = ("\u7528\u6237", "u" + "ser")
        new_sources = (CORE, PICKER)
        for path in new_sources:
            text = read(path)
            for word in forbidden:
                self.assertNotIn(word, text.lower() if word.isascii() else text,
                                 f"{path.name} 含身份词")
        start = self.css.index("/* ---- 自定义模式工具选择浮窗")
        for word in forbidden:
            block = self.css[start:]
            self.assertNotIn(word, block.lower() if word.isascii() else block,
                             "ui-console.css 浮窗样式含身份词")
        chunks = picker_chunk(self.html) + custom_box_chunk(self.html)
        for word in forbidden:
            self.assertNotIn(word, chunks.lower() if word.isascii() else chunks,
                             "ui.html 浮窗/入口含身份词")

    def test_files_stay_within_line_limit(self):
        for path in (CORE, PICKER, SURFACE, DICT, CSS, Path(__file__)):
            lines = read(path).splitlines()
            self.assertLessEqual(len(lines), 600, f"{path.name} 超过 600 行")

    def test_new_scripts_pass_node_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node 不在 PATH，跳过 JS 语法检查")
        for path in (CORE, PICKER, SURFACE, DICT):
            proc = subprocess.run([node, "--check", str(path)],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, path.name + "\n" + proc.stderr)


if __name__ == "__main__":
    unittest.main()
