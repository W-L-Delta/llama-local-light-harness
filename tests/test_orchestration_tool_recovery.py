# -*- coding: utf-8 -*-
"""编排边界：部分流式文本、单工具已完成结果与进行中工具取消后的续跑恢复。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import orchestration_resume as resume_mod  # noqa: E402
from agent import orchestration_tools as tool_mod  # noqa: E402
from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent.executor import ExecutionCancelled  # noqa: E402
from agent.orchestration_state import ConversationRun, Plan  # noqa: E402
from agent.orchestration_store import OrchestrationStore  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS,
    FakeExecutor,
    FakeSession,
    FakeTransport,
    call,
    delta,
    make_view,
    run,
)

USAGE = {"prompt_tokens": 10, "completion_tokens": 4}
PARTIAL = "已返回的部分流式文本"
PLAN = {"goal": "核对 README", "steps": [
    {"title": "读取 README", "tools": ["read_file"]},
    {"title": "输出结论", "tools": []},
]}


def _end(calls=None, text=""):
    script = []
    if text:
        script.append(delta(text))
    script.append(StreamEnd(finish_reason="tool_calls" if calls else "stop",
                            tool_calls=list(calls or []), usage=dict(USAGE)))
    return script


def _view(**over):
    base = {"orchestration": "plan_execute",
            "tool_limits": {"read_file": 12, "web_search": 12}}
    base.update(over)
    return make_view(**base)


def _limits(tmp, **over):
    base = {"orchestration_root": str(tmp)}
    base.update(over)
    return base


def _run_turn(transport, executor, session, view, tools, limits,
              history=(), turn_id=""):
    events = list(lp.run_turn(
        view=view, user_message={"role": "user", "content": "问题"},
        transport=transport, executor=executor, session=session, tools=tools,
        limits=limits, history=history, turn_id=turn_id))
    E.validate(events)
    return events


def _assistant_calls(*ids):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"}}
                           for cid in ids]}


def _plan_parent(store, *, turn="t_parent", unclosed=("c1", "c2"),
                 statuses=("running", "pending")):
    run_state = ConversationRun.new(turn, "c1", strategy="plan_execute")
    plan = Plan.new("核对 README", [{"title": "步骤一"}, {"title": "步骤二"}])
    plan.set_ready()
    run_state.attach_plan(plan)
    plan.start()
    plan.status = "interrupted"
    for step, status in zip(plan.steps, statuses, strict=True):
        step.status = status
    run_state.status = "interrupted"
    run_state.unclosed_calls = list(unclosed)
    store.save(run_state)
    return run_state


class RecoveryHistoryCase(unittest.TestCase):
    def test_apply_reconciles_completed_tool_and_preserves_partial_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _plan_parent(store, unclosed=("c1", "c2"))
            history = [
                {"role": "assistant", "content": PARTIAL, "interrupted": True},
                _assistant_calls("c1", "c2"),
                {"role": "tool", "tool_call_id": "c1", "content": "已完成结果"},
            ]
            appended = []

            def _append(_conv, items):
                appended.extend(items)
                history.extend(items)

            with mock.patch("agent.sessions.load_messages", return_value=history), \
                    mock.patch("agent.sessions.append_many", side_effect=_append):
                preview = resume_mod.preview("c1", "t_parent", store=store)
                self.assertEqual(preview["dangling_calls"], ["c2"])
                self.assertEqual(preview["completed_tool_calls"], ["c1"])
                self.assertEqual(len(preview["partial_stream"]), 1)
                self.assertEqual(preview["partial_stream"][0]["preview"], PARTIAL)
                self.assertIn("内部状态", preview["recoverable_boundary"])
                out = resume_mod.apply("c1", "t_parent", store=store)
                self.assertEqual(out["repaired_calls"], ["c2"])
                self.assertEqual(out["completed_calls"], ["c1"])
                self.assertEqual(len(appended), 1)
                receipt = appended[0]
                self.assertEqual(receipt["tool_call_id"], "c2")
                for token in ("取消", "不会自动重放", "内部状态无法恢复"):
                    self.assertIn(token, receipt["content"])
                loaded = store.load("c1", "t_parent")
                self.assertEqual(loaded.completed_calls, ["c1"])
                self.assertEqual(loaded.interrupted_calls, ["c2"])
                self.assertNotIn("c1", loaded.interrupted_calls,
                                 "已有 tool 结果的调用不能补取消回执或标成中断")
                # 历史里的部分流式文本只保留一份；已完成结果未被改写
                partials = [m for m in history
                            if m.get("role") == "assistant" and m.get("interrupted")]
                self.assertEqual(len(partials), 1)
                self.assertEqual(partials[0]["content"], PARTIAL)
                self.assertEqual([m["content"] for m in history if m.get("role") == "tool"],
                                 ["已完成结果", receipt["content"]])
                # 第二次 apply 幂等：取消回执不算「已完成工具」，也不会重复写回执
                appended.clear()
                again = resume_mod.apply("c1", "t_parent", store=store)
                self.assertEqual(again["repaired_calls"], [])
                self.assertEqual(appended, [])
                self.assertEqual(store.load("c1", "t_parent").interrupted_calls, ["c2"])

    def test_resume_turn_does_not_replay_partial_text_or_completed_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _plan_parent(store, unclosed=("c1", "c2"))
            history = [
                {"role": "assistant", "content": PARTIAL, "interrupted": True},
                _assistant_calls("c1", "c2"),
                {"role": "tool", "tool_call_id": "c1", "content": "已完成结果"},
                {"role": "tool", "tool_call_id": "c2",
                 "content": resume_mod.INTERRUPT_NOTE},
            ]
            update = tool_mod.internal_tool_schema("update_plan")
            scripts = [
                _end(calls=[call("u1", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s1", "evidence": "已读取"},
                    ensure_ascii=False))]),
                _end(calls=[call("u2", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s2", "evidence": "结论完成"},
                    ensure_ascii=False))]),
                _end(text="续跑完成"),
            ]
            transport = FakeTransport(scripts)
            with mock.patch("agent.sessions.load_messages", return_value=history):
                applied = resume_mod.apply("c1", "t_parent", store=store)
                events, executor, _session = run(
                    transport, executor=FakeExecutor([]), session=FakeSession(),
                    view=_view(), tools=[*TOOLS, update],
                    history=history,
                    limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            self.assertEqual(applied["repaired_calls"], [])
            self.assertEqual(executor.calls, [], "已完成工具与部分文本都不能被重放")
            first = transport.payloads[0]
            serialized = [m.get("content") or "" for m in first["messages"]]
            self.assertEqual(sum(1 for text in serialized if PARTIAL in str(text)), 1,
                             "部分流式文本只在历史中出现一次，不重新流式下发")
            self.assertEqual(sum(1 for text in serialized
                                 if "已完成结果" in str(text)), 1)
            self.assertFalse(any(e.type == "message.delta" and PARTIAL in e.text
                                 for e in events), "续跑事件流不得重放旧的部分文本")
            child = store.load("c1", "t_fix")
            self.assertEqual(child.status, "done")
            self.assertEqual(child.plan.status, "done")
            self.assertEqual(child.resume_info["remaining"], ["s1", "s2"])
            self.assertEqual(child.resume_info["completed"], [])


class InflightToolCancelCase(unittest.TestCase):
    def test_inflight_tool_cancel_then_resume_continues_remaining_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            update = tool_mod.internal_tool_schema("update_plan")
            first_scripts = [
                _end(text=json.dumps(PLAN, ensure_ascii=False)),
                _end(calls=[call("c1", "read_file", '{"path":"README.md"}')]),
            ]
            first_executor = FakeExecutor([ExecutionCancelled("操作者取消")])
            session = FakeSession()
            first_events = _run_turn(
                FakeTransport(first_scripts), first_executor, session, _view(),
                [*TOOLS, update], _limits(tmp), turn_id="t_parent")
            self.assertEqual(first_executor.calls,
                             [("read_file", {"path": "README.md"})])
            self.assertEqual(first_events[-1].finish_reason, "abort")
            parent = store.load("c1", "t_parent")
            self.assertEqual(parent.status, "interrupted")
            self.assertEqual(parent.plan.steps[0].status, "interrupted")
            self.assertIn("c1", parent.interrupted_calls)
            cancel_receipts = [m for m in session.messages
                               if m.get("role") == "tool" and m.get("tool_call_id") == "c1"]
            self.assertEqual(len(cancel_receipts), 1)
            self.assertIn("取消", cancel_receipts[0]["content"])
            with mock.patch("agent.sessions.load_messages",
                            return_value=session.messages):
                preview = resume_mod.preview("c1", "t_parent", store=store)
                self.assertEqual(preview["remaining"], ["s1", "s2"])
                self.assertEqual(preview["dangling_calls"], [])
                self.assertEqual(preview["completed_tool_calls"], [],
                                 "取消回执不能被当成已完成工具结果")
                applied = resume_mod.apply("c1", "t_parent", store=store)
            self.assertEqual(applied["repaired_calls"], [])
            self.assertEqual(store.load("c1", "t_parent").interrupted_calls, ["c1"],
                             "进行中取消的调用保持中断标记")
            resume_scripts = [
                _end(calls=[call("u1", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s1", "evidence": "读取完成"},
                    ensure_ascii=False))]),
                _end(calls=[call("u2", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s2", "evidence": "结论完成"},
                    ensure_ascii=False))]),
                _end(text="从剩余计划继续完成"),
            ]
            transport = FakeTransport(resume_scripts)
            executor = FakeExecutor([])
            events = _run_turn(
                transport, executor, FakeSession(), _view(), [*TOOLS, update],
                _limits(tmp, resume={"parent_turn_id": "t_parent"}),
                history=session.messages, turn_id="t_child")
            self.assertEqual(events[-1].finish_reason, "stop")
            self.assertEqual(executor.calls, [], "进行中取消的工具不得自动重放")
            self.assertEqual(len(transport.payloads), 3,
                             "续跑直接进入剩余计划，不重新规划")
            child = store.load("c1", "t_child")
            self.assertEqual(child.parent_turn_id, "t_parent")
            self.assertEqual(child.resume_info["remaining"], ["s1", "s2"])
            self.assertEqual(child.plan.status, "done")
            self.assertEqual([step.status for step in child.plan.steps],
                             ["done", "done"])
            self.assertEqual(store.load("c1", "t_parent").resumed_by, "t_child")


if __name__ == "__main__":
    unittest.main()
