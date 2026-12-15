# -*- coding: utf-8 -*-
"""P1 修复守卫：停止取消工具、权限上限、删历史摘要点、常驻切会话、多窗口 CAS。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = (ROOT / "web" / "assets" / "chat" / "tools.js").read_text(encoding="utf-8")
POLICY = (ROOT / "web" / "assets" / "chat" / "tools-policy.js").read_text(encoding="utf-8")
MSG = (ROOT / "web" / "assets" / "chat" / "render-msg.js").read_text(encoding="utf-8")
SIDEBAR = (ROOT / "web" / "assets" / "chat" / "render-sidebar.js").read_text(encoding="utf-8")
STATE = (ROOT / "web" / "assets" / "chat" / "state.js").read_text(encoding="utf-8")


class ChatP1Test(unittest.TestCase):
    def test_stop_cancels_pending_tools(self):
        # 阶段 4：取消逻辑在服务端 loop 里（浏览器不再跑循环）
        # 2026-12-14 拆分后 run_turn 改成状态对象传参，断言跟着改成 _aborted(t.signal)
        loop = (ROOT / "panel" / "agent" / "loop.py").read_text(encoding="utf-8")
        self.assertIn("def _cancel_calls(", loop)
        self.assertIn("CANCEL_NOTE", loop)
        self.assertIn("_aborted(t.signal)", loop)
        self.assertNotIn("cancelPendingTools", TOOLS)

    def test_effective_perm_uses_card_ceiling_only(self):
        self.assertIn("function effectivePermCeiling", POLICY)
        self.assertIn("cardCeiling", POLICY)
        self.assertIn("toolCfg.level", POLICY)
        self.assertNotIn("toolCfg.ceiling", POLICY)
        self.assertIn("effectivePermCeiling()", POLICY)

    def test_delete_history_is_server_side(self):
        sessions = (ROOT / "panel" / "agent" / "sessions.py").read_text(encoding="utf-8")
        self.assertIn("/api/agent/delete", MSG)
        self.assertIn("def delete_turn(", sessions)
        self.assertNotIn("c.messages.splice(ui)", MSG, "浏览器不能再本地删消息")

    def test_pool_chat_syncs_model_id(self):
        self.assertIn("window.modelId = bound", SIDEBAR)

    def test_multi_window_cas(self):
        self.assertIn("baseUpdatedAt", STATE)
        self.assertIn("r.status === 409", STATE)
        self.assertIn("另一个窗口更新了会话", STATE)
        self.assertIn("stateSnapshot(true)", STATE)
        self.assertIn("uiOnly", STATE)


if __name__ == "__main__":
    unittest.main()
