# -*- coding: utf-8 -*-
"""buildSystem 显式可调（高级接管）+ 控制台「高级采样」粗体。

约定：
- buildSystem 可以显式调整（设置里完全接管），但操作者**一改就要弹警告**；
- 控制台「高级采样」要和「采样参数」一样是粗体。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = (ROOT / "web" / "assets" / "chat" / "core.js").read_text(encoding="utf-8")
PURE = (ROOT / "web" / "assets" / "chat" / "pure.js").read_text(encoding="utf-8")
SEND = (ROOT / "web" / "assets" / "chat" / "send.js").read_text(encoding="utf-8")
# markup 已拆到 settings-markup.js（先加载），handlers 仍在 events-settings.js；静态守卫读两段合并文本。
SETTINGS = ((ROOT / "web" / "assets" / "chat" / "settings-markup.js").read_text(encoding="utf-8") + "\n" +
            (ROOT / "web" / "assets" / "chat" / "events-settings.js").read_text(encoding="utf-8"))
FILL = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")


class BuildSystemOverrideTest(unittest.TestCase):
    def test_defaults_exist_and_default_off(self):
        self.assertIn("sysOverride: false", CORE)
        self.assertIn('sysOverrideText: ""', CORE)

    def test_pure_helper_and_export(self):
        self.assertIn("function systemOverride(settings)", PURE)
        self.assertIn("window.systemOverride = systemOverride;", PURE)

    def test_build_system_uses_the_override(self):
        self.assertIn("async function buildSystem(ignoreOverride)", SEND)
        self.assertIn("systemOverride(state.settings)", SEND)
        self.assertIn("if (forced !== null) return forced;", SEND)

    def test_settings_dialog_fields(self):
        for el in ("sSysAdv", "sSysOverride", "sSysOverrideText", "sSysFill"):
            self.assertIn('id="%s"' % el, SETTINGS, el)
        # 默认折叠；展开时文本框里给当前 buildSystem 预览（约定）
        self.assertNotIn('id="sSysAdv" open', SETTINGS)
        self.assertIn('id="sSysAdv">', SETTINGS)
        self.assertIn("buildSystem（高级）", SETTINGS)
        self.assertIn("警告：开启接管后", SETTINGS)
        self.assertIn("未勾选时这里显示的是当前 buildSystem 预览", SETTINGS)

    def test_save_warns_and_aborts(self):
        # 警告必须在真正写盘之前；取消 = 直接 return，不关闭、不保存
        warn = SETTINGS.index("警告：接管 buildSystem")
        save = SETTINGS.index("save(); syncSkinCfg()")
        self.assertLess(warn, save)
        self.assertIn("if (!ok) return;", SETTINGS)
        # 未勾选时文本框只是预览：不弹警告，也不把预览写进配置
        self.assertIn("if (nextOn && (!prevOn || nextText !== prevText)) {", SETTINGS)
        self.assertIn("sysOverrideText: nextOn ? nextText : prevText,", SETTINGS)
        self.assertIn("s.sysOverride = draft.sysOverride;", SETTINGS)
        self.assertIn("s.sysOverrideText = draft.sysOverrideText;", SETTINGS)

    def test_section_prefills_current_build_system(self):
        # 展开 / 打开设置时异步填入当前 buildSystem，便于少量修改；改过就不覆盖
        self.assertIn("async function fillSysPreview()", SETTINGS)
        self.assertIn("if (!el || !state.settings || state.settings.sysOverride) return;", SETTINGS)
        self.assertIn('if (el.dataset.dirty === "1") return;', SETTINGS)
        self.assertIn("const text = await buildSystem(true);", SETTINGS)
        self.assertIn("fillSysPreview();", SETTINGS)
        self.assertIn('sSysAdv.addEventListener("toggle"', SETTINGS)

    def test_fill_button_previews_the_built_prompt(self):
        self.assertIn('const sSysFillBtn = $("sSysFill")', SETTINGS)
        self.assertIn("sSysFillBtn.onclick", SETTINGS)
        self.assertIn("buildSystem(true)", SETTINGS)
        self.assertIn('$("sSysOverrideText").value = text', SETTINGS)

    def test_fill_settings_restores_saved_values(self):
        self.assertIn('$("sSysOverride").checked = !!s.sysOverride;', FILL)
        self.assertIn('$("sSysOverrideText").value = s.sysOverrideText || "";', FILL)

    def test_section_has_breathing_room(self):
        # 实测反馈：按钮和下面「显示行首缩进」贴太紧；默认展开后要和上下字段分开
        self.assertIn("#sSysAdv{margin:8px 0 18px}", CSS)
        self.assertIn("#sSysAdv .rowline{margin-top:10px}", CSS)

    def test_i18n_strings_exist(self):
        for zh in ("buildSystem（高级）", "完全接管 buildSystem",
                   "填入当前 buildSystem 输出", "当前 buildSystem 输出为空",
                   "未勾选时这里显示的是当前 buildSystem 预览，修改不会生效；勾选「完全接管」后以它为基础改写。",
                   "警告：接管 buildSystem 会跳过工作区、工具和长文分章等内置提示，文件工具可能找不到路径或行为异常。\\n\\n确定保存？"):
            self.assertIn('"%s"' % zh, I18N, zh)

    def test_bubble_disables_synthetic_bold_and_uses_geometric_precision(self):
        # X-06：Linux 合成粗体/栅格化下中文字形局部叠画；关掉浏览器合成粗体，用几何精度排字。
        self.assertIn("font-synthesis:none;text-rendering:geometricPrecision", CSS)

    def test_bubble_allows_italic_synthesis_for_chinese_emphasis(self):
        # 渲染测试：中文字体没有 italic 字型；父级关闭合成粗体时只给 em 放开 style 合成，
        # 让 *中文斜体* / ***中文粗斜体*** 真正倾斜，同时不恢复合成粗体。
        self.assertIn(".bub em{font-synthesis:style}", CSS)
        self.assertIn("font-synthesis:none;text-rendering:geometricPrecision", CSS)

    def test_inline_code_does_not_break_identifiers(self):
        # 渲染测试 1.4：超长行内标识符整体换行，不在中间断开。
        self.assertIn(".bub :not(pre) > code", CSS)
        self.assertIn("white-space:nowrap", CSS)

    def test_conversation_busy_spinner_style(self):
        self.assertIn(".conv .conv-busy", CSS)
        self.assertIn("@keyframes conv-spin", CSS)

    def test_workspace_settings_no_delete_button(self):
        self.assertNotIn('id="sDelete"', SETTINGS)
        self.assertNotIn('id="sDelete"', I18N)
        self.assertNotIn("删除当前工作区", SETTINGS)
        self.assertNotIn("删除当前工作区", I18N)



if __name__ == "__main__":
    unittest.main()
