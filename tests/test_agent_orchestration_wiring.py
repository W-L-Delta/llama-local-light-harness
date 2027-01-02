# -*- coding: utf-8 -*-
"""P0-8 接线：策略字段、计划-执行真实调用、受控 worker 与持久化恢复。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import events as E  # noqa: E402
from agent import loop as lp  # noqa: E402
from agent import orchestration_tools as tool_mod  # noqa: E402
from agent.executor import ToolOutcome  # noqa: E402
from agent.orchestration_state import (  # noqa: E402
    ConversationRun,
    Plan,
    normalize_strategy,
)
from agent.orchestration_store import OrchestrationStore  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402
from modelcards_fields import _policy_fields  # noqa: E402
from tool_surface_admin import apply_surface_fields  # noqa: E402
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
PLAN = {
    "goal": "核对 README",
    "steps": [
        {"title": "读取 README", "acceptance": "摘要与原文一致", "tools": ["read_file"]},
        {"title": "输出核对结论", "acceptance": "结论可核验", "tools": []},
    ],
}
WRITE_TOOL = {
    "type": "function",
    "function": {"name": "write_file", "description": "写", "parameters": {}},
}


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
        "tool_limits": {"read_file": 12, "web_search": 12, "write_file": 12},
    }
    base.update(over)
    return make_view(**base)


def _limits(tmp, **over):
    base = {"orchestration_root": str(tmp)}
    base.update(over)
    return base


class StrategyFieldsCase(unittest.TestCase):
    def test_default_linear_unmodified(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = make_view()
            self.assertEqual(view.orchestration, "linear")
            self.assertEqual(normalize_strategy("bogus"), "linear")
            transport = FakeTransport([_end(text="直接回答")])
            events, _executor, _session = run(
                transport, view=view, limits=_limits(tmp))
            kinds = [event.type for event in events]
            self.assertNotIn("plan.created", kinds)
            self.assertNotIn("agent.spawned", kinds)
            self.assertEqual(len(transport.payloads), 1)
            self.assertNotIn("tools", transport.payloads[0])
            self.assertFalse(Path(tmp).exists() and any(Path(tmp).iterdir()))

    def test_policy_field_reads_orchestration_and_defaults_linear(self):
        default = _policy_fields({}, "base", "gpu", True)
        self.assertEqual(default["orchestration"], "linear")
        values = {"base": {"orchestration": "manager_worker"}}
        chosen = _policy_fields(values, "base", "base", True)
        self.assertEqual(chosen["orchestration"], "manager_worker")
        bad = _policy_fields({"base": {"orchestration": "unknown"}}, "base", "base", True)
        self.assertEqual(bad["orchestration"], "linear")

    def test_apply_surface_fields_persists_and_rejects_unknown_strategy(self):
        update = {}
        self.assertTrue(apply_surface_fields({"orchestration": "plan_execute"}, update))
        self.assertEqual(update["orchestration"], "plan_execute")
        with self.assertRaises(ValueError):
            apply_surface_fields({"orchestration": "bogus"}, {})

    def test_internal_tools_follow_strategy_and_do_not_enter_linear(self):
        base = [TOOLS[0]]
        linear = tool_mod.with_internal_tools(make_view(), base)
        self.assertEqual([item["function"]["name"] for item in linear], ["read_file"])
        plan = tool_mod.with_internal_tools(make_view(orchestration="plan_execute"), base)
        self.assertEqual([item["function"]["name"] for item in plan],
                         ["read_file", "update_plan"])
        manager = tool_mod.with_internal_tools(
            make_view(orchestration="manager_worker"), base)
        self.assertEqual([item["function"]["name"] for item in manager],
                         ["read_file", "spawn_agent"])
        self.assertIsNone(tool_mod.with_internal_tools(
            make_view(orchestration="plan_execute"), None))
        from agent import runtime

        real = runtime.tools_schema(_view(), "zh", level="read") or []
        self.assertIn("update_plan", [item["function"]["name"] for item in real])

    def test_trust_update_persists_orchestration_strategy(self):
        from unittest import mock

        import ctl

        values = {"model": {"model": "m.gguf"}, "gpu": {},
                  "models": {"active": "base"}}
        with mock.patch.object(ctl, "parse_conf", return_value=values), \
                mock.patch.object(ctl, "all_roles", return_value=["base"]), \
                mock.patch.object(ctl, "backup_conf"), \
                mock.patch.object(ctl, "update_conf") as update_conf, \
                mock.patch.object(ctl, "trust_policy", return_value={}), \
                mock.patch.object(ctl, "log"):
            ctl.set_trust({"model": "base", "orchestration": "manager_worker"})
        update_conf.assert_called_once()
        self.assertEqual(
            update_conf.call_args[0][0]["gpu"]["orchestration"],
            "manager_worker")


class PlanExecuteCase(unittest.TestCase):
    def test_plan_generation_success_injects_plan_and_persists_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = FakeTransport([
                _end(text=json.dumps(PLAN, ensure_ascii=False)),
                _end(text="按计划完成"),
            ])
            events, _executor, _session = run(
                transport, view=_view(), tools=TOOLS, limits=_limits(tmp))
            kinds = [event.type for event in events]
            self.assertIn("plan.created", kinds)
            self.assertIn("model.usage", kinds)
            self.assertEqual(events[0].orchestration, "plan_execute")
            self.assertNotIn("tools", transport.payloads[0])
            reminder = transport.payloads[1]["messages"][0]["content"]
            self.assertIn("【计划】", reminder)
            self.assertIn("读取 README", reminder)
            store = OrchestrationStore(tmp)
            loaded = store.latest("c1")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.to_dict()["schemaVersion"], 1)
            self.assertEqual(loaded.status, "done")
            self.assertEqual(loaded.strategy, "plan_execute")
            self.assertEqual(loaded.plan.status, "done")
            self.assertEqual([s.status for s in loaded.plan.steps], ["done", "skipped"])
            self.assertTrue(loaded.plan.steps[0].evidence)
            self.assertEqual(loaded.fallback_reason, "")

    def test_plan_parse_failure_degrades_once_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            transport = FakeTransport([
                _end(text="这不是 JSON"),
                _end(text="线性回答"),
            ])
            events, _executor, _session = run(
                transport, view=_view(), tools=TOOLS, limits=_limits(tmp))
            self.assertNotIn("plan.created", [event.type for event in events])
            self.assertEqual(len(transport.payloads), 2)
            self.assertEqual(events[-1].finish_reason, "stop")
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertIsNotNone(loaded)
            self.assertIn("计划解析失败", loaded.fallback_reason)
            self.assertIsNone(loaded.plan)
            self.assertEqual(loaded.status, "done")
            self.assertEqual(events[-1].message["content"], "线性回答")

    def test_step_events_evidence_and_replan_budget_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            update = tool_mod.internal_tool_schema("update_plan")
            scripts = [
                _end(text=json.dumps(PLAN, ensure_ascii=False)),
                _end(calls=[call("c1", "update_plan", json.dumps(
                    {"action": "complete", "step_id": "s1",
                     "evidence": "已读取 README 并核对"}, ensure_ascii=False))]),
                _end(calls=[call("c2", "update_plan", json.dumps(
                    {"action": "replan", "goal": "改为单步",
                     "steps": [{"title": "新步骤", "acceptance": "新验收",
                                "tools": ["read_file"]}]}, ensure_ascii=False))]),
                _end(calls=[call("c3", "update_plan", json.dumps(
                    {"action": "replan", "steps": [{"title": "再次改计划"}]},
                    ensure_ascii=False))]),
                _end(text="最终结论"),
            ]
            transport = FakeTransport(scripts)
            events, executor, _session = run(
                transport, view=_view(), tools=[*TOOLS, update],
                limits=_limits(tmp, max_replans=1))
            self.assertEqual(executor.calls, [])
            plan_events = [e for e in events if e.type.startswith("plan.")]
            self.assertEqual(plan_events[0].type, "plan.created")
            updated = [e for e in plan_events if e.type == "plan.updated"]
            self.assertEqual([e.revision for e in updated], [2])
            step_events = [e for e in plan_events if e.type == "plan.step_updated"]
            self.assertTrue(any(e.status == "done" and "已读取 README" in e.note
                                for e in step_events))
            results = {e.call_id: e for e in events if e.type == "tool.result"}
            self.assertTrue(results["c1"].ok)
            self.assertTrue(results["c2"].ok)
            self.assertFalse(results["c3"].ok)
            self.assertIn("上限", results["c3"].output)
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.plan.revision, 2)
            self.assertEqual(loaded.plan.replans, 1)
            self.assertEqual(loaded.plan.max_replans, 1)
            self.assertGreaterEqual(loaded.budget["used"]["rounds"], 6)
            self.assertEqual(len([e for e in events if e.type == "plan.updated"]), 1)


class WorkerCase(unittest.TestCase):
    def test_worker_tool_subset_events_and_shared_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search", "write_file"),
                all_tools=("read_file", "web_search", "write_file"),
            )
            tools = [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "读取 README 并摘要", "tools": ["read_file"]}))]),
                _end(calls=[call("w1", "read_file", '{"path":"README.md"}')]),
                _end(text="worker 结果：README 已核对"),
                _end(text="主代理最终结果"),
            ]
            transport = FakeTransport(scripts)
            executor = FakeExecutor([ToolOutcome(True, "# README")])
            session = FakeSession()
            events, _executor, _session = run(
                transport, executor=executor, session=session, view=view,
                tools=tools, limits=_limits(tmp))
            kinds = [event.type for event in events]
            for kind in ("agent.spawned", "agent.state", "agent.finished",
                         "model.usage", "tool.call", "tool.result"):
                self.assertIn(kind, kinds)
            spawned = next(e for e in events if e.type == "agent.spawned")
            self.assertEqual(spawned.agent_id, "root")
            self.assertEqual(spawned.parent, "root")
            child_id = spawned.agent
            child_usage = [e for e in events if e.type == "model.usage"
                           and e.agent_id == child_id]
            self.assertEqual(len(child_usage), 2)
            finished = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(finished.agent_id, child_id)
            self.assertEqual(finished.state, "done")
            self.assertIn("README 已核对", finished.summary)
            self.assertEqual(executor.calls, [("read_file", {"path": "README.md"})])
            tool_result = next(e for e in events
                               if e.type == "tool.result" and e.call_id == "c1")
            self.assertTrue(tool_result.ok)
            self.assertIn("worker 结果", tool_result.output)
            loaded = OrchestrationStore(tmp).latest("c1")
            node = next(iter(loaded.workers.values()))
            self.assertEqual(node.depth, 1)
            self.assertEqual(node.tools, ["read_file"])
            self.assertEqual(node.status, "done")
            self.assertIn("README 已核对", node.summary)
            self.assertEqual(loaded.budget["used"]["rounds"], 4)
            self.assertEqual(loaded.usage["rounds"], 4)
            self.assertEqual(loaded.usage["total_tokens"], 56)
            self.assertEqual(events[-1].message["content"], "主代理最终结果")
            ledger = events[-1].message.get("meta", {}).get("context", {})
            self.assertGreaterEqual(int(ledger.get("rounds", 0)), 4)

    def test_worker_rejects_write_tool_and_requires_strict_subset(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search", "write_file"),
                all_tools=("read_file", "web_search", "write_file"),
            )
            tools = [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "写文件", "tools": ["write_file"]}))]),
                _end(text="无法派发，直接回答"),
            ]
            transport = FakeTransport(scripts)
            session = FakeSession()
            events, executor, _session = run(
                transport, executor=FakeExecutor([]), session=session,
                view=view, tools=tools, limits=_limits(tmp))
            self.assertEqual(executor.calls, [])
            results = {e.call_id: e for e in events if e.type == "tool.result"}
            self.assertFalse(results["c1"].ok)
            self.assertIn("只读", results["c1"].output)
            self.assertNotIn("agent.spawned", [e.type for e in events])
            loaded = OrchestrationStore(tmp).latest("c1")
            self.assertEqual(loaded.workers, {})
        with tempfile.TemporaryDirectory() as tmp:
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search"),
                all_tools=("read_file", "web_search"),
            )
            tools = [*TOOLS, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "使用全部工具",
                     "tools": ["read_file", "web_search"]}))]),
                _end(text="无法派发，直接回答"),
            ]
            events, executor, _session = run(
                transport=FakeTransport(scripts), executor=FakeExecutor([]),
                view=view, tools=tools, limits=_limits(tmp))
            self.assertEqual(executor.calls, [])
            result = next(e for e in events if e.type == "tool.result")
            self.assertFalse(result.ok)
            self.assertIn("严格子集", result.output)

    def test_worker_cannot_dispatch_recursively(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search", "write_file"),
                all_tools=("read_file", "web_search", "write_file"),
            )
            tools = [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "调研", "tools": ["read_file"]}))]),
                _end(calls=[call("w1", "spawn_agent", json.dumps(
                    {"task": "递归", "tools": ["read_file"]}))]),
                _end(text="worker 无法递归，返回摘要"),
                _end(text="主代理收到摘要"),
            ]
            transport = FakeTransport(scripts)
            events, executor, _session = run(
                transport, executor=FakeExecutor([]), view=view, tools=tools,
                limits=_limits(tmp))
            self.assertEqual(executor.calls, [])
            spawned = [e for e in events if e.type == "agent.spawned"]
            self.assertEqual(len(spawned), 1)
            child_id = spawned[0].agent
            child_result = next(e for e in events if e.type == "tool.result"
                                and e.agent_id == child_id)
            self.assertFalse(child_result.ok)
            self.assertIn("只读允许范围", child_result.output)

    def test_worker_cancel_is_cascaded_to_parent_abort(self):
        from agent.cancel import CancelSignal

        class CancelAfterWorkerModel:
            def __init__(self, signal):
                self.signal = signal
                self.calls = []

            def run(self, name, args, *, signal=None, force_confirm=""):
                self.calls.append((name, dict(args)))
                self.signal.abort("test cancel")
                return ToolOutcome(True, "ok")

        with tempfile.TemporaryDirectory() as tmp:
            signal = CancelSignal()
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search", "write_file"),
                all_tools=("read_file", "web_search", "write_file"),
            )
            tools = [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "取消测试", "tools": ["read_file"]}))]),
                _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
            ]
            transport = FakeTransport(scripts)
            events, _executor, _session = run(
                transport, executor=CancelAfterWorkerModel(signal), view=view, tools=tools,
                limits=_limits(tmp), signal=signal)
            self.assertTrue(signal.aborted)
            finished = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(finished.state, "cancelled")
            self.assertIn("abort", [e.finish_reason for e in events
                                    if e.type == "turn.finished"])

    def test_worker_failure_is_returned_and_parent_can_continue(self):
        from agent.transport import TransportError

        with tempfile.TemporaryDirectory() as tmp:
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search", "write_file"),
                all_tools=("read_file", "web_search", "write_file"),
            )
            tools = [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "会失败的任务", "tools": ["read_file"]}))]),
                [TransportError("worker upstream down")],
                _end(text="主代理继续回答"),
            ]
            transport = FakeTransport(scripts)
            events, _executor, _session = run(
                transport, executor=FakeExecutor([]), view=view, tools=tools,
                limits=_limits(tmp))
            failed = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(failed.state, "failed")
            result = next(e for e in events if e.type == "tool.result"
                          and e.call_id == "c1")
            self.assertFalse(result.ok)
            self.assertIn("worker 失败", result.output)
            self.assertEqual(events[-1].message["content"], "主代理继续回答")

    def test_worker_timeout_is_returned_without_hanging_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search", "write_file"),
                all_tools=("read_file", "web_search", "write_file"),
            )
            tools = [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "超时任务", "tools": ["read_file"]}))]),
                _end(text="主代理收到超时后继续"),
            ]
            transport = FakeTransport(scripts)
            events, _executor, _session = run(
                transport, executor=FakeExecutor([]), view=view, tools=tools,
                limits=_limits(tmp, worker_timeout_s=0.0))
            finished = next(e for e in events if e.type == "agent.finished")
            self.assertEqual(finished.state, "failed")
            self.assertIn("超时", finished.error)
            self.assertEqual(events[-1].finish_reason, "stop")
            self.assertEqual(events[-1].message["content"], "主代理收到超时后继续")

    def test_optional_resource_governor_releases_parent_slot_for_worker(self):
        from core.resource_governor import ResourceGovernor

        gb = 1024 ** 3
        governor = ResourceGovernor(
            capacities={"model": 1},
            probe=lambda: {"ram_total": 16 * gb, "ram_available": 8 * gb,
                           "disk_total": 64 * gb, "disk_available": 32 * gb})
        with tempfile.TemporaryDirectory() as tmp:
            view = _view(
                orchestration="manager_worker",
                tool_names=("read_file", "web_search", "write_file"),
                all_tools=("read_file", "web_search", "write_file"),
            )
            tools = [*TOOLS, WRITE_TOOL, tool_mod.internal_tool_schema("spawn_agent")]
            scripts = [
                _end(calls=[call("c1", "spawn_agent", json.dumps(
                    {"task": "资源槽位测试", "tools": ["read_file"]}))]),
                _end(calls=[call("w1", "read_file", '{"path":"a.md"}')]),
                _end(text="worker 在租约内完成"),
                _end(text="主代理在租约内完成"),
            ]
            events, _executor, _session = run(
                transport=FakeTransport(scripts),
                executor=FakeExecutor([ToolOutcome(True, "ok")]), view=view,
                tools=tools, limits=_limits(
                    tmp, resource_governor=governor, resource_timeout_ms=50))
            granted = [e for e in events if e.type == "resource.granted"]
            self.assertGreaterEqual(len(granted), 3)
            self.assertEqual(governor.snapshot()["summary"]["leases"], 0)
            self.assertEqual(events[-1].finish_reason, "stop")


class RecoveryCase(unittest.TestCase):
    def test_persisted_plan_worker_and_unclosed_calls_mark_interrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            run_state = ConversationRun.new("t_live", "c_live", strategy="manager_worker")
            worker = run_state.spawn_worker(
                "root", task="调研", tools=["read_file"],
                budget={"max_rounds": 2})
            worker.start()
            run_state.unclosed_calls = ["call_1"]
            run_state.save(store.path_for("c_live", "t_live"))
            recovered = store.recover_pending()
            self.assertEqual(len(recovered), 1)
            loaded = store.load("c_live", "t_live")
            self.assertEqual(loaded.status, "interrupted")
            self.assertEqual(loaded.workers[worker.id].status, "interrupted")
            self.assertEqual(loaded.unclosed_calls, ["call_1"])
            self.assertEqual(loaded.interrupted_calls, ["call_1"])
            self.assertEqual(loaded.termination, "interrupted")
            self.assertEqual(loaded.workers[worker.id].tools, ["read_file"])
            self.assertEqual(worker.tools, ["read_file"])

    def test_recovery_plan_step_and_state_summary_expose_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            run_state = ConversationRun.new("t_plan", "c_plan", strategy="plan_execute")
            plan = Plan.new("目标", [{"title": "步骤一"}, {"title": "步骤二"}])
            plan.set_ready()
            run_state.attach_plan(plan)
            plan.start()
            plan.steps[0].start()
            run_state.status = "executing"
            store.save(run_state)
            data = store.state_summary()
            item = data["runs"][0]
            self.assertEqual(item["schemaVersion"], 1)
            self.assertEqual(item["status"], "interrupted")
            self.assertEqual(item["plan"]["status"], "interrupted")
            self.assertEqual(item["plan"]["steps"][0]["status"], "interrupted")
            self.assertEqual(data["schemaVersion"], 1)
            self.assertIn("root", data)

    def test_active_turn_is_not_marked_interrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = OrchestrationStore(tmp)
            run_state = ConversationRun.new("t_active", "c_active",
                                            strategy="plan_execute")
            plan = Plan.new("目标", [{"title": "步骤"}])
            plan.set_ready()
            run_state.attach_plan(plan)
            store.save(run_state)
            store.recover_pending(active_turn_ids={"t_active"})
            loaded = store.load("c_active", "t_active")
            self.assertEqual(loaded.status, "plan_ready")

    def test_api_state_exposes_recovered_orchestration_runs(self):
        import os
        from unittest import mock

        from api import get_routes

        with tempfile.TemporaryDirectory() as tmp:
            run_state = ConversationRun.new("t_api", "c_api", strategy="plan_execute")
            plan = Plan.new("目标", [{"title": "步骤"}])
            plan.set_ready()
            run_state.attach_plan(plan)
            OrchestrationStore(tmp).save(run_state)

            class _Handler:
                payload = None

                def _json(self, data):
                    self.payload = data
                    return data

            class _App:
                @staticmethod
                def build_state():
                    return {"warning": "test"}

            handler = _Handler()
            with mock.patch.dict(os.environ, {"LLAMA_ORCHESTRATION_DIR": tmp}):
                get_routes.get_0_state(handler, "/api/state", {}, _App)
            block = handler.payload["orchestration"]
            self.assertEqual(block["schemaVersion"], 1)
            self.assertEqual(block["runs"][0]["turn_id"], "t_api")
            self.assertEqual(block["runs"][0]["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
