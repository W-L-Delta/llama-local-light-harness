# -*- coding: utf-8 -*-
"""控制台改了模型卡设置，已打开的对话页要能刷新（否则一直用旧档位）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = (ROOT / "web" / "assets" / "chat" / "state.js").read_text(encoding="utf-8")
INIT = (ROOT / "web" / "assets" / "chat" / "init.js").read_text(encoding="utf-8")


class ModelCardsRefreshTest(unittest.TestCase):
    def test_refreshes_only_model_cards(self):
        self.assertIn("async function refreshModelCards()", STATE)
        self.assertIn("state.models = d.models", STATE)
        self.assertIn('apiGet("/api/state")', STATE)

    def test_exported_and_called(self):
        self.assertIn("window.refreshModelCards = refreshModelCards", STATE)
        self.assertIn("refreshModelCards();", INIT)

    def test_called_from_focus_refresh(self):
        body = INIT[INIT.index("function refreshPeripheral"):]
        self.assertIn("refreshModelCards();", body[:400])


if __name__ == "__main__":
    unittest.main()
