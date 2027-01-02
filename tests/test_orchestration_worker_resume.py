# -*- coding: utf-8 -*-
"""编排边界：manager_worker 中间状态显式续跑（保留已完成 worker、只重跑未完成）。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import orchestration_resume as resume_mod  # noqa: E402
from agent import orchestration_tools as tool_mod  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.executor import Executor, ToolOutcome  # noqa: E402
from agent.orchestration_state import ConversationRun  # noqa: E402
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
SPAWN = tool_mod.internal_tool_schema("spawn_agent")


def _end(calls=None, text=""):
    script = []
    if text:
        script.append(delta(text))
    script.append(StreamEnd(finish_reason="tool_calls" if calls else "stop",
                            tool_calls=list(calls or []), usage=dict(USAGE)))
    return script


def _view(**over):
    base = {
        "orchestration": "manager_worker",
        "tool_limits": {"read_file": 12, "web_search": 12},
    }
    base.update(over)
    return make_view(**base)


def _limits(tmp, **over):
    base = {"orchestration_root": str(tmp)}
    base.update(over)
    return base


def _parent(store, *, turn="t_parent", budget=None):
    run_state = ConversationRun.new(turn, "c1", strategy="manager_worker")
    done = run_state.spawn_worker("root", task="已完成任务", tools=["read_file"],
                                  budget={"max_rounds": 2})
    done.start()
    done.finish(result_ref="tool_result", summary="已完成结果",
                usage={"rounds": 1, "total_tokens": 14})
    interrupted = run_state.spawn_worker("root", task="继续读取", tools=["read_file"],
                                         budget={"max_rounds": 2})
    interrupted.start()
    interrupted.status = "interrupted"
    interrupted.finished_at = 2.0
    queued = run_state.spawn_worker("root", task="补充读取", tools=["read_file"],
                                    budget={"max_rounds": 2})
    run_state.status = "interrupted"
    if budget is not None:
        run_state.budget = dict(budget)
    store.save(run_state)
    return run_state, done.id, interrupted.id, queued.id


class WorkerResumePreviewCase(unittest.TestCase):
    def test_preview_keeps_done_workers_and_only_retries_unfinished(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _run, done_id, interrupted_id, queued_id = _parent(store)
            preview = resume_mod.preview("c1", "t_parent", store=store)
            self.assertEqual(preview["strategy"], "manager_worker")
            self.assertEqual(preview["remaining"], [interrupted_id, queued_id])
            self.assertEqual(preview["completed"], [done_id])
            self.assertEqual(preview["remaining_workers"], [interrupted_id, queued_id])
            self.assertEqual(preview["completed_workers"], [done_id])
            self.assertIsNone(preview["plan"])
            self.assertEqual(preview["plan_id"], "")
            nodes = {item["id"]: item for item in preview["workers"]}
            self.assertEqual(nodes[done_id]["status"], "done")
            self.assertEqual(nodes[done_id]["summary"], "已完成结果")
            self.assertEqual(nodes[interrupted_id]["status"], "queued")
            self.assertEqual(nodes[interrupted_id]["task"], "继续读取")
            self.assertIn("内部状态", preview["recoverable_boundary"])
            report = resume_mod.prompt_for(preview, "zh")
            self.assertIn("只重试", report)
            self.assertIn("继续读取", report)
            self.assertIn("补充读取", report)
            self.assertNotIn("\u7528\u6237", report)
            english = resume_mod.prompt_for(preview, "en")
            self.assertIn("unfinished workers", english)
            self.assertNotIn("user", english.lower())
            # 预览不写盘：父 worker 状态保持中断/排队
            loaded = store.load("c1", "t_parent")
            self.assertEqual(loaded.workers[interrupted_id].status, "interrupted")
            self.assertEqual(loaded.workers[queued_id].status, "queued")

    def test_preview_rejects_linear_and_empty_worker_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            linear = ConversationRun.new("t_linear", "c1", strategy="linear")
            linear.status = "interrupted"
            store.save(linear)
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_linear", store=store)
            self.assertEqual(ctx.exception.code, "not_plan")
            empty = ConversationRun.new("t_empty", "c1", strategy="manager_worker")
            empty.status = "interrupted"
            store.save(empty)
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_empty", store=store)
            self.assertEqual(ctx.exception.code, "nothing_left")


class WorkerResumeTurnCase(unittest.TestCase):
    def test_resume_reruns_only_unfinished_workers_and_shares_parent_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            parent_budget = {"used": {"rounds": 5, "active_ms": 100, "total_tokens": 100},
                             "limits": {"max_rounds": 24, "max_active_ms": 60000,
                                        "max_total_tokens": 10000}}
            run_state, done_id, interrupted_id, queued_id = _parent(
                store, budget=parent_budget)
            scripts = [
                _end(calls=[call("w1", "read_file", '{"path":"README.md"}')]),
                _end(text="重跑继续完成"),
                _end(text="重跑补充完成"),
                _end(text="主代理汇总"),
            ]
            transport = FakeTransport(scripts)
            events, executor, _session = run(
                transport, executor=FakeExecutor([ToolOutcome(True, "重跑读取结果")]),
                session=FakeSession(), view=_view(), tools=[*TOOLS, SPAWN],
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            self.assertEqual(events[-1].finish_reason, "stop")
            self.assertEqual(events[-1].message["content"], "主代理汇总")
            self.assertEqual(executor.calls, [("read_file", {"path": "README.md"})],
                             "已完成 worker 的工具不得重放，只执行未完成 worker")
            self.assertEqual(len(transport.payloads), 4)
            self.assertIn("继续读取", transport.payloads[0]["messages"][1]["content"])
            system = transport.payloads[-1]["messages"][0]["content"]
            self.assertIn("【worker 续跑】", system)
            self.assertIn("已完成结果", system)
            self.assertIn("重跑继续完成", system)
            child = store.load("c1", "t_fix")
            self.assertEqual(child.parent_turn_id, "t_parent")
            self.assertEqual(child.status, "done")
            self.assertEqual(child.workers[done_id].status, "done")
            self.assertEqual(child.workers[done_id].summary, "已完成结果")
            self.assertEqual(child.workers[done_id].result_ref, "tool_result")
            self.assertEqual(child.workers[done_id].usage,
                             {"rounds": 1, "total_tokens": 14})
            self.assertEqual(child.workers[interrupted_id].status, "done")
            self.assertEqual(child.workers[interrupted_id].summary, "重跑继续完成")
            self.assertEqual(child.workers[queued_id].status, "done")
            self.assertEqual(child.workers[queued_id].summary, "重跑补充完成")
            self.assertEqual(child.resume_info["completed_workers"], [done_id])
            self.assertEqual(child.resume_info["remaining_workers"],
                             [interrupted_id, queued_id])
            self.assertEqual(child.resume_info["budget_policy"], "shared_parent_budget")
            self.assertTrue(child.resume_info["budget_shared"])
            self.assertEqual(child.budget["used"]["rounds"], 9)
            self.assertEqual(child.budget["used"]["total_tokens"], 156)
            self.assertEqual(child.budget["limits"]["max_rounds"], 24)
            parent = store.load("c1", "t_parent")
            self.assertEqual(parent.resumed_by, "t_fix")
            self.assertEqual(parent.workers[done_id].status, "done")
            self.assertEqual(parent.workers[interrupted_id].status, "interrupted")
            self.assertEqual(parent.workers[queued_id].status, "queued")
            self.assertEqual(parent.budget, parent_budget)
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.load_workers(store, "c1", "t_parent",
                                        child_turn_id="t_second")
            self.assertEqual(ctx.exception.code, "already_resumed")

    def test_resumed_worker_approval_keeps_worker_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _state, _done_id, interrupted_id, _queued_id = _parent(store)
            calls = []

            def _runner(payload):
                calls.append(dict(payload))
                return {"ok": True, "output": "批准后读取"}

            def _waiter(ticket, should_stop=None):
                return "allow"

            executor = Executor(
                _view(), headless=False, interactive=True,
                precheck=lambda *a, **k: {"needs_confirm": True, "reason": "读取需要确认",
                                          "risks": []},
                runner=_runner,
                requester=lambda *a, **k: {
                    "ticket": "tk-1", "expires_at": 4102444800},
                waiter=_waiter,
                refuser=lambda *a, **k: None,
            )
            scripts = [
                _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
                _end(text="带审批的重跑完成"),
                _end(text="补充读取完成"),
                _end(text="主代理最终结果"),
            ]
            events, _executor, _session = run(
                FakeTransport(scripts), executor=executor, session=FakeSession(),
                view=_view(), tools=[*TOOLS, SPAWN],
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            approval_event = next(e for e in events if e.type == "tool.approval")
            self.assertEqual(approval_event.agent_id, interrupted_id)
            self.assertEqual(approval_event.call_id, interrupted_id + ":r1:w1")
            self.assertEqual(approval_event.ticket, "tk-1")
            self.assertEqual(calls[0]["ticket"], "tk-1")
            child = store.load("c1", "t_fix")
            record = next(item for item in child.approvals
                          if item["call_id"] == interrupted_id + ":r1:w1")
            self.assertEqual(record["agent"], interrupted_id)
            self.assertEqual(record["decision"], "approved")
            self.assertEqual(record["ticket"], "tk-1")
            self.assertEqual(child.workers[interrupted_id].status, "done")

    def test_resume_cancel_cascades_and_child_can_continue_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _state, done_id, interrupted_id, queued_id = _parent(store)
            signal = CancelSignal()

            class AbortOnTool(FakeExecutor):
                def __init__(self, outcomes):
                    super().__init__(outcomes)
                    self.signal = signal

                def run(self, name, args, signal=None, force_confirm=""):
                    self.calls.append((name, dict(args)))
                    self.forced.append(force_confirm)
                    self.signal.abort("test cancel")
                    return ToolOutcome(True, "ok")

            scripts = [
                _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
            ]
            events, _executor, _session = run(
                FakeTransport(scripts), executor=AbortOnTool([]), session=FakeSession(),
                view=_view(), tools=[*TOOLS, SPAWN],
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}),
                signal=signal)
            self.assertTrue(signal.aborted)
            self.assertIn("abort", [e.finish_reason for e in events
                                    if e.type == "turn.finished"])
            child = store.load("c1", "t_fix")
            self.assertEqual(child.status, "interrupted")
            self.assertEqual(child.workers[interrupted_id].status, "cancelled")
            self.assertEqual(child.workers[queued_id].status, "interrupted")
            self.assertEqual(child.workers[done_id].status, "done")
            parent = store.load("c1", "t_parent")
            self.assertEqual(parent.resumed_by, "t_fix")
            preview = resume_mod.preview("c1", "t_fix", store=store)
            self.assertEqual(preview["completed"], [done_id])
            self.assertEqual(preview["remaining"], [interrupted_id, queued_id])
            # 只续跑一次：父已登记；从子回合继续允许
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_parent", store=store)
            self.assertEqual(ctx.exception.code, "already_resumed")

    def test_abandon_manager_worker_run_marks_workers_and_blocks_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            _state, done_id, interrupted_id, queued_id = _parent(store)
            out = resume_mod.abandon("c1", "t_parent", store=store)
            self.assertTrue(out["ok"])
            loaded = store.load("c1", "t_parent")
            self.assertTrue(loaded.abandoned)
            self.assertEqual(loaded.status, "cancelled")
            self.assertEqual(loaded.workers[done_id].status, "done")
            self.assertEqual(loaded.workers[interrupted_id].status, "interrupted")
            self.assertEqual(loaded.workers[queued_id].status, "interrupted")
            with self.assertRaises(resume_mod.ResumeError) as ctx:
                resume_mod.preview("c1", "t_parent", store=store)
            self.assertEqual(ctx.exception.code, "abandoned")

    def test_all_done_workers_resume_only_finishes_parent_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            run_state = ConversationRun.new("t_parent", "c1", strategy="manager_worker")
            done = run_state.spawn_worker("root", task="已完成任务", tools=["read_file"],
                                          budget={"max_rounds": 2})
            done.start()
            done.finish(result_ref="tool_result", summary="已完成结果")
            run_state.status = "interrupted"
            store.save(run_state)
            transport = FakeTransport([_end(text="汇总完成")])
            events, executor, _session = run(
                transport, executor=FakeExecutor([]), session=FakeSession(),
                view=_view(), tools=[*TOOLS, SPAWN],
                limits=_limits(tmp, resume={"parent_turn_id": "t_parent"}))
            self.assertEqual(events[-1].finish_reason, "stop")
            self.assertEqual(events[-1].message["content"], "汇总完成")
            self.assertEqual(executor.calls, [])
            self.assertEqual(len(transport.payloads), 1,
                             "没有未完成 worker 时不再重跑任何 worker")
            self.assertIn("已完成结果", transport.payloads[0]["messages"][0]["content"])
            child = store.load("c1", "t_fix")
            self.assertEqual(child.status, "done")
            self.assertEqual(child.workers[done.id].status, "done")
            self.assertEqual(child.resume_info["remaining_workers"], [])


if __name__ == "__main__":
    unittest.main()
