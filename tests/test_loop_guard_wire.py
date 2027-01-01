# -*- coding: utf-8 -*-
"""循环守卫接线：进度信号采集、软提醒注入与硬停止无工具收尾。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.executor import ToolOutcome  # noqa: E402
from agent.loop_guard_wire import (SOFT_NOTE, STOP_NOTE, guard_call,  # noqa: E402
                                   guard_finish_round)
from agent.transport import StreamEnd  # noqa: E402
from core.loop_guard import LoopGuard  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
