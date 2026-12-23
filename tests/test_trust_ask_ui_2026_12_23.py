# -*- coding: utf-8 -*-
"""「询问」下拉不再只在自定义档出现（控制台模型权限卡 + 新建卡弹窗）。

用户反馈：截图里的「询问 [只问高危]」应该放到外面来，现在只有自定义档能调。
- 控制台：下拉移到 #trustCustom 外，任何等级可见；预设档改 ask 走 ask-only 保存。
- 新建卡弹窗：nmTrustAsk 同样移出 nmTrustCustom，随信任档同步默认/可覆盖。
- 后端语义（trust_policy / set_trust / /api/models/new）见 test_trust_ask_override_2026_12_23.py。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
CSS = (ROOT / "panel" / "assets" / "ui.css").read_text(encoding="utf-8")
TRUST = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")
RENDER_CARD = (ROOT / "panel" / "assets" / "ui" / "render-card.js").read_text(encoding="utf-8")
NEW_TRUST = (ROOT / "panel" / "assets" / "ui" / "render-card-trust.js").read_text(encoding="utf-8")
EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en-console.js").read_text(encoding="utf-8")


class ConsoleAskOutsideCustomTest(unittest.TestCase):
    def test_ask_select_is_outside_trust_custom(self):
        start = UI.index('<div id="trustCustom"')
        end = UI.index('<div class="trust-tools">', start)
        custom_block = UI[start:end]
        self.assertIn('id="trustLimits"', custom_block)
        self.assertIn('id="trustSave"', custom_block)
        self.assertNotIn("trustAsk", custom_block, "询问下拉不能再藏在 #trustCustom 里")
        ask_row = UI.index('id="trustAskRow"')
        self.assertLess(ask_row, start, "询问行应在自定义档/限额区之前")

    def test_ask_row_has_label_and_style(self):
        self.assertIn('<div class="trust-tools" id="trustAskRow">', UI)
        self.assertIn('data-i18n="询问"', UI)
        self.assertIn("#trustAskRow { margin-top: 8px; }", CSS)
        self.assertIn("#trustAskRow select { width: 150px; }", CSS)

    def test_render_always_syncs_ask_and_preset_has_no_custom_block(self):
        self.assertIn('$("#trustAsk").value = ask;', TRUST)
        self.assertIn('const askOverridden = baseLevel !== "custom" && ask !== presetAsk;', TRUST)
        self.assertIn('$("#trustCustom").style.display = level === "custom" ? "flex" : "none";', TRUST)
        self.assertIn("if (level === \"custom\") renderLimitInputs(limits);", TRUST)

    def test_preset_ask_change_saves_ask_only(self):
        self.assertIn("async function setAsk(ask)", TRUST)
        self.assertIn("body: JSON.stringify({ model: state.selected, ask })", TRUST)
        self.assertIn("await setAsk(want);", TRUST)
        self.assertIn("trustAskSeq", TRUST)
        # 只在非自定义分支自动保存；自定义仍走草稿 + 保存按钮
        self.assertIn("if (m && m.trust === \"custom\")", TRUST)
        self.assertIn("trustDraft.ask = askEl.value;", TRUST)

    def test_new_ask_toast_is_translated(self):
        self.assertIn('T("询问策略已改：{ask}"', TRUST)
        self.assertIn('"询问策略已改：{ask}": "Ask policy set: {ask}"', EN)


class NewCardAskOutsideCustomTest(unittest.TestCase):
    def test_new_card_ask_select_always_visible(self):
        self.assertIn('id="nmTrustAsk"', RENDER_CARD)
        self.assertNotIn("nmTrustCustom", RENDER_CARD, "新建卡弹窗不再用 custom-only 容器包住 ask")
        self.assertIn('esc(T("询问"))', RENDER_CARD, "新建卡也应有「询问」标签")
        self.assertIn('<select id="nmTrustAsk">', RENDER_CARD)

    def test_new_card_ask_follows_trust_preset_and_tracks_touch(self):
        self.assertNotIn("trustCustomEl", NEW_TRUST)
        self.assertIn("applyPresetAsk", NEW_TRUST)
        self.assertIn("askTouched", NEW_TRUST)
        self.assertIn("if (!askTouched) applyPresetAsk(trustSel.value);", NEW_TRUST)
        self.assertIn("askTouched = false;\n      applyPresetAsk(v);", NEW_TRUST)
        self.assertIn("if (trustAskEl.value === \"never\" && !confirmNever())", NEW_TRUST)
        self.assertIn("trustAskEl.value = lastAsk;", NEW_TRUST)


if __name__ == "__main__":
    unittest.main()
