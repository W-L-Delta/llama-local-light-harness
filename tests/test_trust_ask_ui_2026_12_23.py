# -*- coding: utf-8 -*-
"""信任 UI：T1–T4 + 自定义，旧询问模式不再出现在控制台。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
TRUST = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")
RENDER_CARD = (ROOT / "panel" / "assets" / "ui" / "render-card.js").read_text(encoding="utf-8")
NEW_TRUST = (ROOT / "panel" / "assets" / "ui" / "render-card-trust.js").read_text(encoding="utf-8")


class ConsoleTrustLevelsTest(unittest.TestCase):
    def test_four_levels_and_custom(self):
        for level in ("t1", "t2", "t3", "t4", "custom"):
            self.assertIn(f'data-trust="{level}"', UI)
        for old in ("conservative", "standard", "lenient"):
            self.assertNotIn(f'data-trust="{old}"', UI)
        self.assertNotIn('id="trustAsk"', UI)
        self.assertNotIn('id="trustAskRow"', UI)
        self.assertNotIn("trustAskSeq", TRUST)
        self.assertNotIn("确认Never", TRUST)

    def test_custom_has_baseline_and_per_tool_limits(self):
        start = UI.index('<div id="trustCustom"')
        end = UI.index('</div>\n    </div>', start)
        block = UI[start:end]
        self.assertIn('id="trustBase"', block)
        self.assertIn('id="trustLimits"', block)
        self.assertIn('id="trustSave"', block)
        self.assertIn("trust_base", TRUST)
        self.assertIn("payload.trust_base = base || \"t2\";", TRUST)
        self.assertIn("payload.limits = overrides || {};", TRUST)
        self.assertIn("Object.assign({}, trustBaseLimits(draft.base), draft.overrides)", TRUST)

    def test_old_ask_modes_and_labels_removed(self):
        for old in ("同类问一次", "只问高危", "从不询问（仅越界会问）", "每次必问"):
            self.assertNotIn(old, UI)
        self.assertNotIn("trust_ask", TRUST)


class NewCardTrustTest(unittest.TestCase):
    def test_new_card_has_t_levels_and_rounds(self):
        for level in ("t1", "t2", "t3", "t4", "custom"):
            self.assertIn(f'<option value="{level}"', RENDER_CARD)
        self.assertIn('id="nmMaxRounds"', RENDER_CARD)
        self.assertIn('id="nmMaxRoundsHelp"', RENDER_CARD)
        self.assertNotIn('id="nmTrustAsk"', RENDER_CARD)
        self.assertNotIn("trustAskEl", NEW_TRUST)

    def test_new_card_rounds_follow_suggestion_once_and_track_touch(self):
        self.assertIn("autoRounds = Number(j.max_rounds) || 24;", NEW_TRUST)
        self.assertIn("if (roundsEl && !roundsTouched) roundsEl.value = String(autoRounds);", NEW_TRUST)
        self.assertIn("roundsTouched = true;", NEW_TRUST)
        self.assertNotIn("applyPresetAsk", NEW_TRUST)


if __name__ == "__main__":
    unittest.main()
