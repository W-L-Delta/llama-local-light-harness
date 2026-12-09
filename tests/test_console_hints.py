# -*- coding: utf-8 -*-
"""控制台一次性提示（审计 S6）：没设 [panel] token 时提醒一次，不阻断使用。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDER = (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8")
I18N_EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")


class TokenHintTest(unittest.TestCase):
    def test_hint_exists_and_is_one_shot(self):
        self.assertIn("function tokenHintOnce(", RENDER)
        self.assertIn('localStorage.getItem("tlh-no-token-hint")', RENDER)
        self.assertIn('localStorage.setItem("tlh-no-token-hint", "1")', RENDER)

    def test_hint_skips_when_token_is_set(self):
        block = RENDER[RENDER.index("function tokenHintOnce("):]
        block = block[:block.index("\n  }") + 4]
        self.assertIn("!d.auth || d.auth.enabled", block)

    def test_hint_has_english_text(self):
        self.assertIn('"未设置访问口令', I18N_EN)

    def test_hint_is_wired_into_refresh(self):
        self.assertIn("tokenHintOnce(d)", RENDER)


if __name__ == "__main__":
    unittest.main()
