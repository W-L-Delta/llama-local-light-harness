# -*- coding: utf-8 -*-
"""聊天设置弹窗：四栏模块布局 + 全局默认背景（设置兜底、模型卡覆盖、清除回主题渐变）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 设置弹窗源码 = markup（settings-markup.js，先加载）+ handlers（events-settings.js）。
EV = ((ROOT / "web" / "assets" / "chat" / "settings-markup.js").read_text(encoding="utf-8") + "\n" +
      (ROOT / "web" / "assets" / "chat" / "events-settings.js").read_text(encoding="utf-8"))
SET = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
CORE = (ROOT / "web" / "assets" / "chat" / "core.js").read_text(encoding="utf-8")
SKINS = (ROOT / "web" / "assets" / "chat" / "skins.js").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "assets" / "chat-layout.css").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")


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

    def test_four_column_responsive_css_with_module_borders(self):
        self.assertIn(".set-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));", CSS)
        self.assertIn(".set-mod { min-width: 0; padding: 13px 14px 12px; border: 1px solid var(--line); border-radius: 14px;", CSS)
        self.assertIn("@media (max-width: 1180px)", CSS)
        self.assertIn("grid-template-columns: repeat(2, minmax(0, 1fr));", CSS)
        self.assertIn("@media (max-width: 680px)", CSS)
        self.assertIn("#settingsMask .settings-dlg { width: min(1420px, 100%);", CSS)


class GlobalBackgroundTest(unittest.TestCase):
    def test_default_settings_and_skin_config_carry_background_rev(self):
        self.assertIn('accentColor: "", background: "",', CORE)
        self.assertIn('background: st.background || ""', CORE)

    def test_skin_precedence_model_override_over_global_default_over_none(self):
        a = SKINS.index("const imageUrl = custom.bg")
        b = SKINS.index("// 原生控件", a)
        block = SKINS[a:b]
        self.assertIn('role=__default__&rev=" + encodeURIComponent(cfg.background)', block)
        self.assertLess(block.index("custom.bg"), block.index("cfg.background"))
        self.assertIn("/api/model-background?role=", block)

    def test_settings_upload_preview_and_clear_use_reserved_global_role(self):
        self.assertIn('role: "__default__", background: dataUrl', EV)
        self.assertIn('role: "__default__", clear: true', EV)
        self.assertIn('bgImg.src = "/api/model-background?role=__default__&rev=" + encodeURIComponent(s.background)', SET)
        self.assertIn('s.background ? I18N.t("已设置自定义背景") : I18N.t("未设置：使用主题渐变")', SET)
        self.assertIn('state.settings.background = (j.look && j.look.bg) || ""', EV)
        self.assertIn('state.settings.background = ""', EV)
        self.assertIn('syncSkinCfg();', EV)
        self.assertIn('updateDefaultBackgroundUI();', EV)
        self.assertNotIn('syncSkinCfg();\n      fillSettings();', EV, "上传/清除背景不能整表 fillSettings 覆盖未保存草稿")
        self.assertIn('function updateDefaultBackgroundUI()', SET)
        for key in ("背景图", "未设置：使用主题渐变", "已设置自定义背景", "背景图已更新", "已清除背景图",
                    "全局默认聊天背景；模型卡单独设置的背景优先，未设置时用这里的兜底图。"):
            self.assertIn(f'"{key}":', I18N, key)


if __name__ == "__main__":
    unittest.main()
