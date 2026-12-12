# -*- coding: utf-8 -*-
"""权限变更提醒：进程内“上一轮签名”与 HTTP 适配层接线。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import runtime  # noqa: E402
from agent.view import SessionView  # noqa: E402
from api import agent as api_agent  # noqa: E402
from agent import events as E  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402


def view(perm="read", tools=("read",), conv="perm-c1"):
    return SessionView(
        conv=conv, perm=perm, effective_perm=perm, workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=100,
        tool_names=tools, all_tools=("read", "write"),
        tool_levels={"read": "read", "write": "write"},
    )


class PermissionNoticeTest(unittest.TestCase):
    def setUp(self):
        runtime.reset_permission_notices()

    def test_first_turn_records_then_change_notifies(self):
        self.assertEqual(runtime.permission_note_for(view("read")), "")
        note = runtime.permission_note_for(view("write", ("read", "write")))
        self.assertIn("已提升", note)
        self.assertIn("write", note)
        self.assertEqual(runtime.permission_note_for(view("write", ("read", "write"))), "")

    def test_tool_change_without_perm_change(self):
        self.assertEqual(runtime.permission_note_for(view("read", ("read",))), "")
        note = runtime.permission_note_for(view("read", ("read", "write")))
        self.assertIn("已更新", note)
        self.assertIn("新增可用工具", note)

    def test_separate_conversations_do_not_cross(self):
        runtime.permission_note_for(view("read", conv="perm-a"))
        self.assertEqual(runtime.permission_note_for(view("write", ("read", "write"), conv="perm-b")), "")


class PermissionNoticeWiringTest(unittest.TestCase):
    def test_note_is_put_into_system_message(self):
        captured = {}

        class Cap:
            def stream(self, payload, signal=None):
                captured.update(payload)
                yield StreamEnd(finish_reason="stop")

        current = view()
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": current),
            mock.patch.object(api_agent.runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": None),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: Cap()),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent.runtime, "permission_note_for",
                              lambda v: "（系统提示：权限变了）"),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
            mock.patch("agent.sessions.load_messages", lambda conv: []),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        h = mock.Mock()
        h._json.return_value = None
        h._stream_start.return_value = False
        api_agent.post_0_agent_run(h, "/api/agent/run", {"prompt": "hi"}, None)
        system = captured["messages"][0]
        self.assertEqual(system["role"], "system")
        self.assertIn("权限变了", system["content"])


if __name__ == "__main__":
    unittest.main()
