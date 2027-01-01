# -*- coding: utf-8 -*-
"""聊天页单轮上限：不超过当前模型上下文（并发槽平分），硬上限 128K。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
from core.helpers import max_tokens_cap  # noqa: E402

CHAT = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
SETTINGS = (ROOT / "web" / "assets" / "chat" / "settings.js").read_text(encoding="utf-8")
I18N = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")


class MaxTokensCapTest(unittest.TestCase):
    def test_context_and_hard_cap(self):
        self.assertEqual(max_tokens_cap(77 * 1024, 1), 77 * 1024)
        self.assertEqual(max_tokens_cap(512 * 1024, 1), 131072)
        self.assertEqual(max_tokens_cap(131072, 1), 131072)
        self.assertEqual(max_tokens_cap(0, 1), 131072)
        self.assertEqual(max_tokens_cap("bad", 1), 131072)
        self.assertEqual(max_tokens_cap(77 * 1024, 2), 39424)
        self.assertEqual(max_tokens_cap(512, 16), 32)

    def test_chat_tiers_follow_context_and_manual_max(self):
        for needle in ("ctx: Number(m.ctx) || 0", "function maxtokCapFor(model)",
                       "Math.floor(ctx / par)", "Math.min(131072",
                       "function maxtokSteps(cap)", "const out = MAXTOK_STEPS.filter((v) => v < cap);",
                       "out.push(cap)", "Math.min(v >= 16 ? v : 4096, maxtokCapFor(model))",
                       "input.max = String(cap)", 'id="maxtokHint"'):
            self.assertIn(needle, SETTINGS if needle != 'id="maxtokHint"' else CHAT, needle)
        self.assertIn('id="maxTokEdit" type="number" min="16" max="131072" step="1"', CHAT)
        self.assertIn('"请输入 16–{max} 之间的整数":', I18N)
        self.assertIn('"最多 {max}（受当前上下文限制，硬上限 128K）· 下一条消息生效，无需重启":', I18N)


if __name__ == "__main__":
    unittest.main()
