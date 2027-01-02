# -*- coding: utf-8 -*-
"""loop 接入事件协议 v2：每轮 model.usage、守卫/预算事件与 turn.finished 摘要。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import events as E  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.loop_v2 import finish_extras  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from core.loop_guard import TurnBudget  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, delta, make_view, run,
)


class EnvelopeV2Case(unittest.TestCase):
    def test_loop_events_carry_strictly_increasing_sequence_and_envelope(self):
        t = FakeTransport([[delta("好"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 2})]])
        events, _, _ = run(t, session=FakeSession())
        self.assertEqual([ev.seq for ev in events], list(range(1, len(events) + 1)))
        for ev in events:
            self.assertEqual(ev.proto, 2)
            self.assertEqual(ev.turn_id, "t_fix")
            self.assertEqual(ev.agent_id, "root")
            enc = ev.encode()
            self.assertEqual(list(enc.keys())[:5],
                             ["type", "proto", "seq", "turn_id", "agent_id"])

    def test_turn_started_carries_source_orchestration_budget(self):
        t = FakeTransport([[StreamEnd(finish_reason="stop")]])
        events, _, _ = run(t, limits={"max_rounds": 3, "source": "local",
                                      "orchestration": "plan_execute"})
        started = events[0]
        self.assertEqual(started.type, "turn.started")
        self.assertEqual(started.source, "local")
        self.assertEqual(started.orchestration, "plan_execute")
        self.assertEqual(started.budget["max_rounds"], 3)
        self.assertIn("max_active_ms", started.budget)
        self.assertIn("max_total_tokens", started.budget)

    def test_turn_started_defaults_are_safe(self):
        t = FakeTransport([[StreamEnd(finish_reason="stop")]])
        events, _, _ = run(t)
        started = events[0]
        self.assertEqual(started.source, "")
        self.assertEqual(started.orchestration, "linear")
        self.assertEqual(started.budget["max_rounds"], 24)


class ModelUsagePerRoundCase(unittest.TestCase):
    def test_every_model_round_emits_model_usage_and_final_message_keeps_round_usage(self):
        session = FakeSession()
        t = FakeTransport([
            [delta("", "content"), StreamEnd(
                finish_reason="tool_calls", tool_calls=[call("c1")],
                usage={"prompt_tokens": 100, "completion_tokens": 20,
                       "prompt_tokens_details": {"cached_tokens": 40}},
                timings={"prompt_ms": 12.0, "predicted_per_second": 30.0})],
            [delta("答"), StreamEnd(
                finish_reason="stop",
                usage={"prompt_tokens": 150, "completion_tokens": 10,
                       "prompt_tokens_details": {"cached_tokens": 60}},
                timings={"prompt_ms": 5.0, "predicted_per_second": 40.0})],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="fined")])
        events, _, session = run(t, executor=ex, session=session, tools=TOOLS)
        usage_events = [e for e in events if e.type == "model.usage"]
        self.assertEqual(len(usage_events), 2, "工具轮与最终回答轮都要发 model.usage")
        self.assertEqual([(e.round, e.prompt_tokens, e.completion_tokens, e.cached_tokens)
                          for e in usage_events],
                         [(1, 100, 20, 40), (2, 150, 10, 60)])
        self.assertEqual(usage_events[0].predicted_per_second, 30.0)
        self.assertEqual(usage_events[1].prompt_ms, 5.0)
        self.assertEqual(usage_events[0].reasoning_tokens, 0)
        legacy = [e for e in events if e.type == "usage"]
        self.assertEqual(len(legacy), 1, "旧 usage 事件仍至多一次、只配最终回答轮")
        self.assertEqual((legacy[0].prompt_tokens, legacy[0].completion_tokens), (150, 10))

        done = events[-1]
        self.assertEqual(done.finish_reason, "stop")
        self.assertEqual(done.usage["prompt_tokens"], 150, "usage 保持旧语义：最终轮本轮用量")
        self.assertEqual(done.usage_total, {
            "prompt_tokens": 250, "completion_tokens": 30, "total_tokens": 280,
            "cached_tokens": 100, "reasoning_tokens": 0, "peak_prompt_tokens": 150,
            "rounds": 2,
        })
        self.assertEqual(done.message["meta"]["usage_total"], done.usage_total)
        self.assertEqual(session.messages[-1]["meta"]["usage_total"], done.usage_total)
        self.assertNotIn("terminated_by", done.message["meta"])

    def test_upstream_without_usage_does_not_fabricate_model_usage(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 100, "completion_tokens": 50})],
            [delta("答"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="x")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        usage_events = [e for e in events if e.type == "model.usage"]
        self.assertEqual(len(usage_events), 1)
        self.assertEqual(usage_events[0].prompt_tokens, 100)
        done = events[-1]
        self.assertIsNone(done.usage, "最终轮没上报 usage 就不借工具轮的")
        self.assertEqual(done.usage_total["prompt_tokens"], 100)
        self.assertEqual(done.usage_total["rounds"], 1)

    def test_prompt_progress_cache_fills_cached_tokens_when_usage_omits_it(self):
        t = FakeTransport([[
            E.PromptProgress(total=100, cache=30, processed=30, time_ms=1.0),
            delta("好"),
            StreamEnd(finish_reason="stop",
                      usage={"prompt_tokens": 100, "completion_tokens": 5}),
        ]])
        events, _, _ = run(t)
        usage_event = next(e for e in events if e.type == "model.usage")
        self.assertEqual(usage_event.cached_tokens, 30)
        self.assertEqual(events[-1].usage_total["cached_tokens"], 30)


class GuardEventCase(unittest.TestCase):
    def _run_guard(self):
        scripts = [
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c%d" % i)])]
            for i in range(5)
        ] + [[delta("已停止"), StreamEnd(finish_reason="stop")]]
        t = FakeTransport(scripts)
        ex = FakeExecutor([ToolOutcome(ok=True, output="same")] * 5)
        view = make_view(tool_limits={"read_file": 20, "web_search": 20}, max_rounds=20)
        return run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)

    def test_guard_warning_and_stop_events_are_authoritative(self):
        events, _, session = self._run_guard()
        types = [e.type for e in events]
        self.assertEqual(types.count("guard.warning"), 1)
        self.assertEqual(types.count("guard.stop"), 1)
        self.assertLess(types.index("guard.warning"), types.index("guard.stop"))
        self.assertLess(types.index("guard.stop"), len(types) - 1)
        warning = next(e for e in events if e.type == "guard.warning")
        stop = next(e for e in events if e.type == "guard.stop")
        for ev in (warning, stop):
            self.assertTrue(ev.reason, "原因必须可读且非空")
            self.assertEqual(ev.scope, "turn")
            self.assertEqual(ev.tool, "read_file")
            self.assertIn("循环守卫", ev.text)
            self.assertNotIn("Traceback", ev.text)
            self.assertNotIn("D:", ev.text, "事件文本不能泄露内部路径")
            self.assertNotIn("\\", ev.text)
        self.assertGreaterEqual(warning.no_progress_rounds, 2)
        self.assertGreaterEqual(stop.no_progress_rounds, 4)
        self.assertIn("无进展", warning.reason)
        self.assertIn("无进展", stop.reason)

        done = events[-1]
        self.assertEqual(done.finish_reason, "guard_stop")
        self.assertEqual(done.terminated_by["kind"], "guard_stop")
        self.assertEqual(done.guard["action"], "stop")
        self.assertIn("reason", done.terminated_by)
        self.assertEqual(done.message["meta"]["terminated_by"]["kind"], "guard_stop")
        self.assertEqual(done.message["meta"]["guard"]["action"], "stop")
        self.assertEqual(session.messages[-1]["meta"]["terminated_by"]["kind"], "guard_stop")
        self.assertNotIn("budget_exhausted", [e.type for e in events])

    def test_parallel_round_emits_guard_events_and_stops_without_tools(self):
        scripts = [
            [StreamEnd(finish_reason="tool_calls", tool_calls=[
                call("c%da" % i, "read_file", '{"path":"a"}'),
                call("c%db" % i, "read_file", '{"path":"a"}')])]
            for i in range(4)
        ] + [[delta("已停止"), StreamEnd(finish_reason="stop")]]
        t = FakeTransport(scripts)
        ex = FakeExecutor([ToolOutcome(ok=True, output="same")] * 8)
        view = make_view(tool_parallel={"read_file": "parallel-read"},
                         tool_limits={"read_file": 20, "web_search": 20}, max_rounds=20)
        events, _, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        types = [e.type for e in events]
        self.assertIn("guard.warning", types)
        self.assertIn("guard.stop", types)
        self.assertEqual(len(t.payloads), 5)
        self.assertNotIn("tools", t.payloads[-1])
        self.assertEqual(events[-1].finish_reason, "guard_stop")
        self.assertEqual(len([e for e in events if e.type == "tool.call"]), 8)
        self.assertEqual(len([e for e in events if e.type == "tool.result"]), 8)


class BudgetEventCase(unittest.TestCase):
    def test_budget_exhausted_event_and_finish_reason(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 4, "completion_tokens": 4})],
            [delta("已收尾"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="ok")])
        view = make_view(tool_limits={"read_file": 20, "web_search": 20},
                         max_rounds=20, ctx=1, tools_tier="tier1")
        events, _, session = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(len(t.payloads), 2)
        self.assertNotIn("tools", t.payloads[1], "预算耗尽后必须走无工具收尾")
        exhausted = [e for e in events if e.type == "budget.exhausted"]
        self.assertEqual(len(exhausted), 1)
        ev = exhausted[0]
        self.assertEqual(ev.kind, "tokens")
        self.assertEqual((ev.used, ev.limit), (8, 6))
        self.assertEqual(ev.scope, "turn")
        self.assertIn("回合预算", ev.text)
        self.assertLess(events.index(ev), len(events) - 1)
        self.assertNotIn("guard.stop", [e.type for e in events])

        done = events[-1]
        self.assertEqual(done.finish_reason, "budget_exhausted")
        self.assertEqual(done.terminated_by["kind"], "budget_exhausted")
        self.assertEqual(done.terminated_by["reason"], "total_tokens")
        self.assertEqual(done.budget["used"]["total_tokens"], 8)
        self.assertEqual(done.budget["limits"]["max_total_tokens"], 6)
        self.assertEqual(done.message["meta"]["terminated_by"]["kind"], "budget_exhausted")
        self.assertEqual(session.messages[-1]["meta"]["terminated_by"]["kind"], "budget_exhausted")
        self.assertEqual(done.message["content"], "已收尾", "无工具收尾轮必须真的产出回答")
        self.assertIn("回合预算", t.payloads[1]["messages"][0]["content"])

    def test_max_rounds_exhaustion_is_budget_exhausted_not_silent(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1", "read_file", '{"path":"a"}')])],
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c2", "read_file", '{"path":"b"}')])],
            [delta("最后答案"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="a"), ToolOutcome(ok=True, output="b")])
        events, _, _ = run(t, executor=ex, tools=TOOLS, view=make_view(max_rounds=2),
                           limits={"max_rounds": 2})
        self.assertNotIn("tools", t.payloads[2])
        done = events[-1]
        self.assertEqual(done.finish_reason, "budget_exhausted")
        self.assertTrue(any(e.type == "budget.exhausted" for e in events))
        self.assertEqual(done.message["content"], "最后答案")

    def test_terminated_by_reason_follows_the_actual_terminator(self):
        t = SimpleNamespace(
            budget=TurnBudget(max_rounds=2, max_active_ms=0, max_total_tokens=10),
            budget_reason="total_tokens",
            guard_summary={"action": "stop", "reason": "连续无进展轮次达到上限"},
            terminated_by="guard_stop", usage_ledger=None,
        )
        self.assertEqual(finish_extras(t)["terminated_by"]["reason"],
                         "连续无进展轮次达到上限")
        t.terminated_by = "budget_exhausted"
        self.assertEqual(finish_extras(t)["terminated_by"]["reason"], "total_tokens")


if __name__ == "__main__":
    unittest.main()
