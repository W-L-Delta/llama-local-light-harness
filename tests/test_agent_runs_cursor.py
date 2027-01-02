# -*- coding: utf-8 -*-
"""运行描述符的 attach 游标：since_seq 与已落库事件同步，旧字段兼容。"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import runs  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent import http_support  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from api import agent as api_agent  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeTransport, call, delta, make_view,
)


class _Handler:
    def __init__(self, stream_ok=True):
        self.payload = None
        self.status = 200
        self.frames = []
        self._stream_ok = stream_ok
        self.ended = False

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status
        return payload

    def _error(self, message, status=400):
        return self._json({"error": message}, status)

    def _stream_start(self):
        return self._stream_ok

    def _stream_write(self, text):
        self.frames.append(text)
        return True

    def _stream_end(self):
        self.ended = True


class _CursorSink:
    """模拟 SessionSink 的落库回调协议：每次落库通知运行登记表。"""

    def __init__(self):
        self.messages = []
        self.listener = None

    def set_persist_listener(self, listener):
        self.listener = listener

    def append(self, message):
        self.messages.append(message)
        if self.listener is not None:
            self.listener()

    def append_many(self, messages):
        self.messages.extend(messages)
        if self.listener is not None:
            self.listener()


def _event(kind, seq):
    return {"type": kind, "proto": 2, "seq": seq, "turn_id": "t_x", "agent_id": "root"}


class RunsCursorCase(unittest.TestCase):
    def setUp(self):
        self._old_hub = runs.HUB
        runs.HUB = runs.TurnRegistry()
        self.addCleanup(self._restore)

    def _restore(self):
        runs.HUB.reset()
        runs.HUB = self._old_hub

    def test_descriptor_keeps_old_fields_and_falls_back_to_event_count(self):
        job = runs.create("c1", "qwen", CancelSignal())
        empty = job.descriptor()
        for key in ("conv", "turn_id", "model", "started_at"):
            self.assertIn(key, empty)
        self.assertEqual((empty["conv"], empty["model"]), ("c1", "qwen"))
        self.assertEqual((empty["since_seq"], empty["event_seq"]), (0, 0))
        job.publish(_event("turn.started", 1))
        job.publish(_event("message.delta", 2))
        desc = job.descriptor()
        self.assertEqual(desc["conv"], "c1")
        self.assertEqual(desc["turn_id"], job.turn_id)
        self.assertEqual(desc["model"], "qwen")
        self.assertEqual(desc["started_at"], job.started_at)
        self.assertEqual((desc["since_seq"], desc["event_seq"]), (2, 2),
                         "没有落库提供者时游标回退为当前事件数")

    def test_persisted_cursor_only_advances_on_persist_and_is_monotonic(self):
        job = runs.create("c1", "qwen", CancelSignal())
        job.enable_persisted_cursor()
        job.publish(_event("turn.started", 1))
        job.publish(_event("message.delta", 2))
        desc = job.descriptor()
        self.assertEqual((desc["since_seq"], desc["event_seq"]), (0, 2),
                         "尚未落库的事件不能被游标跳过")
        job.mark_persisted()
        self.assertEqual(job.persisted_seq, 2)
        job.publish(_event("message.delta", 3))
        self.assertEqual(job.descriptor()["since_seq"], 2)
        job.mark_persisted(1)
        self.assertEqual(job.persisted_seq, 2, "游标不能倒退")
        job.mark_persisted(999)
        self.assertEqual(job.persisted_seq, 3, "游标不能超过已缓冲事件数")
        job.publish({"type": "turn.finished", "proto": 2, "seq": 4,
                     "turn_id": job.turn_id, "agent_id": "root", "finish_reason": "stop",
                     "message": {}})
        runs.finish(job)
        self.assertEqual(runs.list_active(), [], "已结束回合不进入活跃列表")
        active_desc = runs.describe("c1", job.turn_id)
        self.assertIsNotNone(active_desc, "已完成回合在 TTL 内仍可描述")
        self.assertEqual(active_desc["turn_id"], job.turn_id)
        self.assertEqual(active_desc["since_seq"], 3)
        self.assertEqual(active_desc["event_seq"], 4)
        self.assertIsNone(runs.describe("c1", "t_missing"))
        self.assertIsNone(runs.describe("missing-conv"))

    def test_attach_from_descriptor_since_seq_replays_only_unseen_events(self):
        job = runs.create("c1", "qwen", CancelSignal())
        job.enable_persisted_cursor()
        job.publish(_event("turn.started", 1))
        job.publish(_event("message.delta", 2))
        job.mark_persisted()
        first = job.descriptor()
        self.assertEqual(first["since_seq"], 2)
        job.publish({"type": "message.delta", "proto": 2, "seq": 3,
                     "turn_id": job.turn_id, "agent_id": "root", "channel": "content",
                     "text": "后半段"})
        job.publish({"type": "turn.finished", "proto": 2, "seq": 4,
                     "turn_id": job.turn_id, "agent_id": "root", "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "后半段"}})
        runs.finish(job)
        desc = runs.describe("c1", job.turn_id)
        self.assertEqual((desc["since_seq"], desc["event_seq"]), (2, 4))
        h = _Handler()
        api_agent.post_1b_agent_attach(
            h, "/api/agent/attach",
            {"conv": "c1", "turn_id": job.turn_id, "since_seq": desc["since_seq"]}, None)
        self.assertTrue(h.ended)
        types = [json.loads(block.split("\ndata: ", 1)[1])["type"]
                 for block in h.frames]
        self.assertEqual(types, ["message.delta", "turn.finished"],
                         "从描述符游标续订只重放未落库之后的事件")
        self.assertNotIn("turn.started", types)

    def test_runs_http_payload_includes_since_seq_and_old_fields(self):
        job = runs.create("c1", "qwen", CancelSignal())
        job.enable_persisted_cursor()
        job.publish(_event("turn.started", 1))
        job.publish(_event("message.delta", 2))
        job.mark_persisted(1)
        h = _Handler()
        api_agent.post_1d_agent_runs(h, "/api/agent/runs", {}, None)
        self.assertEqual(h.status, 200)
        self.assertTrue(h.payload["ok"])
        entry = next(r for r in h.payload["runs"] if r["conv"] == "c1")
        for key in ("conv", "turn_id", "model", "started_at"):
            self.assertIn(key, entry)
        self.assertEqual(entry["turn_id"], job.turn_id)
        self.assertEqual(entry["since_seq"], 1)
        self.assertEqual(entry["event_seq"], 2)

    def test_session_sink_listener_advances_cursor_after_real_persist(self):
        job = runs.create("c1", "qwen", CancelSignal())
        sink = http_support.SessionSink("c1")
        http_support.bind_run_cursor({"session": sink}, job)
        job.publish(_event("turn.started", 1))
        with mock.patch("agent.sessions.append") as appended, \
                mock.patch("agent.sessions.append_many") as appended_many:
            sink.append({"role": "assistant", "content": "答"})
            self.assertEqual(job.descriptor()["since_seq"], 1)
            appended.assert_called_once()
            job.publish(_event("tool.call", 2))
            sink.append_many([{"role": "tool", "content": "ok"}])
            self.assertEqual(job.descriptor()["since_seq"], 2)
            appended_many.assert_called_once()
        job.publish(_event("turn.finished", 3))
        self.assertEqual(job.descriptor()["since_seq"], 2)
        runs.drop(job)

    def test_real_loop_persist_advances_descriptor_cursor(self):
        job = runs.create("c1", "qwen", CancelSignal())
        sink = _CursorSink()
        http_support.bind_run_cursor({"session": sink}, job)
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1")],
                       usage={"prompt_tokens": 20, "completion_tokens": 2})],
            [delta("答"), StreamEnd(finish_reason="stop",
                                   usage={"prompt_tokens": 30, "completion_tokens": 3})],
        ])
        executor = FakeExecutor([ToolOutcome(ok=True, output="ok")])
        view = make_view(ctx=8192, actual_ctx=8192, max_tokens=512, tools_tier="t3")
        for event in lp.run_turn(
                view=view, user_message={"role": "user", "content": "问题"},
                transport=transport, executor=executor, session=sink, tools=TOOLS,
                turn_id=job.turn_id):
            job.publish(event)
        runs.finish(job)
        desc = job.descriptor()
        self.assertGreater(desc["since_seq"], 0)
        self.assertLessEqual(desc["since_seq"], desc["event_seq"])
        self.assertEqual(desc["event_seq"], job.count())
        self.assertTrue(any(m.get("role") == "assistant" for m in sink.messages))
        self.assertEqual(sink.messages[-1]["role"], "assistant")


if __name__ == "__main__":
    unittest.main()
