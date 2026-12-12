# -*- coding: utf-8 -*-
"""阶段 3：录制态 transcript 对齐（设计文档 §7「回归对齐」那一行）。

`tests/fixtures/agent/transcript/transcripts.json` 里存的是**上游会发出的 SSE 行**
（逐字节）与期望的事件/工具序列/最终消息。测试把字节喂给**生产用的** `SseParser`，
再走真实的 `loop.run_turn()`，所以覆盖的是：

    录制字节 → transport 解析 → loop 编排 → 协议事件

而不是"我另写一个解析器对着自己写的期望"。多轮场景（工具轮）的 upstream 是两段，
按请求顺序依次回放。

诚实边界：这里对齐的是**服务端这一侧**的语义。真正的"旧 JS 路径 vs 新路径"端到端
对比需要浏览器，本环境没有可靠的自动化手段，所以没做——这条在文档里标为未验证。
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent import transport  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "agent" / "transcript" / "transcripts.json"


def make_view(perm="read"):
    return SessionView(
        conv="c1", perm=perm, effective_perm=perm, workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=1024,
        tool_names=("read",), all_tools=("read",),
        tool_levels={"read": "read"},
    )


class ReplayTransport:
    """把录制下来的 SSE 行按请求顺序回放，解析走生产代码（SseParser）。"""

    def __init__(self, rounds):
        self.rounds = [list(r) for r in rounds]
        self.payloads = []

    def stream(self, payload, signal=None):
        self.payloads.append(payload)
        text = "".join(self.rounds.pop(0)) if self.rounds else ""
        parser = transport.SseParser()
        calls, usage, finish = [], None, None
        for parsed in parser.feed(text.encode("utf-8")):
            usage, finish = transport._absorb(parsed, calls, usage, finish)
            yield from transport._deltas(parsed)
        for parsed in parser.close():
            usage, finish = transport._absorb(parsed, calls, usage, finish)
            yield from transport._deltas(parsed)
        yield StreamEnd(finish_reason=finish,
                        tool_calls=[c for c in calls if isinstance(c, dict)], usage=usage)


class FakeExecutor:
    def __init__(self, output="README 内容"):
        self.output = output
        self.calls = []

    def run(self, name, args, signal=None, force_confirm=""):
        from agent.executor import ToolOutcome

        self.calls.append((name, dict(args)))
        return ToolOutcome(ok=True, output=self.output)


def load_cases():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


def split_rounds(lines):
    """按 `[DONE]` 切轮：一个回合里每次上游请求是一段独立流。"""
    rounds, current = [], []
    for line in lines:
        current.append(line)
        if line.startswith("data: [DONE]"):
            rounds.append(current)
            current = []
    if current:
        rounds.append(current)
    return rounds


class TranscriptCase(unittest.TestCase):
    def test_fixture_shape(self):
        self.assertTrue(FIXTURE.is_file(), "transcript fixture 不见了")
        cases = load_cases()
        self.assertGreaterEqual(len(cases), 3)
        names = [c["name"] for c in cases]
        self.assertEqual(len(names), len(set(names)), "用例名重复")

    def test_cases(self):
        for case in load_cases():
            with self.subTest(case=case["name"]):
                rounds = split_rounds(case["upstream"])
                replay = ReplayTransport(rounds)
                executor = FakeExecutor()
                events = list(lp.run_turn(
                    view=make_view(case["request"].get("perm", "read")),
                    user_message={"role": "user", "content": case["request"]["prompt"]},
                    transport=replay, executor=executor, turn_id="t_fix"))
                E.validate(events)

                expect = case["expect"]
                self.assertEqual([e.type for e in events], expect["events"])
                final = events[-1]
                self.assertEqual(final.finish_reason, expect["finish_reason"])
                self.assertEqual(len(replay.payloads), len(rounds), "请求次数应与录制轮数一致")

                got_calls = [{"name": c[0], "arguments": c[1]} for c in executor.calls]
                self.assertEqual(got_calls, expect["tool_calls"])
                for key, value in expect.get("message", {}).items():
                    self.assertEqual(final.message.get(key), value, key)

    def test_tool_message_goes_back_to_the_model(self):
        """工具轮：第二轮请求里必须带着 tool 回执（否则模型看不到工具结果）。"""
        case = next(c for c in load_cases() if c["name"] == "read-then-answer")
        replay = ReplayTransport(split_rounds(case["upstream"]))
        list(lp.run_turn(view=make_view(), user_message={"role": "user", "content": "读"},
                         transport=replay, executor=FakeExecutor(), turn_id="t1"))
        second = replay.payloads[1]["messages"]
        self.assertEqual(second[-1]["role"], "tool")
        self.assertEqual(second[-1]["tool_call_id"], "call_1")
        self.assertEqual(second[-1]["content"], "README 内容")

    def test_payload_matches_the_old_shape(self):
        """请求体形状要和旧 JS 的 streamRound 一致（多一个字段都会让上游换行为）。"""
        case = next(c for c in load_cases() if c["name"] == "plain-answer")
        replay = ReplayTransport(split_rounds(case["upstream"]))
        list(lp.run_turn(view=make_view(), user_message={"role": "user", "content": "你好"},
                         transport=replay, executor=FakeExecutor(), turn_id="t1"))
        payload = replay.payloads[0]
        self.assertEqual(payload["model"], "qwen")
        self.assertEqual(payload["max_tokens"], 1024)
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["stream_options"], {"include_usage": True})
        self.assertNotIn("tools", payload, "没有工具时不该带 tools 字段")


if __name__ == "__main__":
    unittest.main()
