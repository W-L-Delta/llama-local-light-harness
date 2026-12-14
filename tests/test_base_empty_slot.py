# -*- coding: utf-8 -*-
"""base 空槽化（2026-12-13 用户要求）：base 清空后只是一个占位槽，不参与任何选择。

覆盖：
- `modelcards.card_available / available_roles / first_available_role`
- `agent.view._default_card` 跳过空槽
- 「转成普通卡」入口（`POST /api/models/promote-base` + 控制台按钮）
- 聊天下拉过滤空槽 / 文件不在磁盘上的卡
"""
import sys
import unittest
from pathlib import Path

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import view  # noqa: E402
from modelcards import available_roles, card_available, first_available_role  # noqa: E402

UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
RENDER = (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8")
ACTIONS = actions_source()
EN = (ROOT / "panel" / "assets" / "ui" / "i18n-en.js").read_text(encoding="utf-8")
CHAT_SETTINGS = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
OPS = (ROOT / "panel" / "ops.py").read_text(encoding="utf-8")
POST_SYS = (ROOT / "panel" / "api" / "post_sys.py").read_text(encoding="utf-8")

BASE = {"role": "base", "exists": False, "empty": True, "alias": ""}
ON = {"role": "qwen", "exists": True, "empty": False, "alias": "qwen3.5-9b"}
OFF = {"role": "gone", "exists": False, "empty": False, "alias": "gone"}


class CardAvailableTest(unittest.TestCase):
    def test_empty_and_missing_are_unavailable(self):
        self.assertFalse(card_available(None))
        self.assertFalse(card_available(BASE))
        self.assertFalse(card_available(OFF))
        self.assertTrue(card_available(ON))

    def test_first_available_skips_empty_base(self):
        models = {"base": BASE, "gone": OFF, "qwen": ON}
        self.assertEqual(available_roles({}, models), ["qwen"])
        self.assertEqual(first_available_role({}, models), "qwen")

    def test_no_available_returns_empty(self):
        self.assertEqual(first_available_role({}, {"base": BASE}), "")


class DefaultCardTest(unittest.TestCase):
    def test_active_empty_base_falls_to_first_available(self):
        models = {"base": BASE, "qwen": ON}
        role, card = view._default_card(models, "base")
        self.assertEqual(role, "qwen")
        self.assertTrue(card.get("exists"))

    def test_active_available_is_kept(self):
        other = {"role": "other", "exists": True, "empty": False, "alias": "other"}
        models = {"base": BASE, "qwen": ON, "other": other}
        role, _ = view._default_card(models, "other")
        self.assertEqual(role, "other")

    def test_all_empty_falls_back_to_active_for_a_clear_error(self):
        role, _ = view._default_card({"base": BASE, "x": dict(BASE, role="x")}, "base")
        self.assertEqual(role, "base")


class PromoteEntryTest(unittest.TestCase):
    def test_route_is_registered(self):
        from api import POST_ROUTES

        self.assertIn("/api/models/promote-base", POST_ROUTES)

    def test_console_has_promote_button(self):
        self.assertIn('data-promote="base"', RENDER)
        self.assertIn("/api/models/promote-base", ACTIONS)

    def test_placeholders_and_promote_labels_are_translated(self):
        for key in ("转成普通卡", "还没有模型卡 · 点「＋ 新建模型卡」添加一张",
                    "base 已转成普通卡：{role}", "转换失败：{msg}"):
            self.assertIn(f'"{key}"', EN)

    def test_empty_slots_are_hidden(self):
        # 空槽（没有模型文件的卡）不进模型列表；一张都没有时显示「还没有模型卡」
        self.assertIn(".filter((m) => !m.empty)", RENDER)
        self.assertIn("还没有模型卡 · 点「＋ 新建模型卡」添加一张", RENDER)
        self.assertNotIn('T("空卡槽")', RENDER)

    def test_apply_and_restart_skip_empty_slot(self):
        self.assertIn("card_available", OPS)
        self.assertIn("first_available_role", OPS)
        self.assertIn("card_available", POST_SYS)
        self.assertIn("first_available_role", POST_SYS)


class ChatCatalogTest(unittest.TestCase):
    def test_chat_dropdown_skips_empty_cards(self):
        self.assertIn("if (m.empty || !m.exists) return;", CHAT_SETTINGS)


if __name__ == "__main__":
    unittest.main()
