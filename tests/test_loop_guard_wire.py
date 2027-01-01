# -*- coding: utf-8 -*-
"""循环守卫接线：进度信号采集、软提醒注入与硬停止无工具收尾。"""
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.executor import ToolOutcome  # noqa: E402
from agent.loop_guard_wire import (SOFT_NOTE, STOP_NOTE, guard_call,  # noqa: E402
                                   budget_finish_round, guard_finish_round,
                                   init_turn_budget, wait_call)
import modelcards_build  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from core.loop_guard import LoopGuard, TurnBudget  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, delta, make_view, run,
)


def _turn():
    return SimpleNamespace(lang="zh", guard=LoopGuard(), guard_round=[],
                           guard_results=set(), guard_stop=False, perm_note="")


class SignalTest(unittest.TestCase):
    def test_changed_and_new_information(self):
        t = _turn()
        guard_call(t, "write_file", {"path": "a", "content": "x"},
                   ToolOutcome(ok=True, output="written"))
        rec = t.guard_round[-1]
        self.assertTrue(rec.changed)
        self.assertTrue(rec.new_information)
        guard_finish_round(t)
        self.assertEqual(t.guard.no_progress_rounds, 0)
        guard_call(t, "read_file", {"path": "a"},
                   ToolOutcome(ok=True, output="same"))
        self.assertFalse(t.guard_round[-1].changed)
        self.assertTrue(t.guard_round[-1].new_information)
        guard_finish_round(t)
        guard_call(t, "read_file", {"path": "a"},
                   ToolOutcome(ok=True, output="same"))
        self.assertFalse(t.guard_round[-1].new_information)
        d = guard_finish_round(t)
        self.assertEqual(d.action, "continue")
        self.assertEqual(d.no_progress_rounds, 1)

    def test_soft_note_injected_once_then_stop_sets_flag(self):
        t = _turn()
        for _i in range(3):
            guard_call(t, "read_file", {"path": "a"},
                       ToolOutcome(ok=True, output="same"))
            guard_finish_round(t)
        self.assertIn(SOFT_NOTE, t.perm_note)
        self.assertFalse(t.guard_stop)
        guard_call(t, "read_file", {"path": "a"},
                   ToolOutcome(ok=True, output="same"))
        guard_finish_round(t)
        guard_call(t, "read_file", {"path": "a"},
                   ToolOutcome(ok=True, output="same"))
        guard_finish_round(t)
        self.assertTrue(t.guard_stop)
        self.assertIn(STOP_NOTE, t.perm_note)


class LoopGuardWireCase(unittest.TestCase):
    def test_repeated_no_progress_soft_remind_and_hard_stop_final_round(self):
        scripts = [
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c%d" % i)])]
            for i in range(5)
        ] + [[delta("已停止"), StreamEnd(finish_reason="stop")]]
        t = FakeTransport(scripts)
        ex = FakeExecutor([ToolOutcome(ok=True, output="same")] * 5)
        view = make_view(tool_limits={"read_file": 20, "web_search": 20},
                         max_rounds=20)
        events, _, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(len(t.payloads), 6)
        # 第 3 个工具轮触发软提醒，下一轮（payload[3]）的 system 应带上提醒
        self.assertIn(SOFT_NOTE, t.payloads[3]["messages"][0]["content"])
        # 第 5 个工具轮触发硬停止 → 最后一轮不带 tools，并带上停止说明与收尾提醒
        final = t.payloads[5]
        self.assertNotIn("tools", final)
        self.assertIn(STOP_NOTE, final["messages"][0]["content"])
        self.assertIn("本轮工具回合已达上限", final["messages"][0]["content"])
        self.assertEqual(events[-1].message["content"], "已停止")

    def test_write_progress_resets_no_progress(self):
        t = _turn()
        guard_call(t, "write_file", {"path": "a", "content": "1"},
                   ToolOutcome(ok=True, output="1"))
        guard_finish_round(t)
        guard_call(t, "write_file", {"path": "a", "content": "2"},
                   ToolOutcome(ok=True, output="2"))
        guard_finish_round(t)
        self.assertEqual(t.guard.no_progress_rounds, 0)
        self.assertFalse(t.guard_stop)

    def test_turn_budget_defaults_and_exhaustion_note(self):
        t = _turn()
        view = SimpleNamespace(tools_tier="tier1", ctx=10)
        b = init_turn_budget(t, view, 99)
        self.assertEqual(b.max_rounds, 99)
        self.assertEqual(b.max_total_tokens, 60)
        self.assertEqual(b.max_active_ms, 5 * 60 * 1000)
        t.budget = TurnBudget(max_rounds=99, max_active_ms=0, max_total_tokens=10)
        t.timing = SimpleNamespace(t0=time.monotonic())
        t.usage = {"prompt_tokens": 6, "completion_tokens": 5}
        self.assertTrue(budget_finish_round(t))
        self.assertEqual(t.budget.total_tokens, 11)
        self.assertIn("回合预算", t.perm_note)

    def test_turn_budget_card_overrides(self):
        t = _turn()
        view = SimpleNamespace(tools_tier="tier1", ctx=10,
                               budget_max_active_ms=1234,
                               budget_max_total_tokens=5678)
        b = init_turn_budget(t, view, 99)
        self.assertEqual(b.max_active_ms, 1234)
        self.assertEqual(b.max_total_tokens, 5678)
        policy = modelcards_build._policy_fields(
            {"gpu": {"max_active_ms": "4321", "max_total_tokens": "8765"}},
            "base", "gpu", False)
        self.assertEqual(policy["budget_max_active_ms"], 4321)
        self.assertEqual(policy["budget_max_total_tokens"], 8765)

    def test_budget_exhaustion_breaks_to_no_tools_final_round(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 4, "completion_tokens": 4})],
            [delta("已收尾"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="ok")])
        view = make_view(tool_limits={"read_file": 20, "web_search": 20},
                         max_rounds=20, ctx=1, tools_tier="tier1")
        events, _, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(len(t.payloads), 2)
        self.assertNotIn("tools", t.payloads[1])
        self.assertIn("回合预算", t.payloads[1]["messages"][0]["content"])
        self.assertEqual(events[-1].message["content"], "已收尾")

    def test_human_wait_is_excluded_from_active_ms(self):
        t = _turn()
        with mock.patch("agent.loop_guard_wire.time.monotonic",
                        side_effect=[10.0, 10.25]):
            self.assertEqual(wait_call(t, lambda pending, signal=None: "ok", object()),
                             "ok")
        self.assertEqual(t._human_wait_ms, 250)
        t.timing = SimpleNamespace(t0=100.0)
        t.budget = TurnBudget(max_rounds=99, max_active_ms=0, max_total_tokens=0)
        t.usage = {}
        t._human_wait_ms = 300
        with mock.patch("agent.loop_guard_wire.time.monotonic", return_value=100.5):
            budget_finish_round(t)
        self.assertEqual(t.budget.active_ms, 200)
        self.assertEqual(t._human_wait_ms, 0)


if __name__ == "__main__":
    unittest.main()
