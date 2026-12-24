# -*- coding: utf-8 -*-
"""真浏览器验证草稿清理：发送后旧内容不能经重启/删会话/加载回流到输入框。

覆盖以下回归场景：
- 输入后等防抖保存 → 发送 → 回合结束：输入框/内存/服务端草稿都为空；
- 删除另一个空会话（会 applyDraft，修复前把旧文本填回输入框）→ 输入框仍为空；
- 硬重载（重启等价）→ 已发送内容不回到输入框；
- 发送中重新输入下一条：新草稿保留，回合结束后重启仍在（服务端不误清）。
"""
import json
import sys
import unittest
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase, answer_round
except ImportError:  # discover -s tests 时测试目录在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase, answer_round


class BrowserDraftSmokeCase(BrowserSmokeBase):
    def test_draft_cleared_after_send_and_not_restored(self):
        chunks = [{"choices": [{"delta": {"content": f"第二段{i}"}}]} for i in range(10)]
        chunks.append({"choices": [{"delta": {"content": "DRAFT-SECOND-END"}}]})
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[answer_round("DRAFT-ANSWER-1"), chunks], delay=0.12)
        # 额外造一个空会话 c2，用于“删别的会话会 applyDraft”的复现步骤
        idx_path = self.data / "chat-sessions.json"
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
        idx["workspaces"][0]["convs"] = [
            {"id": "c1", "title": "草稿测试", "model": "qwen"},
            {"id": "c2", "title": "另一个会话", "model": "qwen"},
        ]
        idx["activeConv"] = "c1"
        idx_path.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")

        payload = self._run_smoke("draft", "/chat")
        sent = "DRAFT-SENT-12345"
        next_draft = "NEXT-DRAFT-456"

        self.assertTrue(payload.get("turn1Done"), payload)
        self.assertEqual((payload.get("afterTyping") or {}).get("input"), sent)
        self.assertEqual((payload.get("afterTyping") or {}).get("serverDraft"), sent,
                         "输入防抖应先把草稿保存到服务端")
        after_turn = payload.get("afterTurn") or {}
        self.assertEqual(after_turn.get("input"), "", after_turn)
        self.assertEqual(after_turn.get("convDraft"), "", "发送后内存草稿应为空")
        self.assertEqual(after_turn.get("serverDraft"), "", "提问落库时应一并清掉旧草稿")
        self.assertEqual(after_turn.get("msgs"), 2, after_turn)

        after_del = payload.get("afterDeleteOther") or {}
        self.assertTrue(payload.get("deleteSettled"), "删除另一个会话应在超时内落盘")
        self.assertEqual(after_del.get("convs"), ["c1"], after_del)
        self.assertEqual(after_del.get("input"), "", "删别的会话后旧文本不能回到输入框")
        self.assertEqual(after_del.get("convDraft"), "", after_del)

        after_reload = payload.get("afterReload") or {}
        self.assertEqual(after_reload.get("input"), "", "重启/硬重载后不能恢复已发送内容")
        self.assertEqual(after_reload.get("convDraft"), "", after_reload)
        self.assertEqual(after_reload.get("serverDraft"), "", after_reload)
        self.assertEqual(after_reload.get("msgs"), 2, after_reload)

        self.assertTrue(payload.get("started2"), "第二轮应已开始（供发送中输入）")
        self.assertTrue(payload.get("turn2Done"), payload)
        typed = payload.get("afterTypingDuringSend") or {}
        self.assertEqual(typed.get("input"), next_draft, "发送中重新输入的新内容不能被清掉")
        self.assertEqual(typed.get("convDraft"), next_draft, typed)
        self.assertEqual(typed.get("serverDraft"), next_draft, "服务端不应误清发送中重新输入的新草稿")

        reloaded = payload.get("afterReloadWithNewDraft") or {}
        self.assertEqual(reloaded.get("input"), next_draft, "未发送的新草稿重启后应保留")
        self.assertEqual(reloaded.get("convDraft"), next_draft, reloaded)
        self.assertEqual(reloaded.get("serverDraft"), next_draft, reloaded)
        self.assertEqual(payload.get("clientErrors"), [], payload.get("clientErrors"))


if __name__ == "__main__":
    unittest.main()
