# -*- coding: utf-8 -*-
"""聊天设置弹窗：四栏模块布局 + 全局默认背景（设置兜底、模型卡覆盖、清除回主题渐变）。"""
import unittest
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 设置弹窗源码 = markup（settings-markup.js，先加载）+ handlers（events-settings.js）。
EV = ((ROOT / "web" / "assets" / "chat" / "settings-markup.js").read_text(encoding="utf-8") + "\n" +
      (ROOT / "web" / "assets" / "chat" / "events-settings.js").read_text(encoding="utf-8"))
SET = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
CORE = (ROOT / "web" / "assets" / "chat" / "core.js").read_text(encoding="utf-8")
SKINS = (ROOT / "web" / "assets" / "chat" / "skins.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "chat-layout.css").read_text(encoding="utf-8")
TAB_JS = (ROOT / "panel" / "assets" / "ui" / "settings-tabs.js").read_text(encoding="utf-8")
TAB_CSS = (ROOT / "panel" / "assets" / "ui" / "settings-tabs.css").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
CHAT_MAIN = (ROOT / "web" / "assets" / "chat" / "main.js").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
TOOLTIP = (ROOT / "web" / "assets" / "chat" / "tooltip.js").read_text(encoding="utf-8")


def module(cid: str, next_id: str | None) -> str:
    start = EV.index(f'id="{cid}"')
    end = EV.index(f'id="{next_id}"', start) if next_id else EV.index("</div>\n    </div>\n    <div class=\"dlg-f\">", start)
    return EV[start:end]


class SettingsFourModulesTest(unittest.TestCase):
    def test_four_titled_modules_in_order(self):
        grid = EV.index('<div class="set-grid">')
        order = [EV.index(f'id="{x}"', grid) for x in ("setPersonal", "setFiles", "setDisplay", "setHarness")]
        self.assertEqual(order, sorted(order))
        for key in ("个性化", "文件选取", "显示设置", "harness设置"):
            self.assertIn(f'<h3 class="set-mod-title" data-i18n="{key}">', EV)
            self.assertIn(f'"{key}":', I18N)

    def test_fields_belong_to_the_requested_modules(self):
        expected = {
            "setPersonal": ("setFiles", ["sUserName", "sUserAvatarImg", "sAccent", "sAccentColor", "sBgImage", "btnBgImage", "btnBgImageReset"]),
            "setFiles": ("setDisplay", ["sLlamaExe", "sPickLlama", "sScanLlama", "sRootFolder", "sMigrateLegacy"]),
            "setDisplay": ("setHarness", ["sLang", "sShowSpaces", "sTextOutline", "sStream", "sScrollReply"]),
            "setHarness": (None, ["sSystem", "sSysAdv", "sSysOverride", "sSysOverrideText", "sToolLevel"]),
        }
        for cid, (nxt, ids) in expected.items():
            chunk = module(cid, nxt)
            for ident in ids:
                self.assertIn(f'id="{ident}"', chunk, f"{ident} 应在 {cid}")

    def test_compact_tabbed_css_and_independent_scroll(self):
        self.assertIn("#settingsMask .settings-dlg { width: min(560px, 100%);", TAB_CSS)
        self.assertIn("max-height: 86vh;", TAB_CSS)
        self.assertIn("#settingsMask .set-tabs { display: flex;", TAB_CSS)
        self.assertIn("#settingsMask.set-tabs-ready .set-grid { display: flex; flex: 1; flex-direction: column; min-height: 0; }", TAB_CSS)
        self.assertIn("#settingsMask.set-tabs-ready .set-mod { display: none; flex: 1; min-width: 0; min-height: 0; overflow-y: auto;", TAB_CSS)
        self.assertIn("#settingsMask.set-tabs-ready .set-mod.is-active { display: block; }", TAB_CSS)
        self.assertNotIn("grid-template-columns: repeat(4,", CSS)
        self.assertIn(".set-mod { min-width: 0; padding: 13px 14px 12px; border: 1px solid var(--line); border-radius: 14px;", CSS)
        self.assertIn("function show(id, focus)", TAB_JS)
        self.assertIn("panel.hidden = !selected;", TAB_JS)
        self.assertIn("panel.dataset.tabScroll", TAB_JS)
        for target in ("setPersonal", "setFiles", "setDisplay", "setHarness"):
            self.assertIn(f"{target}:", TAB_JS)
        self.assertIn('id = "setTab" + id.slice(3)', TAB_JS)
        self.assertIn('tab.setAttribute("data-set-tab", id)', TAB_JS)
        self.assertIn('bar.setAttribute("role", "tablist")', TAB_JS)
        self.assertIn('panel.setAttribute("role", "tabpanel")', TAB_JS)
        self.assertIn("if (window.TLHSettingsTabs) window.TLHSettingsTabs.init(setMask);", EV)
        self.assertIn('import "../../ui-assets/ui/settings-tabs.js";', CHAT_MAIN)
        self.assertLess(CHAT_MAIN.index('import "../../ui-assets/ui/settings-tabs.js";'),
                        CHAT_MAIN.index('import "./events-settings.js";'))
        self.assertIn('<link rel="stylesheet" href="/ui-assets/ui/settings-tabs.css">', CHAT_HTML)

    def test_noncritical_hints_are_folded_into_help_dots(self):
        self.assertGreaterEqual(EV.count('class="help-dot"'), 12)
        self.assertIn(".help-dot {", TAB_CSS)
        self.assertIn('data-i18n-title="仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。"', EV)
        self.assertNotIn('<div class="hintx" data-i18n="仅用于界面显示：', EV)
        self.assertIn('data-i18n="警告：开启接管后，工作区说明、工具等内置提示都会被替换；文件工具可能找不到路径或行为异常。"', EV)


class GlobalBackgroundTest(unittest.TestCase):
    def test_default_settings_and_skin_config_carry_background_rev(self):
        self.assertIn('accentColor: "", background: "",', CORE)
        # 外观预览层：accent/accentColor 有预览值就覆盖已保存值；背景预览期间不暴露已保存 rev。
        self.assertIn('const pv = window.__appearancePreview || null;', CORE)
        self.assertIn('accent: hasPv("accent") ? pv.accent : (st.accent || "")', CORE)
        self.assertIn('accentColor: hasPv("accentColor") ? pv.accentColor : (st.accentColor || "")', CORE)
        self.assertIn('background: previewBg ? "" : (st.background || "")', CORE)

    def test_skin_precedence_model_override_over_global_default_over_none(self):
        a = SKINS.index("const appearancePreview = window.__appearancePreview")
        b = SKINS.index("// 原生控件", a)
        block = SKINS[a:b]
        self.assertIn("appearancePreview.backgroundDataUrl", block)
        self.assertIn('role=__default__&rev=" + encodeURIComponent(cfg.background)', block)
        self.assertIn("/api/model-background?role=", block)
        # 模型卡背景 > 设置弹窗预览的 data URL > 已保存的全局默认背景
        self.assertLess(block.index("custom.bg"), block.index("previewBg || (cfg.background"))

    def test_settings_upload_preview_and_clear_use_reserved_global_role(self):
        # 上传/清除只写预览层（不写 state.settings / 不立刻 POST）；保存时才按保留角色 __default__ 提交。
        self.assertIn('setAppearancePreview({ backgroundDataUrl: dataUrl, backgroundCleared: false });', EV)
        self.assertIn('setAppearancePreview({ backgroundDataUrl: "", backgroundCleared: true });', EV)
        self.assertIn('if (pv.backgroundDataUrl || pv.backgroundCleared) {', EV)
        self.assertIn('role: "__default__", background: dataUrl', EV)
        self.assertIn('role: "__default__", clear: true', EV)
        self.assertIn('s.background = bgCleared ? "" : ((j.look && j.look.bg) || "");', EV)
        self.assertNotIn('state.settings.background = (j.look && j.look.bg) || ""', EV,
                         "上传不能立刻改 state.settings.background")
        # 关闭/打开设置都重置预览；保存失败提示且保留预览可重试
        self.assertIn('resetAppearancePreview();', EV)
        self.assertIn('$("sBgHint").textContent = I18N.t("保存失败：{msg}", { msg });', EV)
        self.assertIn('toast(I18N.t("保存失败：{msg}", { msg }));', EV)
        # 设置弹窗的背景预览图/提示优先显示预览层，否则显示已保存 rev。
        self.assertIn('bgImg.src = "/api/model-background?role=__default__&rev=" + encodeURIComponent(s.background)', SET)
        self.assertIn('bgImg.src = pv.backgroundDataUrl;', SET)
        self.assertIn('else if (pvClear || !s.background)', SET)
        self.assertIn('if (pvUpload) bgHint.textContent = I18N.t("已选择背景图（保存后生效）");', SET)
        self.assertIn('else if (pvClear) bgHint.textContent = I18N.t("已清除背景图（保存后生效）");', SET)
        self.assertIn('else bgHint.textContent = s.background ? I18N.t("已设置自定义背景") : I18N.t("未设置：使用主题渐变");', SET)
        self.assertIn('window.__appearancePreview = null;', SET)
        self.assertIn('syncSkinCfg();', EV)
        self.assertIn('updateDefaultBackgroundUI();', EV)
        self.assertNotIn('syncSkinCfg();\n      fillSettings();', EV, "上传/清除背景不能整表 fillSettings 覆盖未保存草稿")
        self.assertIn('function updateDefaultBackgroundUI()', SET)
        for key in ("背景图", "未设置：使用主题渐变", "已设置自定义背景",
                    "已选择背景图（保存后生效）", "已清除背景图（保存后生效）",
                    "背景图已更新", "已清除背景图",
                    "全局默认聊天背景；模型卡单独设置的背景优先，未设置时用这里的兜底图。"):
            self.assertIn(f'"{key}":', I18N, key)


class ChatHelpPinTest(unittest.TestCase):
    """聊天设置问号圆框：可点击/键盘固定、再次点击/点外部/Esc 收起，且不误关设置弹窗。"""

    def test_every_help_dot_is_a_keyboard_button(self):
        spans = re.findall(r'<span class="help-dot"[^>]*>', EV)
        self.assertGreaterEqual(len(spans), 12)
        self.assertIn("const HD = ", EV)
        self.assertIn('role="button"', EV)
        self.assertIn('tabindex="0"', EV)
        self.assertIn('aria-expanded="false"', EV)
        self.assertIn("data-i18n-' + 'aria-label=\"' + I18N.t(\"说明\")", EV)
        for tag in spans:
            self.assertIn("${HD}", tag, f"问号圆框应共用 HD 属性：{tag[:80]}")
            self.assertIn('title="', tag)
            self.assertIn('data-i18n-title="', tag)

    def test_help_pin_styles_and_translation_exist(self):
        self.assertIn('.help-dot:hover, .help-dot[aria-expanded="true"]', TAB_CSS)
        self.assertIn(".help-dot:focus-visible {", TAB_CSS)
        self.assertIn("cursor: pointer;", TAB_CSS)
        self.assertIn('"说明": "Help",', I18N)

    def test_tooltip_pins_and_escaped_from_settings_dialog(self):
        self.assertIn("function togglePinned(el)", TOOLTIP)
        self.assertIn("function hideTooltip(all)", TOOLTIP)
        self.assertIn("if (all !== true) return;", TOOLTIP)
        self.assertIn('closest(".help-dot")', TOOLTIP)
        self.assertIn('document.addEventListener("click", (e) => {', TOOLTIP)
        self.assertIn('e.key === "Escape"', TOOLTIP)
        self.assertIn('e.key !== "Enter" && e.key !== " "', TOOLTIP)
        self.assertIn("e.stopPropagation();", TOOLTIP)
        self.assertIn("window.hideTooltip = hideTooltip;", TOOLTIP)
        # 设置弹窗关闭时连固定说明一起收起，避免浮层遗留在页面上。
        start = EV.index("const setClose = () => {")
        close_block = EV[start:EV.index("// Esc 关闭设置弹窗", start)]
        self.assertIn("window.hideTooltip?.(true);", close_block)
        self.assertLess(close_block.index("hideTooltip"),
                        close_block.index('setMask.style.display = "none";'))


if __name__ == "__main__":
    unittest.main()
