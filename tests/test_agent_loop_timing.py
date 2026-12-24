# -*- coding: utf-8 -*-
"""`panel/agent/loop.py` 的计时与 usage：每轮独立计时、上游 timings 优先、usage 只发一次。"""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import loop as lp  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamAborted, StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS,
    FakeExecutor,
    FakeSession,
    FakeTransport,
    call,
    delta,
    run,
)


class TimingCase(unittest.TestCase):
    """消息底部要显示「x tok/s」：速度必须由服务端算好并落库。

    旧路径是浏览器用 performance.now() 量的；搬到服务端后如果 `_meta` 写死 0，
    这条信息就永久消失了（刷新后也一样，因为重绘读的是落库的 meta）。
    """

    def test_meta_matches_the_old_formula(self):
        """逐字对齐旧 streamRound：ms 是本轮耗时，spd = (n-1)/decode。"""
        t = lp._Timing()
        t.t0, t.first, t.end = 100.0, 100.5, 101.0   # 本轮 1s，其中解码 0.5s
        meta = t.meta(21)
        self.assertEqual(meta["ms"], 1000)
        self.assertEqual(meta["ttft"], 500)
        self.assertAlmostEqual(meta["spd"], 40.0, places=1)   # (21-1)/0.5s
        self.assertGreater(meta["at"], 0)

    def test_single_token_has_no_speed(self):
        """旧 decodeTps 在 n<=1 时返回 0（首 token 不算速度）。"""
        t = lp._Timing()
        t.t0, t.first, t.end = 100.0, 100.1, 100.9
        self.assertEqual(t.meta(1)["spd"], 0)

    def test_each_round_gets_its_own_timer(self):
        """旧逻辑是**每轮**一份计时（工具往返不摊进来）：两轮就该建两次。"""
        session = FakeSession()
        t = FakeTransport([
            [delta("", "content"), StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("好"), StreamEnd(finish_reason="stop", usage={"completion_tokens": 2})],
        ])
        with mock.patch.object(lp, "_Timing", wraps=lp._Timing) as spy:
            events, _, _ = run(t, session=session,
                               executor=FakeExecutor([ToolOutcome(ok=True, output="读到了")]))
        self.assertEqual(spy.call_count, 2)
        self.assertGreaterEqual(events[-1].message["meta"]["ms"], 1)

    def test_upstream_timings_win_over_the_wall_clock(self):
        """墙钟会被"写帧慢 → 上游被反压"污染；上游自己的 predicted_per_second 才是模型速度。

        实测同一次生成：墙钟算出 3.4 tok/s，上游 timings 说 53.8 tok/s。
        """
        t = lp._Timing()
        t.t0, t.first, t.end = 100.0, 100.5, 101.0     # 墙钟看起来只有 40 tok/s
        t.absorb({"predicted_per_second": 53.8, "prompt_ms": 120.5})
        meta = t.meta(21)
        self.assertAlmostEqual(meta["spd"], 53.8, places=1)
        self.assertEqual(meta["ttft"], 120, "首字延迟也用上游的 prompt_ms")
        self.assertEqual(meta["ms"], 1000, "ms 仍是本轮墙钟（操作者感知的等待）")

    def test_tool_execution_time_is_not_in_the_round_timing(self):
        """工具执行发生在"上一轮"里，最后一轮计时从新一轮开始算。

        合成测试：让工具睡 500ms，最终 meta.ms 必须明显小于 500ms——否则会看到
        "用了工具速度就掉到个位数"（这正是之前的误判来源）。
        """
        class SlowExecutor(FakeExecutor):
            def run(self, name, args, signal=None, force_confirm=""):
                time.sleep(0.5)
                return super().run(name, args, signal=signal, force_confirm=force_confirm)

        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()])],
            [delta("答"), StreamEnd(finish_reason="stop", usage={"completion_tokens": 2})],
        ])
        events, _, _ = run(t, executor=SlowExecutor([ToolOutcome(ok=True, output="x")]),
                           session=FakeSession(), tools=TOOLS)
        # 阈值必须留在 500ms 以下：工具耗时一旦被算进来（回归）就会超线。
        self.assertLess(events[-1].message["meta"]["ms"], 450,
                        "工具睡的 500ms 不该出现在最终 meta.ms 里")

    def test_no_first_token_means_no_speed(self):
        t = lp._Timing()
        t.end = t.t0 + 0.5                          # 一个字都没出
        meta = t.meta(0)
        self.assertEqual(meta["ttft"], 0)
        self.assertEqual(meta["spd"], 0)
        self.assertGreater(meta["ms"], 0)

    def test_persisted_message_carries_timing(self):
        session = FakeSession()
        t = FakeTransport([[delta("好"), StreamEnd(
            finish_reason="stop", usage={"prompt_tokens": 10, "completion_tokens": 1})]])
        events, _, session = run(t, session=session)
        meta = events[-1].message["meta"]
        self.assertGreaterEqual(meta["ms"], 1)
        self.assertGreater(meta["at"], 0)
        self.assertIn("spd", meta)
        self.assertEqual(session.messages[-1]["meta"]["ms"], meta["ms"])

    def test_abort_still_records_elapsed_time(self):
        session = FakeSession()
        t = FakeTransport([[delta("半截"), StreamAborted("操作者取消", 0)]])
        _, _, session = run(t, session=session)
        self.assertEqual(session.messages[-1]["interrupted"], True)
        self.assertGreaterEqual(session.messages[-1]["meta"]["ms"], 1)


class AbortUsageCase(unittest.TestCase):
    """中断轮要带已经收到的 usage（旧 `finalizeInterrupted` 用 res.usage）。"""

    def test_interrupted_turn_keeps_the_usage_it_saw(self):
        session = FakeSession()
        t = FakeTransport([[StreamEnd(finish_reason="stop", interrupted=True,
                                      usage={"prompt_tokens": 7, "completion_tokens": 3})]])
        _, _, session = run(t, session=session)
        meta = session.messages[-1]["meta"]
        self.assertEqual((meta["p"], meta["c"], meta["t"]), (7, 3, 10))


class UsageCase(unittest.TestCase):
    def test_usage_only_once_across_rounds(self):
        usage = {"prompt_tokens": 5, "completion_tokens": 1}
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()], usage=usage)],
            [StreamEnd(finish_reason="stop", usage=usage)],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="x")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        self.assertEqual(len([e for e in events if e.type == "usage"]), 1)

    def test_final_meta_and_usage_event_use_the_answer_round(self):
        """工具轮的 usage 不能拿来配最终回答的 timing（否则调用工具时 tok/s 极低）。"""
        first_usage = {"prompt_tokens": 100, "completion_tokens": 50}
        final_usage = {"prompt_tokens": 120, "completion_tokens": 10}
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()], usage=first_usage,
                       timings={"predicted_per_second": 10.0, "prompt_ms": 100})],
            [delta("答"), StreamEnd(finish_reason="stop", usage=final_usage,
                                    timings={"predicted_per_second": 42.5, "prompt_ms": 90})],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="x")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        done = events[-1]
        self.assertEqual(done.finish_reason, "stop")
        meta = done.message["meta"]
        self.assertEqual((meta["p"], meta["c"], meta["t"]), (120, 10, 130))
        self.assertAlmostEqual(meta["spd"], 42.5, places=1)
        self.assertEqual(meta["ttft"], 90)
        usage_events = [e for e in events if e.type == "usage"]
        self.assertEqual(len(usage_events), 1)
        self.assertEqual((usage_events[0].prompt_tokens, usage_events[0].completion_tokens),
                         (120, 10))
        self.assertEqual((done.usage["prompt_tokens"], done.usage["completion_tokens"]),
                         (120, 10))

    def test_final_round_without_usage_does_not_reuse_tool_round_usage(self):
        """同轮配对：最后一轮没上报 usage 就显示 0，不借上一轮的 token 数。"""
        t = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call()],
                       usage={"prompt_tokens": 100, "completion_tokens": 50})],
            [delta("答"), StreamEnd(finish_reason="stop")],
        ])
        ex = FakeExecutor([ToolOutcome(ok=True, output="x")])
        events, _, _ = run(t, executor=ex, tools=TOOLS)
        meta = events[-1].message["meta"]
        self.assertEqual((meta["p"], meta["c"], meta["t"]), (0, 0, 0))
        self.assertFalse([e for e in events if e.type == "usage"])

    def test_no_usage_when_upstream_omits_it(self):
        t = FakeTransport([[StreamEnd(finish_reason="stop")]])
        events, _, _ = run(t)
        self.assertFalse([e for e in events if e.type == "usage"])
        self.assertIsNone(events[-1].usage)

if __name__ == "__main__":
    unittest.main()
