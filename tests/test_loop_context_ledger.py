# -*- coding: utf-8 -*-
"""loop 接入 ContextLedger：每轮真实 usage 进账本，实际 n_ctx 优先，摘要写消息元数据。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, delta, make_view, run,
)


class LoopContextLedgerCase(unittest.TestCase):
    def test_two_rounds_update_context_meta_with_actual_ctx_and_real_usage(self):
        view = make_view(ctx=8192, actual_ctx=16384, ctx_source="props",
                         max_tokens=512, tools_tier="t3", budget_max_total_tokens=200000)
        transport = FakeTransport([
            [delta("", "content"), StreamEnd(
                finish_reason="tool_calls", tool_calls=[call("c1")],
                usage={"prompt_tokens": 100, "completion_tokens": 20,
                       "prompt_tokens_details": {"cached_tokens": 40}})],
            [delta("答"), StreamEnd(
                finish_reason="stop",
                usage={"prompt_tokens": 150, "completion_tokens": 10})],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="fined")])
        events, _, _ = run(transport, executor=ex, session=FakeSession(),
                           view=view, tools=TOOLS)
        done = events[-1]
        ctx = done.message["meta"]["context"]
        self.assertEqual(ctx["n_ctx"], 16384)
        self.assertEqual(ctx["n_ctx_source"], "props")
        self.assertEqual(ctx["n_ctx_is_actual"], True)
        self.assertEqual(ctx["rounds"], 2)
        self.assertEqual(ctx["actual_rounds"], 2)
        self.assertEqual(ctx["prompt_tokens"], 250)
        self.assertEqual(ctx["completion_tokens"], 30)
        self.assertEqual(ctx["total_tokens"], 280)
        self.assertEqual(done.usage_total["total_tokens"], 280)

    def test_no_actual_ctx_falls_back_to_card_source(self):
        view = make_view(ctx=8192, max_tokens=512, tools_tier="t2")
        transport = FakeTransport([[StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 2})]])
        events, _, _ = run(transport, view=view)
        ctx = events[-1].message["meta"]["context"]
        self.assertEqual(ctx["n_ctx"], 8192)
        self.assertEqual(ctx["n_ctx_source"], "card")
        self.assertFalse(ctx["n_ctx_is_actual"])


if __name__ == "__main__":
    unittest.main()
