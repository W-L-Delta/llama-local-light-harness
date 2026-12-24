# -*- coding: utf-8 -*-
"""`panel/agent/loop.py` 的中断与失败收尾：回滚提问、保留半截回答、补工具占位、错误事件。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent.executor import ExecutionCancelled, ToolOutcome  # noqa: E402
from agent.transport import StreamAborted, StreamEnd, StreamInterrupted, TransportError  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS,
    FakeExecutor,
    FakeSession,
    FakeTransport,
    RollbackSession,
    call,
    delta,
    kinds,
    make_view,
    run,
)


class AbortBeforeStartCase(unittest.TestCase):
    """请求还没真正发出就被停：提问要回滚（旧 `rollbackBeforeStart()`）。"""

    class _Aborted:
        aborted = True

    def test_abort_before_the_request_rolls_the_question_back(self):
        session = RollbackSession()
        events, _, session = run(FakeTransport([[]]), session=session, signal=self._Aborted())
        self.assertEqual(session.messages, [], "还没发出请求就停：不能留下孤儿提问")
        self.assertEqual(session.rolled_back, 1)
        finished = events[-1]
        self.assertEqual(finished.finish_reason, "abort")
        self.assertTrue(finished.message.get("rolled_back"), "前端据此把输入框还回去")

    def test_without_rollback_support_the_question_stays(self):
        """落库层不支持回滚时退化成「中断占位」，不能丢提问。"""
        session = FakeSession()
        run(FakeTransport([[]]), session=session, signal=self._Aborted())
        self.assertEqual([m["role"] for m in session.messages], ["assistant"])
        self.assertTrue(session.messages[-1]["interrupted"])


class AbortCase(unittest.TestCase):
    def test_abort_keeps_partial_answer(self):
        session = FakeSession()
        t = FakeTransport([[delta("半截"), StreamAborted("操作者取消", 0)]])
        events, _, session = run(t, session=session)
        done = events[-1]
        self.assertEqual(done.finish_reason, "abort")
        self.assertTrue(done.message["interrupted"])
        self.assertEqual(done.message["content"], "半截")
        self.assertTrue(session.messages[-1]["interrupted"])

    def test_abort_before_any_content_still_writes_placeholder(self):
        t = FakeTransport([[StreamAborted("操作者取消", 0)]])
        events, _, _ = run(t)
        done = events[-1]
        self.assertEqual(done.finish_reason, "abort")
        self.assertEqual(done.message["content"], "")
        self.assertTrue(done.message["interrupted"])

    def test_abort_before_first_round(self):
        class AbortedSignal:
            aborted = True

        t = FakeTransport([])
        events = list(lp.run_turn(
            view=make_view(), user_message={"role": "user", "content": "q"},
            transport=t, executor=FakeExecutor([]), signal=AbortedSignal(), turn_id="t_x"))
        E.validate(events)
        self.assertEqual(kinds(events), ["turn.started", "turn.finished"])
        self.assertEqual(events[-1].finish_reason, "abort")
        self.assertEqual(t.payloads, [])

    def test_stream_interrupted_without_content_is_a_failure(self):
        t = FakeTransport([[StreamInterrupted("上游断流", 0)]])
        events, _, _ = run(t)
        self.assertEqual(kinds(events)[-2:], ["error", "turn.finished"])
        self.assertEqual(events[-1].finish_reason, "error")
        self.assertTrue(events[-1].message["failed"])

    def test_stream_interrupted_with_content_keeps_it(self):
        t = FakeTransport([[delta("半截"), StreamInterrupted("上游断流", 0)]])
        events, _, _ = run(t)
        self.assertEqual(events[-1].finish_reason, "abort")
        self.assertEqual(events[-1].message["content"], "半截")
        self.assertIn("上游断流", events[-1].message["failure"])

    def test_cancelled_execution_gets_placeholders(self):
        t = FakeTransport([[StreamEnd(finish_reason="tool_calls",
                                      tool_calls=[call("c1"), call("c2", args="{}")])]])
        ex = FakeExecutor([ExecutionCancelled("操作者取消")])
        session = FakeSession()
        events, _, session = run(t, executor=ex, session=session, tools=TOOLS)
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not r.ok for r in results))
        self.assertEqual(results[0].output, lp.CANCEL_NOTE)
        self.assertEqual([m["role"] for m in session.messages],
                         ["assistant", "tool", "tool", "assistant"])
        self.assertEqual(events[-1].finish_reason, "abort")


class FailureCase(unittest.TestCase):
    def test_http_error_emits_error_then_finished(self):
        t = FakeTransport([[TransportError("context is full", 500)]])
        events, _, _ = run(t, error_id_factory=lambda: "e_test")
        self.assertEqual(kinds(events), ["turn.started", "error", "turn.finished"])
        err = events[1]
        self.assertEqual(err.code, "upstream_http")
        self.assertEqual(err.error_id, "e_test")
        self.assertNotIn("Traceback", err.message)
        self.assertNotIn("context is full", err.message, "细节只进日志，不进事件")
        self.assertEqual(events[-1].finish_reason, "error")
        self.assertTrue(events[-1].message["failed"])

    def test_unreachable_has_its_own_code(self):
        t = FakeTransport([[TransportError("连不上", 0)]])
        events, _, _ = run(t, error_id_factory=lambda: "e_x")
        self.assertEqual(events[1].code, "upstream_unreachable")

    def test_missing_end_marker_is_a_failure(self):
        t = FakeTransport([[delta("x")]])
        events, _, _ = run(t, error_id_factory=lambda: "e_y")
        err = [e for e in events if e.type == "error"][0]
        self.assertEqual(err.code, "upstream_empty")

if __name__ == "__main__":
    unittest.main()
