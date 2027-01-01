# -*- coding: utf-8 -*-
"""loop 的账本门面与接线语义测试（设计 §13.7）。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.quota_gate import LIMIT_ASK_ZERO, QuotaGate  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, make_view, run,
)


def _view(**over):
    base = dict(tool_limits={"read_file": 1},
                tool_names=("read_file", "web_search"),
                all_tools=("read_file", "web_search"),
                vision=False)
    base.update(over)
    return SimpleNamespace(**base)


def _outcome(pending=None, ok=True, output="ok"):
    return ToolOutcome(ok=ok, output=output, pending=pending)


class QuotaGateUnitTest(unittest.TestCase):
    def test_normal_call_consumes_and_next_is_forced(self):
        gate = QuotaGate(_view())
        force, r = gate.admit("read_file")
        self.assertEqual(force, "")
        self.assertIsNotNone(r)
        gate.seen(_outcome(), r)
        self.assertEqual(r.state, "consumed")
        force2, r2 = gate.admit("read_file")
        self.assertIn("上限 1", force2)
        self.assertIsNone(r2)

    def test_failed_tool_after_start_still_consumes(self):
        gate = QuotaGate(_view())
        _, r = gate.admit("read_file")
        gate.seen(_outcome(ok=False, output="❌ fail"), r)
        self.assertEqual(r.state, "consumed")
        force, _ = gate.admit("read_file")
        self.assertIn("上限 1", force)

    def test_pending_approval_releases_quota(self):
        gate = QuotaGate(_view())
        _, r = gate.admit("read_file")
        gate.seen(_outcome(pending={"kind": "approval", "ticket": "tk"}), r)
        self.assertEqual(r.state, "released")
        self.assertEqual(gate.ledger.remaining("read_file"), 1)
        force, r2 = gate.admit("read_file")
        self.assertEqual(force, "", "等待审批的调用不得消耗免询问配额")
        self.assertIsNotNone(r2)

    def test_pending_ask_consumes_quota(self):
        gate = QuotaGate(_view(tool_limits={"ask_user": 1},
                               tool_names=("ask_user",)))
        _, r = gate.admit("ask_user")
        gate.seen(_outcome(pending={"kind": "ask", "ticket": "ask-1"}), r)
        self.assertEqual(r.state, "consumed")
        force, r2 = gate.admit("ask_user")
        self.assertIn("上限 1", force)
        self.assertIsNone(r2)

    def test_unknown_or_unavailable_tool_never_reserves(self):
        gate = QuotaGate(_view())
        for name in ("nope", "write_file", ""):
            with self.subTest(name=name):
                force, r = gate.admit(name)
                self.assertEqual(force, "")
                self.assertIsNone(r)
                self.assertEqual(gate.ledger.remaining("read_file"), 1)

    def test_view_image_without_vision_never_reserves(self):
        gate = QuotaGate(_view(tool_limits={"view_image": 1},
                               tool_names=("view_image",), vision=False))
        force, r = gate.admit("view_image")
        self.assertEqual(force, "")
        self.assertIsNone(r)
        self.assertEqual(gate.ledger.remaining("view_image"), 1)
        gate2 = QuotaGate(_view(tool_limits={"view_image": 1},
                                tool_names=("view_image",), vision=True))
        force2, r2 = gate2.admit("view_image")
        self.assertEqual(force2, "")
        self.assertIsNotNone(r2)

    def test_zero_limit_and_unlimited(self):
        gate = QuotaGate(_view(tool_limits={"read_file": 0}))
        force, r = gate.admit("read_file")
        self.assertEqual(force, LIMIT_ASK_ZERO.format(tool="read_file"))
        self.assertIsNone(r)
        gate2 = QuotaGate(_view(tool_limits={"read_file": -1}))
        for _ in range(5):
            force, r = gate2.admit("read_file")
            self.assertEqual(force, "")
            self.assertIsNotNone(r)
            gate2.seen(_outcome(), r)
        self.assertEqual(gate2.ledger.remaining("read_file"), -1)

    def test_abandon_releases_only_unstarted(self):
        gate = QuotaGate(_view())
        _, r = gate.admit("read_file")
        gate.abandon(r)
        self.assertEqual(r.state, "released")
        self.assertEqual(gate.ledger.remaining("read_file"), 1)
        _, r2 = gate.admit("read_file")
        gate.seen(_outcome(), r2)
        gate.abandon(r2)
        self.assertEqual(r2.state, "consumed")
        self.assertEqual(gate.ledger.remaining("read_file"), 0)

    def test_overflow_message_counts_up(self):
        gate = QuotaGate(_view(tool_limits={"read_file": 2}))
        for _ in range(2):
            force, r = gate.admit("read_file")
            self.assertEqual(force, "")
            gate.seen(_outcome(), r)
        f3, _ = gate.admit("read_file")
        f4, _ = gate.admit("read_file")
        self.assertIn("已调用 3 次（上限 2）", f3)
        self.assertIn("已调用 4 次（上限 2）", f4)

    def test_invalid_args_do_not_consume_quota(self):
        gate = QuotaGate(_view())
        force, r = gate.admit("read_file", {})
        self.assertEqual(force, "")
        self.assertIsNone(r)
        self.assertEqual(gate.ledger.remaining("read_file"), 1)
        self.assertFalse(gate.args_valid("read_file", {}))
        self.assertTrue(gate.args_valid("read_file", {"path": "a"}))
        force2, r2 = gate.admit("read_file", {"path": "a"})
        self.assertEqual(force2, "")
        self.assertIsNotNone(r2)

    def test_invalid_enum_does_not_consume_quota(self):
        gate = QuotaGate(_view(tool_limits={"todo_write": 1},
                               tool_names=("todo_write",)))
        force, r = gate.admit("todo_write", {"action": "bogus"})
        self.assertEqual(force, "")
        self.assertIsNone(r)
        self.assertEqual(gate.ledger.remaining("todo_write"), 1)
        force2, r2 = gate.admit("todo_write", {"action": "set", "items": []})
        self.assertEqual(force2, "")
        self.assertIsNotNone(r2)


class LoopQuotaCase(unittest.TestCase):
    def test_pending_approval_does_not_consume_quota_for_next_call(self):
        class Exec:
            def __init__(self):
                self.forced = []
                self.resumed = []
                self.n = 0

            def run(self, name, args, signal=None, force_confirm=""):
                self.forced.append(force_confirm)
                self.n += 1
                if self.n == 1:
                    return ToolOutcome(ok=False, output="", pending={
                        "kind": "approval", "ticket": "tk-1", "name": name,
                        "arguments": dict(args), "reason": "写文件",
                        "risks": [], "expires_in": 300})
                return ToolOutcome(ok=True, output="ok")

            def resume(self, pending, signal=None):
                self.resumed.append(pending["ticket"])
                return ToolOutcome(ok=True, output="ok")

        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call("c1"), call("c2", args='{"path":"b.md"}')])],
            [StreamEnd(finish_reason="stop")],
        ])
        ex = Exec()
        view = make_view(tool_limits={"read_file": 1}, max_rounds=10)
        events, _, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(ex.forced, ["", ""],
                         "第一次等待审批已释放预留，第二次调用不应被强制审批")
        self.assertEqual(ex.resumed, ["tk-1"])
        self.assertEqual([e.type for e in events][1:5],
                         ["tool.call", "tool.approval", "tool.result", "tool.call"])

    def test_failed_tool_counts_against_limit(self):
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls",
                       tool_calls=[call("c1"), call("c2", args='{"path":"b.md"}')])],
            [StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=False, output="❌ read_file 失败：x"),
                           ToolOutcome(ok=True, output="ok")])
        view = make_view(tool_limits={"read_file": 1}, max_rounds=10)
        _, ex, _ = run(t, executor=ex, session=FakeSession(), view=view, tools=TOOLS)
        self.assertEqual(ex.forced[0], "")
        self.assertIn("上限 1", ex.forced[1],
                      "工具已开始执行后的失败仍消耗配额")


if __name__ == "__main__":
    unittest.main()
