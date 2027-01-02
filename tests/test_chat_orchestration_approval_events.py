# -*- coding: utf-8 -*-
"""聊天页编排审批事件：worker 审批归属映射与事件动态日志守卫。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
V2 = (CHAT / "agent-events-v2.js").read_text(encoding="utf-8")
RENDER = (CHAT / "agent-render.js").read_text(encoding="utf-8")
I18N = (CHAT / "i18n.js").read_text(encoding="utf-8")


class ChatOrchestrationApprovalEventsTest(unittest.TestCase):
    def test_events_v2_maps_worker_approval_with_agent_attribution(self):
        self.assertIn('if (type === "tool.approval")', V2)
        self.assertIn('if (data.agent_id && data.agent_id !== "root") approval.agentId', V2)
        self.assertIn('ticket: String(data.ticket || "")', V2)
        self.assertIn('risks: Array.isArray(data.risks) ? data.risks.slice() : []', V2)

    def test_render_fallback_and_log_keep_worker_owner(self):
        self.assertIn("if (data.agent_id && data.agent_id !== \"root\") approvalAction.agentId", RENDER)
        self.assertIn("eventLog.push({ agent: action.agentId", RENDER)
        self.assertIn("等待审批：{name}…", RENDER)
        # 日志文案沿用聊天页已有词条，不新增未翻译的 key
        self.assertIn('"等待审批：{name}…":', I18N)

    def test_approval_still_goes_through_confirm_dialog(self):
        """聊天页的审批决定仍走 approveTool 弹窗 + /api/tools/confirm/decide。"""
        self.assertIn("window.approveTool(action.name, action.arguments || {}, action)", RENDER)
        self.assertIn('"/api/tools/confirm/decide"', RENDER)
        block = RENDER[RENDER.index("} else if (action.kind === \"approval\")"):
                       RENDER.index("} else if (action.kind === \"usage\")")]
        self.assertIn("void handleAgentApproval(action);", block)
        self.assertNotIn("allow = true", block)

    def test_no_identity_wording_in_new_approval_snippet(self):
        snippet = RENDER[RENDER.index("} else if (action.kind === \"approval\")"):
                         RENDER.index("} else if (action.kind === \"usage\")")]
        self.assertNotIn("\u7528\u6237", snippet)
        self.assertNotIn("user", snippet.lower())
        # 新增映射行不夹带身份词；其余既有模块用词不在本条检查范围
        start = V2.index('if (type === "tool.approval")')
        end = V2.index("if (type === \"model.usage\")", start)
        added = V2[start:end]
        self.assertNotIn("\u7528\u6237", added)
        self.assertNotIn("user", added.lower())


if __name__ == "__main__":
    unittest.main()
