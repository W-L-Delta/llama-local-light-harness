# -*- coding: utf-8 -*-
"""P0 遗留：显式中断续跑 / 放弃（核心状态、会话回执修复、安全续跑回合）。"""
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


def _end(calls=None, text=""):
    script = []
    if text:
        script.append(delta(text))
    script.append(StreamEnd(finish_reason="tool_calls" if calls else "stop",
                            tool_calls=list(calls or []), usage=dict(USAGE)))
    return script


def _view(**over):
    base = {
        "orchestration": "plan_execute",
        "tool_limits": {"read_file": 12, "web_search": 12},
    }
    base.update(over)
    return make_view(**base)


def _limits(tmp, **over):
    base = {"orchestration_root": str(tmp)}
    base.update(over)
    return base


def _parent(store, *, turn="t_parent", conv="c1", statuses=("done", "interrupted", "pending"),
            plan_status="interrupted", run_status="interrupted", max_replans=1, replans=0,
            evidence=None, errors=None, budget=None, usage=None, unclosed=None,
            resumed_by="", abandoned=False, strategy="plan_execute"):
    run_state = ConversationRun.new(turn, conv, strategy=strategy)
    if strategy == "plan_execute":
        titles = ["步骤%s" % (i + 1) for i in range(len(statuses))]
        plan = Plan.new("核对 README", [{"title": t} for t in titles],
                        max_replans=max_replans)
        plan.replans = int(replans)
        plan.set_ready()
        run_state.attach_plan(plan)
        plan.start()
        plan.status = plan_status
        for step, status in zip(plan.steps, statuses, strict=True):
            step.status = status
            if evidence and step.id in evidence:
                step.evidence.extend(evidence[step.id])
            if errors and step.id in errors:
                step.error = errors[step.id]
            if status == "running":
                step.started_at = 1.0
            if status in ("done", "failed", "skipped", "interrupted"):
                step.finished_at = 2.0
    run_state.status = run_status
    if budget is not None:
        run_state.budget = dict(budget)
    if usage is not None:
        run_state.usage = dict(usage)
    run_state.unclosed_calls = list(unclosed or [])
    run_state.resumed_by = resumed_by
    run_state.abandoned = abandoned
    store.save(run_state)
    return run_state


class ResumePreviewCase(unittest.TestCase):
    def test_preview_preserves_done_evidence_and_replan_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store, statuses=("done", "failed", "pending", "skipped"),
                    plan_status="interrupted", run_status="interrupted",
                    max_replans=1, replans=1,
                    evidence={"s1": ["证据一"], "s4": ["跳过原因"]},
                    errors={"s2": "临时失败"})
            preview = resume_mod.preview("c1", "t_parent", store=store)
            self.assertEqual(preview["remaining"], ["s2", "s3"])
            self.assertEqual(preview["completed"], ["s1", "s4"])
            self.assertEqual(preview["plan"]["replans"], 1)
            self.assertEqual(preview["plan"]["max_replans"], 1)
            steps = {item["id"]: item for item in preview["plan"]["steps"]}
            self.assertEqual(steps["s1"]["status"], "done")
            self.assertEqual(steps["s1"]["evidence"], ["证据一"])
            self.assertEqual(steps["s4"]["status"], "skipped")
            self.assertEqual(steps["s2"]["status"], "pending")
            self.assertEqual(steps["s2"]["error"], "")
            self.assertTrue(any("上次失败：临时失败" in entry
                                for entry in steps["s2"]["evidence"]))
            self.assertEqual(steps["s3"]["status"], "pending")
            # 预览不写盘：父记录保持原样
            loaded = store.load("c1", "t_parent")
            self.assertEqual(loaded.plan.steps[1].status, "failed")
            self.assertEqual(loaded.plan.steps[1].error, "临时失败")
            # 预览出来的计划沿用已用尽的重规划次数
            plan, _retry = resume_mod.plan_for_resume(loaded.plan)
            with self.assertRaises(ValueError):
                plan.replan(steps=[{"title": "新步骤"}])
            # 零上限经序列化仍保持 0（不被默认值 2 顶掉）
            zero = Plan.new("目标", [{"title": "a"}], max_replans=0)
            self.assertEqual(Plan.from_dict(zero.to_dict()).max_replans, 0)

    def test_preview_of_unrecovered_running_state_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store, statuses=("done", "running", "pending"),
                    plan_status="executing", run_status="executing")
            preview = resume_mod.preview("c1", "t_parent", store=store)
            self.assertEqual(preview["parent_status"], "interrupted")
            self.assertEqual(preview["remaining"], ["s2", "s3"])
            loaded = store.load("c1", "t_parent")
            self.assertEqual(loaded.status, "executing", "预览不得改写父运行状态")

    def test_prompt_lists_only_remaining_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store)
            preview = resume_mod.preview("c1", "t_parent", store=store)
            prompt = resume_mod.prompt_for(preview, "zh")
            self.assertIn("核对 README", prompt)
            self.assertIn("s2", prompt)
            self.assertIn("s3", prompt)
            self.assertIn("不要重复执行", prompt)
            self.assertNotIn("\u7528\u6237", prompt)
            english = resume_mod.prompt_for(preview, "en")
            self.assertIn("remaining steps", english)
            self.assertNotIn("user", english.lower())

    def test_preview_rejects_invalid_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "missing", store=store)
            self.assertEqual((ctx.exception.status, ctx.exception.code), (404, "not_found"))

            _parent(store, turn="t_linear", strategy="linear", statuses=())
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_linear", store=store)
            self.assertEqual(ctx.exception.code, "not_plan")

            _parent(store, turn="t_done", statuses=("done", "done"),
                    plan_status="done", run_status="done")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_done", store=store)
            self.assertEqual(ctx.exception.code, "not_interrupted")

            _parent(store, turn="t_left", statuses=("done", "skipped"),
                    plan_status="interrupted", run_status="interrupted")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_left", store=store)
            self.assertEqual(ctx.exception.code, "nothing_left")

            _parent(store, turn="t_resumed", resumed_by="t_child")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_resumed", store=store)
            self.assertEqual(ctx.exception.code, "already_resumed")

            _parent(store, turn="t_abandoned", abandoned=True)
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_abandoned", store=store)
            self.assertEqual(ctx.exception.code, "abandoned")

            _parent(store, turn="t_cancelled_plan", plan_status="cancelled",
                    run_status="interrupted")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_cancelled_plan", store=store)
            self.assertEqual(ctx.exception.code, "plan_cancelled")


class ResumeHistoryCase(unittest.TestCase):
    def _assistant(self, *ids):
        return {"role": "assistant", "content": "",
                "tool_calls": [{"id": cid, "type": "function",
                                "function": {"name": "read_file", "arguments": "{}"}}
                               for cid in ids]}

    def test_apply_repairs_tail_dangling_calls_with_cancel_receipts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store, statuses=("done", "interrupted", "pending"), unclosed=["c9"])
            history = [
                {"role": "user", "content": "继续任务"},
                self._assistant("c1", "c2"),
                {"role": "tool", "tool_call_id": "c1", "content": "已完成结果"},
            ]
            appended = []
            with mock.patch("agent.sessions.load_messages", return_value=history), \
                    mock.patch("agent.sessions.append_many",
                               side_effect=lambda conv, items: appended.extend(items)):
                out = resume_mod.apply("c1", "t_parent", store=store)
            self.assertEqual(out["repaired_calls"], ["c2"])
            self.assertEqual(len(appended), 1)
            self.assertEqual(appended[0]["role"], "tool")
            self.assertEqual(appended[0]["tool_call_id"], "c2")
            self.assertIn("取消", appended[0]["content"])
            self.assertIn("不会自动重放", appended[0]["content"])
            loaded = store.load("c1", "t_parent")
            self.assertEqual(loaded.status, "interrupted")
            self.assertEqual(loaded.interrupted_calls, ["c2", "c9"])
            self.assertEqual(loaded.plan.status, "interrupted")

    def test_apply_refuses_middle_dangling_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store)
            history = [
                {"role": "user", "content": "开始"},
                self._assistant("c1"),
                {"role": "user", "content": "又来"},
                self._assistant("c2"),
            ]
            with mock.patch("agent.sessions.load_messages", return_value=history), \
                    mock.patch("agent.sessions.append_many") as append_many:
                with self.assertRaises(resume_mod.ResumeError) as ctx:
                    resume_mod.apply("c1", "t_parent", store=store)
            self.assertEqual(ctx.exception.code, "history_dangling")
            append_many.assert_not_called()

    def test_apply_without_dangling_calls_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store)
            history = [{"role": "user", "content": "开始"},
                       {"role": "assistant", "content": "回答"}]
            with mock.patch("agent.sessions.load_messages", return_value=history), \
                    mock.patch("agent.sessions.append_many") as append_many:
                out = resume_mod.apply("c1", "t_parent", store=store)
            self.assertEqual(out["repaired_calls"], [])
            append_many.assert_not_called()


class ResumeTurnCase(unittest.TestCase):
    def test_resume_turn_skips_planning_and_completed_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            parent_budget = {"used": {"rounds": 5, "active_ms": 100, "total_tokens": 500},
                             "limits": {"max_rounds": 24, "max_active_ms": 60000,
                                        "max_total_tokens": 10000}}
            _parent(store, budget=parent_budget,
                    usage={"rounds": 5, "total_tokens": 500},
                    evidence={"s1": ["证据一"]})
            update = tool_mod.internal_tool_schema("update_plan")
            scripts = [
                _end(calls=[call("c1", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s2",
                     "evidence": "结论已写"}, ensure_ascii=False))]),
                _end(calls=[call("c2", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s3",
                     "evidence": "复核通过"}, ensure_ascii=False))]),
                _end(text="续跑完成"),
            ]
            transport = FakeTransport(scripts)
            events, executor, _session = run(
                transport, executor=FakeExecutor([]), session=FakeSession(),
                view=_view(), tools=[*TOOLS, update],
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            self.assertEqual(executor.calls, [], "续跑不得重放已完成步骤的工具")
            self.assertEqual(len(transport.payloads), 3, "续跑不应再调用规划模型")
            first = transport.payloads[0]
            self.assertIn("tools", first, "第一轮就是带工具的根回合")
            self.assertIn("【计划】", first["messages"][0]["content"])
            self.assertIn("核对 README", "".join(str(m.get("content") or "")
                                                for m in first["messages"]))
            plan_events = [e for e in events if e.type.startswith("plan.")]
            self.assertEqual(plan_events[0].type, "plan.created")
            created = plan_events[0]
            self.assertEqual(created.revision, 1)
            steps = {item["id"]: item for item in created.steps}
            self.assertEqual(steps["s1"]["status"], "done")
            self.assertEqual(steps["s1"]["evidence"], ["证据一"])
            self.assertEqual(steps["s2"]["status"], "pending")
            notes = [e.note for e in plan_events if e.type == "plan.step_updated"]
            self.assertIn("续跑：从剩余步骤开始", notes)
            child = store.latest("c1")
            self.assertEqual(child.status, "done")
            self.assertEqual(child.parent_turn_id, "t_parent")
            self.assertEqual([step.status for step in child.plan.steps],
                             ["done", "done", "done"])
            self.assertEqual(child.plan.steps[0].evidence, ["证据一"])
            self.assertIn("结论已写", child.plan.steps[1].evidence)
            self.assertIn("复核通过", child.plan.steps[2].evidence)
            self.assertEqual(child.plan.replans, 0)
            self.assertEqual(child.plan.max_replans, 1)
            self.assertEqual(child.resume_info["remaining"], ["s2", "s3"])
            self.assertEqual(child.resume_info["completed"], ["s1"])
            self.assertEqual(child.resume_info["budget_policy"], "shared_parent_budget")
            self.assertTrue(child.resume_info["budget_shared"])
            self.assertEqual(child.resume_info["parent_budget"], parent_budget)
            self.assertEqual(child.resume_info["shared_budget"]["remaining"]["rounds"], 19)
            # 父已用预算与用量并入新回合，新回合消耗继续累加（父 5 轮 + 子 3 轮）。
            self.assertEqual(child.budget["used"]["rounds"], 8)
            self.assertEqual(child.budget["used"]["total_tokens"], 542)
            self.assertGreaterEqual(child.budget["used"]["active_ms"], 100)
            self.assertEqual(child.usage["rounds"], 8)
            self.assertEqual(child.usage["total_tokens"], 542)
            self.assertEqual(child.budget["limits"]["max_rounds"], 24)
            parent = store.load("c1", "t_parent")
            self.assertEqual(parent.resumed_by, "t_fix")
            self.assertEqual(parent.budget, parent_budget, "父回合预算记录不得被改写")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_parent", store=store)
            self.assertEqual(ctx.exception.code, "already_resumed")

    def test_resume_turn_keeps_replan_limit_and_failure_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store, statuses=("done", "failed", "pending"), max_replans=0,
                    replans=0, errors={"s2": "上次工具超时"})
            update = tool_mod.internal_tool_schema("update_plan")
            scripts = [
                _end(calls=[call("c1", "update_plan", json.dumps(
                    {"action": "replan", "steps": [{"title": "新步骤"}]},
                    ensure_ascii=False))]),
                _end(calls=[call("c2", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s2", "evidence": "重试成功"},
                    ensure_ascii=False))]),
                _end(calls=[call("c3", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s3", "evidence": "完成"},
                    ensure_ascii=False))]),
                _end(text="完成"),
            ]
            events, _executor, _session = run(
                FakeTransport(scripts), executor=FakeExecutor([]), session=FakeSession(),
                view=_view(), tools=[*TOOLS, update],
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            results = {e.call_id: e for e in events if e.type == "tool.result"
                       and getattr(e, "agent_id", "root") == "root"}
            self.assertFalse(results["c1"].ok)
            self.assertIn("上限", results["c1"].output)
            self.assertTrue(results["c2"].ok)
            child = store.latest("c1")
            self.assertEqual(child.plan.max_replans, 0)
            self.assertEqual(child.plan.replans, 0)
            self.assertIn("上次失败：上次工具超时", child.plan.steps[1].evidence)
            self.assertIn("重试成功", child.plan.steps[1].evidence)
            self.assertEqual(child.status, "done")
            self.assertEqual(child.resume_info["budget_policy"], "shared_parent_budget")
            self.assertFalse(child.resume_info["budget_shared"],
                             "无父预算快照的旧记录回落新回合预算")
            self.assertEqual(child.budget["used"]["rounds"], 4)

    def test_resume_rejects_exhausted_parent_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            limits = {"max_rounds": 24, "max_active_ms": 60000, "max_total_tokens": 10000}
            cases = (("t_rounds", {"rounds": 24, "active_ms": 0, "total_tokens": 0}),
                     ("t_time", {"rounds": 0, "active_ms": 60000, "total_tokens": 0}),
                     ("t_tokens", {"rounds": 0, "active_ms": 0, "total_tokens": 10000}))
            for turn, used in cases:
                _parent(store, turn=turn, budget={"used": used, "limits": limits})
            for turn, _used in cases:
                with self.assertRaises(resume_mod.ResumeError) as ctx:
                    resume_mod.preview("c1", turn, store=store)
                self.assertEqual((ctx.exception.code, ctx.exception.status),
                                 ("budget_exhausted", 409))
                with self.assertRaises(resume_mod.ResumeError) as ctx:
                    resume_mod.load_plan(store, "c1", turn, child_turn_id="t_next")
                self.assertEqual(ctx.exception.code, "budget_exhausted")
            transport = FakeTransport([_end(text="不应走到模型")])
            events, executor, _session = run(
                transport, executor=FakeExecutor([]), session=FakeSession(),
                view=_view(), tools=TOOLS,
                limits=_limits(tmp, resume={"parent_turn_id": "t_rounds"}))
            self.assertEqual(transport.payloads, [])
            self.assertEqual(executor.calls, [])
            self.assertEqual(events[-1].finish_reason, "error")
            self.assertEqual(store.load("c1", "t_rounds").resumed_by, "")

    def test_resume_turn_stops_after_shared_budget_exhausts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            parent_budget = {"used": {"rounds": 23, "active_ms": 0, "total_tokens": 0},
                             "limits": {"max_rounds": 24, "max_active_ms": 60000,
                                        "max_total_tokens": 10000}}
            _parent(store, budget=parent_budget)
            update = tool_mod.internal_tool_schema("update_plan")
            transport = FakeTransport([
                _end(calls=[call("c1", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s2",
                     "evidence": "预算用尽前完成"}, ensure_ascii=False))]),
                _end(text="预算用尽，先总结"),
            ])
            events, executor, _session = run(
                transport, executor=FakeExecutor([]), session=FakeSession(),
                view=_view(), tools=[*TOOLS, update],
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            self.assertEqual(executor.calls, [])
            self.assertEqual(len(transport.payloads), 2, "父剩余 1 轮：工具轮后只能无工具收尾")
            self.assertNotIn("tools", transport.payloads[-1])
            self.assertEqual([e.type for e in events].count("budget.exhausted"), 1)
            self.assertEqual(events[-1].finish_reason, "budget_exhausted")
            self.assertEqual(events[-1].message["content"], "预算用尽，先总结")
            child = store.latest("c1")
            self.assertGreaterEqual(child.budget["used"]["rounds"], 24)
            self.assertLessEqual(len(transport.payloads), 2, "预算耗尽后不得再发起带工具轮次")

    def test_resumed_child_budget_chains_cumulatively_into_next_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            limits = {"max_rounds": 24, "max_active_ms": 60000, "max_total_tokens": 10000}
            _parent(store, turn="t_root", resumed_by="t_child",
                    budget={"used": {"rounds": 5, "active_ms": 100, "total_tokens": 500},
                            "limits": limits})
            _parent(store, turn="t_child",
                    budget={"used": {"rounds": 8, "active_ms": 200, "total_tokens": 542},
                            "limits": limits},
                    usage={"rounds": 8, "total_tokens": 542})
            update = tool_mod.internal_tool_schema("update_plan")
            scripts = [
                _end(calls=[call("c1", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s2", "evidence": "已完成"},
                    ensure_ascii=False))]),
                _end(calls=[call("c2", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s3", "evidence": "复核通过"},
                    ensure_ascii=False))]),
                _end(text="再次续跑完成"),
            ]
            transport = FakeTransport(scripts)
            events, _executor, _session = run(
                transport, executor=FakeExecutor([]), session=FakeSession(),
                view=_view(), tools=[*TOOLS, update],
                limits=_limits(tmp, resume={"parent_turn_id": "t_child"}))
            self.assertEqual(events[-1].finish_reason, "stop")
            child = store.latest("c1")
            self.assertEqual(child.parent_turn_id, "t_child")
            self.assertEqual(child.resume_info["parent_budget"]["used"]["rounds"], 8)
            self.assertEqual(child.resume_info["shared_budget"]["remaining"]["rounds"], 16)
            self.assertEqual(child.budget["used"]["rounds"], 11)
            self.assertEqual(child.budget["used"]["total_tokens"], 584)
            self.assertEqual(child.usage["rounds"], 11)
            self.assertEqual(child.usage["total_tokens"], 584)
            self.assertEqual(child.budget["limits"]["max_rounds"], 24)
            for turn in ("t_root", "t_child"):
                with self.assertRaises(resume_mod.ResumeError) as ctx:
                    resume_mod.preview("c1", turn, store=store)
                self.assertEqual(ctx.exception.code, "already_resumed")

    def test_resume_requires_plan_execute_strategy(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store)
            transport = FakeTransport([_end(text="不应走到模型")])
            events, executor, _session = run(
                transport, executor=FakeExecutor([]), session=FakeSession(),
                view=_view(orchestration="manager_worker"), tools=TOOLS,
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            self.assertEqual(transport.payloads, [])
            self.assertEqual(executor.calls, [])
            self.assertEqual(events[-1].finish_reason, "error")
            self.assertTrue(events[-1].message.get("failed"))
            self.assertEqual(store.load("c1", "t_parent").resumed_by, "")

    def test_resume_rejects_unknown_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = FakeTransport([_end(text="不应走到模型")])
            events, _executor, _session = run(
                transport, executor=FakeExecutor([]), session=FakeSession(),
                view=_view(), tools=TOOLS,
                limits=_limits(tmp, resume={"parent_turn_id": "missing"}))
            self.assertEqual(transport.payloads, [])
            self.assertEqual(events[-1].finish_reason, "error")


class AbandonCase(unittest.TestCase):
    def test_abandon_marks_cancelled_and_blocks_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store, statuses=("done", "interrupted", "pending"))
            out = resume_mod.abandon("c1", "t_parent", store=store)
            self.assertTrue(out["ok"])
            self.assertFalse(out["already"])
            loaded = store.load("c1", "t_parent")
            self.assertTrue(loaded.abandoned)
            self.assertEqual(loaded.status, "cancelled")
            self.assertEqual(loaded.plan.status, "cancelled")
            self.assertIn("放弃", loaded.termination_reason)
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_parent", store=store)
            self.assertEqual(ctx.exception.code, "abandoned")
            again = resume_mod.abandon("c1", "t_parent", store=store)
            self.assertTrue(again["already"])

    def test_abandon_refuses_resumed_or_non_interrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _parent(store, turn="t_child_parent", resumed_by="t_child")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.abandon("c1", "t_child_parent", store=store)
            self.assertEqual(ctx.exception.code, "already_resumed")
            _parent(store, turn="t_done", statuses=("done", "done"),
                    plan_status="done", run_status="done")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.abandon("c1", "t_done", store=store)
            self.assertEqual(ctx.exception.code, "not_interrupted")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.abandon("c1", "missing", store=store)
            self.assertEqual(ctx.exception.status, 404)


class RecoveryStateCase(unittest.TestCase):
    def test_recovery_cancels_pending_approvals_and_preserves_attribution(self):
        run_state = ConversationRun.new("t_ap", "c_ap", strategy="manager_worker")
        run_state.note_approval("w:r1:c1", "worker_1", "read_file", "越界")
        run_state.note_approval("c2", "root", "write_file", "上限")
        run_state.resolve_approval("c2", "approved")
        worker = run_state.spawn_worker("root", task="调研", tools=["read_file"])
        worker.start()
        run_state.unclosed_calls = ["call_x"]
        changed = run_state.recover_interrupted()
        self.assertIn("approval:w:r1:c1", changed["changed"])
        by_call = {item["call_id"]: item for item in run_state.approvals}
        self.assertEqual(by_call["w:r1:c1"]["decision"], "cancelled")
        self.assertEqual(by_call["w:r1:c1"]["agent"], "worker_1")
        self.assertEqual(by_call["c2"]["decision"], "approved")
        self.assertEqual(run_state.workers[worker.id].status, "interrupted")
        self.assertEqual(run_state.interrupted_calls, ["call_x"])

    def test_run_state_roundtrip_keeps_new_fields(self):
        run_state = ConversationRun.new("t_rt", "c_rt", strategy="plan_execute")
        run_state.note_approval("c1", "root", "read_file", "确认")
        run_state.resolve_approval("c1", "denied")
        run_state.resume_info = {"mode": "resume", "remaining": ["s2"]}
        run_state.abandoned = False
        run_state.resumed_by = "t_next"
        loaded = ConversationRun.from_dict(json.loads(json.dumps(run_state.to_dict())))
        self.assertEqual(loaded.approvals[0]["decision"], "denied")
        self.assertEqual(loaded.approvals[0]["agent"], "root")
        self.assertEqual(loaded.resume_info["remaining"], ["s2"])
        self.assertEqual(loaded.resumed_by, "t_next")
        self.assertFalse(loaded.abandoned)
        # 旧记录缺字段时仍可加载
        old = run_state.to_dict()
        for key in ("approvals", "resume_info", "abandoned", "resumed_by"):
            old.pop(key, None)
        old_loaded = ConversationRun.from_dict(old)
        self.assertEqual(old_loaded.approvals, [])
        self.assertEqual(old_loaded.resume_info, {})
        self.assertFalse(old_loaded.abandoned)
        self.assertEqual(old_loaded.resumed_by, "")

    def test_state_summary_exposes_approvals_and_resume_markers(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            run_state = ConversationRun.new("t_api2", "c_api2", strategy="plan_execute")
            plan = Plan.new("目标", [{"title": "步骤一"}])
            plan.set_ready()
            run_state.attach_plan(plan)
            run_state.parent_turn_id = "t_prev"
            run_state.resume_info = {"mode": "resume", "remaining": ["s1"]}
            run_state.resumed_by = "t_next"
            run_state.note_approval("call_1", "worker_9", "read_file", "越界")
            run_state.resolve_approval("call_1", "approved")
            store.save(run_state)
            item = store.state_summary()["runs"][0]
            self.assertEqual(item["parent_turn_id"], "t_prev")
            self.assertEqual(item["resumed_by"], "t_next")
            self.assertEqual(item["resume_info"]["remaining"], ["s1"])
            self.assertEqual(item["approvals"][0]["agent"], "worker_9")
            self.assertEqual(item["approvals"][0]["decision"], "approved")
            self.assertFalse(item["abandoned"])


if __name__ == "__main__":
    unittest.main()
