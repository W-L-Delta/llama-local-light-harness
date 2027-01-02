# -*- coding: utf-8 -*-
"""事件协议 v2 扩展事件：encode / 校验 / 信封与跨事件约束（设计 §16.2 / §17.2）。"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import events as E  # noqa: E402
from agent import events_v2 as V2  # noqa: E402

ENVELOPE = ["type", "proto", "seq", "turn_id", "agent_id"]


def _builder():
    b = E.Builder()
    started = b.started("t_1", "c_1", "m1", source="local", orchestration="linear",
                        budget={"max_rounds": 12, "max_active_ms": 300000,
                                "max_total_tokens": 60000})
    return b, started


def _full_stream():
    """覆盖全部 v2 扩展事件的合法事件流。"""
    b, started = _builder()
    events = [started]
    events.append(b.emit(V2.ModelUsage, round=1, prompt_tokens=100, completion_tokens=20,
                         cached_tokens=40, reasoning_tokens=5, prompt_ms=12.5,
                         predicted_per_second=30.0))
    events.append(b.emit(V2.ResourceQueued, request_id="req-1", resource="model_slot",
                         key="llama", reason="等待模型槽位", position=1))
    events.append(b.emit(V2.ResourceGranted, request_id="req-1", resource="model_slot",
                         key="llama", wait_ms=50, lease="lease-1"))
    events.append(b.emit(V2.AgentSpawned, agent="w1", parent="root", role="worker",
                         task="巡检仓库", model="qwen", tools=("read_file",),
                         budget={"max_rounds": 5}))
    events.append(b.emit(V2.AgentState, agent="w1", state="running", step="s1",
                         budget={"used": {"rounds": 1}}))
    events.append(b.emit(V2.PlanCreated, plan_id="p1", revision=1, goal="修复",
                         status="ready", steps=({"id": "s1", "status": "pending"},
                                                {"id": "s2", "status": "pending"})))
    events.append(b.emit(V2.PlanStepUpdated, plan_id="p1", step_id="s1", status="running",
                         revision=1))
    events.append(b.emit(V2.PlanUpdated, plan_id="p1", revision=2, status="replanning",
                         steps=({"id": "s1", "status": "running"},), reason="新信息"))
    events.append(b.tool_call("c1", "read_file", {"path": "a.md"}))
    events.append(b.emit(V2.ToolState, call_id="c1", state="queued", resource="read",
                         reason="等待只读工具池", position=2))
    events.append(b.emit(V2.ToolState, call_id="c1", state="running"))
    events.append(b.emit(V2.GuardWarning, reason="最近调用重复或连续无进展", scope="turn",
                         tool="read_file", repeated=2, no_progress_rounds=2,
                         text="【循环守卫】检测到重复调用"))
    events.append(b.emit(V2.GuardStop, reason="连续无进展轮次达到上限", scope="turn",
                         tool="read_file", repeated=3, no_progress_rounds=4,
                         text="【循环守卫】停止继续调用工具"))
    events.append(b.emit(V2.BudgetUpdated, kind="tokens", used=120, limit=600, scope="turn",
                         text="预算更新"))
    events.append(b.emit(V2.BudgetExhausted, kind="tokens", used=600, limit=600, scope="turn",
                         text="预算耗尽"))
    events.append(b.tool_result("c1", True, "ok"))
    events.append(b.emit(V2.AgentFinished, agent="w1", state="done", summary="完成",
                         result_ref="ref://r1", usage={"prompt_tokens": 10}))
    events.append(b.finished("t_1", "guard_stop", {"role": "assistant", "content": "收尾"},
                            usage={"prompt_tokens": 10},
                            usage_total={"prompt_tokens": 110, "completion_tokens": 20,
                                         "total_tokens": 130, "cached_tokens": 40,
                                         "peak_prompt_tokens": 100, "rounds": 1},
                            terminated_by={"kind": "guard_stop", "reason": "连续无进展",
                                           "scope": "turn"},
                            guard={"action": "stop", "reason": "连续无进展"},
                            budget={"used": {"rounds": 1}, "limits": {"max_rounds": 12}}))
    return events


class EncodeV2Case(unittest.TestCase):
    def test_every_new_event_encodes_with_envelope_and_stable_order(self):
        events = _full_stream()
        for ev in events:
            enc = E.encode(ev)
            self.assertEqual(list(enc.keys())[:5], ENVELOPE, ev.type)
            self.assertEqual(enc["type"], ev.type)
            self.assertEqual(enc["proto"], 2)
            self.assertEqual(enc["turn_id"], "t_1")
            self.assertEqual(enc["agent_id"], "root")
            self.assertEqual(enc, ev.encode())
            json.dumps(enc, ensure_ascii=False)

    def test_full_v2_stream_validates(self):
        events = _full_stream()
        E.validate(events)
        E.validate_stream(events)
        self.assertEqual([ev.seq for ev in events], list(range(1, len(events) + 1)))
        self.assertEqual(events[-1].finish_reason, "guard_stop")
        types = [ev.type for ev in events]
        for kind in ("model.usage", "tool.state", "guard.warning", "guard.stop",
                     "budget.updated", "budget.exhausted", "plan.created", "plan.updated",
                     "plan.step_updated", "agent.spawned", "agent.state", "agent.finished",
                     "resource.queued", "resource.granted"):
            self.assertIn(kind, types)

    def test_model_usage_shape(self):
        ev = V2.ModelUsage(round=2, prompt_tokens=100, completion_tokens=20, cached_tokens=40,
                           reasoning_tokens=5, prompt_ms=12.5, predicted_per_second=30.0,
                           seq=2, turn_id="t_1")
        self.assertEqual(E.encode(ev), {
            "type": "model.usage", "proto": 2, "seq": 2, "turn_id": "t_1",
            "agent_id": "root", "round": 2, "prompt_tokens": 100, "completion_tokens": 20,
            "cached_tokens": 40, "reasoning_tokens": 5, "prompt_ms": 12.5,
            "predicted_per_second": 30.0,
        })

    def test_agent_event_payload_keeps_child_identity_separate_from_envelope(self):
        b, _started = _builder()
        spawn = b.emit(V2.AgentSpawned, agent="w1", parent="root", role="worker", task="t")
        self.assertEqual(spawn.agent_id, "root")
        enc = E.encode(spawn)
        self.assertEqual(enc["agent_id"], "root")
        self.assertEqual(enc["agent"], "w1")
        self.assertEqual(enc["parent"], "root")


class ValidateV2Case(unittest.TestCase):
    def _ok(self):
        return _full_stream()

    def test_validate_stream_rejects_broken_stream(self):
        with self.assertRaises(E.ProtocolError):
            E.validate_stream([_builder()[1]])

    def test_tool_state_requires_open_call(self):
        b, started = _builder()
        with self.assertRaises(E.ProtocolError):
            E.validate([started, b.emit(V2.ToolState, call_id="ghost", state="running"),
                        b.finished("t_1", "stop")])
        b2, started2 = _builder()
        seq = [started2, b2.tool_call("c1", "read_file"),
               b2.tool_result("c1", True, "ok"),
               b2.emit(V2.ToolState, call_id="c1", state="running"),
               b2.finished("t_1", "stop")]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_tool_state_invalid_state(self):
        with self.assertRaises(E.ProtocolError):
            V2.ToolState(call_id="c1", state="exploded")

    def test_agent_spawn_requires_existing_parent_and_unique_child(self):
        b, started = _builder()
        with self.assertRaises(E.ProtocolError):
            E.validate([started, b.emit(V2.AgentSpawned, agent="w1", parent="ghost"),
                        b.finished("t_1", "stop")])
        b2, started2 = _builder()
        seq = [started2, b2.emit(V2.AgentSpawned, agent="w1", parent="root"),
               b2.emit(V2.AgentSpawned, agent="w1", parent="root"),
               b2.finished("t_1", "stop")]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)
        with self.assertRaises(E.ProtocolError):
            V2.AgentSpawned(agent="root", parent="root")

    def test_agent_finished_requires_known_child_and_only_once(self):
        b, started = _builder()
        with self.assertRaises(E.ProtocolError):
            E.validate([started, b.emit(V2.AgentFinished, agent="ghost", state="done"),
                        b.finished("t_1", "stop")])
        b2, started2 = _builder()
        seq = [started2, b2.emit(V2.AgentSpawned, agent="w1", parent="root"),
               b2.emit(V2.AgentFinished, agent="w1", state="done"),
               b2.emit(V2.AgentFinished, agent="w1", state="done"),
               b2.finished("t_1", "stop")]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)
        b3, started3 = _builder()
        with self.assertRaises(E.ProtocolError):
            E.validate([started3, b3.emit(V2.AgentFinished, agent="root", state="done"),
                        b3.finished("t_1", "stop")])

    def test_agent_state_requires_known_agent(self):
        b, started = _builder()
        with self.assertRaises(E.ProtocolError):
            E.validate([started, b.emit(V2.AgentState, agent="ghost", state="running"),
                        b.finished("t_1", "stop")])

    def test_worker_envelope_agent_must_be_spawned(self):
        b, started = _builder()
        seq = [started, b.emit(V2.ModelUsage, round=1, prompt_tokens=1,
                               completion_tokens=1, agent_id="ghost"),
               b.finished("t_1", "stop")]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)
        b2, started2 = _builder()
        ok = [started2, b2.emit(V2.AgentSpawned, agent="w1", parent="root"),
              b2.emit(V2.ModelUsage, round=1, prompt_tokens=1, completion_tokens=1,
                      agent_id="w1"),
              b2.finished("t_1", "stop")]
        E.validate(ok)

    def test_plan_events_order_and_revision(self):
        b, started = _builder()
        with self.assertRaises(E.ProtocolError):
            E.validate([started, b.emit(V2.PlanUpdated, plan_id="p1", revision=2),
                        b.finished("t_1", "stop")])
        b2, started2 = _builder()
        seq = [started2, b2.emit(V2.PlanCreated, plan_id="p1", revision=1),
               b2.emit(V2.PlanUpdated, plan_id="p1", revision=1),
               b2.finished("t_1", "stop")]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)
        b3, started3 = _builder()
        with self.assertRaises(E.ProtocolError):
            E.validate([started3, b3.emit(V2.PlanCreated, plan_id="p1"),
                        b3.emit(V2.PlanStepUpdated, plan_id="p1", step_id="s1",
                                status="running"),
                        b3.emit(V2.PlanStepUpdated, plan_id="p1", step_id="s1",
                                status="nonsense"),
                        b3.finished("t_1", "stop")])

    def test_budget_and_guard_field_validation(self):
        with self.assertRaises(E.ProtocolError):
            V2.BudgetUpdated(kind="weird", used=1, limit=2)
        with self.assertRaises(E.ProtocolError):
            V2.BudgetExhausted(kind="tokens", used=-1, limit=2)
        with self.assertRaises(E.ProtocolError):
            V2.GuardWarning(reason="")
        with self.assertRaises(E.ProtocolError):
            V2.GuardStop(reason="重复", scope="global")
        with self.assertRaises(E.ProtocolError):
            V2.ModelUsage(round=0)
        with self.assertRaises(E.ProtocolError):
            V2.ModelUsage(round=1, prompt_tokens=5, cached_tokens=6)
        with self.assertRaises(E.ProtocolError):
            V2.ResourceQueued(request_id="", resource="read")
        with self.assertRaises(E.ProtocolError):
            V2.ResourceGranted(request_id="r", resource="", wait_ms=1)

    def test_v2_event_rejected_in_proto1_stream(self):
        b = E.Builder(proto=1)
        started = b.started("t_1", "c_1", "m1")
        seq = [started, b.emit(V2.ModelUsage, round=1, prompt_tokens=1, completion_tokens=1),
               b.finished("t_1", "stop")]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)

    def test_resource_tool_call_link_checked(self):
        b, started = _builder()
        seq = [started, b.emit(V2.ResourceQueued, request_id="r1", resource="read",
                                tool_call_id="ghost"), b.finished("t_1", "stop")]
        with self.assertRaises(E.ProtocolError):
            E.validate(seq)


if __name__ == "__main__":
    unittest.main()
