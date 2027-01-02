# -*- coding: utf-8 -*-
"""资源治理器运行接线：工具/模型租约、排队事件、取消与状态快照。"""
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import events as E  # noqa: E402
from agent import resource_wire  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.executor import ExecutionCancelled, Executor  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from api import get_routes  # noqa: E402
from core import resource_runtime as rr  # noqa: E402
from core.mcp_runtime import ResourceGovernorGate  # noqa: E402
from core.resource_governor import PRIORITY_NEW_TURN, ResourceGovernor  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeSession, FakeTransport, call, make_view, run,
)

GB = 1024 ** 3


def _probe():
    return {"ram_total": 16 * GB, "ram_available": 8 * GB,
            "disk_total": 64 * GB, "disk_available": 32 * GB}


def _governor(**capacities):
    base = {"read": 4, "network": 4, "exec": 2, "heavy": 1}
    base.update(capacities)
    return ResourceGovernor(capacities=base, model_capacity=1, probe=_probe)


def _view(**overrides):
    base = {"tool_limits": {"read_file": 10, "web_search": 10}}
    base.update(overrides)
    return make_view(**base)


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def _model_leases(gov):
    return [lease for lease in gov.snapshot()["leases"] if lease["pool"] == "model"]


class _ProbeTransport:
    """在每次生成开始时记录全局租约状态。"""

    def __init__(self, scripts, gov):
        self.scripts = list(scripts)
        self.gov = gov
        self.seen = []

    def stream(self, payload, signal=None):
        leases = self.gov.snapshot()["leases"]
        self.seen.append([dict(item) for item in leases if item["pool"] == "model"])
        for item in self.scripts.pop(0):
            yield item


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.payload = None

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status


class ResourceIntegrationCase(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)

    # ------------------------------------------------------------ 工具租约

    def test_tool_lease_queue_capacity_one_and_release_wakes(self):
        gov = _governor(read=1)
        view = _view()
        ran = []
        executor = Executor(view, resource_governor=gov, resource_timeout_ms=3000,
                            context_archive_enabled=False,
                            runner=lambda payload: (ran.append(payload["name"]) or
                                                    {"ok": True, "output": "ok"}))
        held = gov.acquire("read", priority=PRIORITY_NEW_TURN, request_id="hold")
        result = {}

        def work():
            result["outcome"] = executor.run("read_file", {"path": "a.md"})

        thread = threading.Thread(target=work)
        thread.start()
        try:
            queued = _wait_until(lambda: any(
                item["pool"] == "read" for item in gov.snapshot()["waiting"]))
            self.assertTrue(queued, "工具应进入全局 read 池排队")
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 1)
            self.assertEqual(ran, [], "未授予租约前不得执行 runner")
            gov.release(held)
            thread.join(3)
        finally:
            gov.release(held)
            if thread.is_alive():
                gov.release(held)
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(result["outcome"].ok)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)

    def test_normal_exception_and_cancel_paths_do_not_leak(self):
        gov = _governor(read=1)
        view = _view()
        ok_executor = Executor(view, resource_governor=gov,
                               context_archive_enabled=False,
                               runner=lambda payload: {"ok": True, "output": "ok"})
        self.assertTrue(ok_executor.run("read_file", {"path": "a"}).ok)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

        bad_executor = Executor(view, resource_governor=gov,
                                context_archive_enabled=False,
                                runner=lambda payload: (_ for _ in ()).throw(
                                    RuntimeError("boom")))
        outcome = bad_executor.run("read_file", {"path": "a"})
        self.assertFalse(outcome.ok)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

        signal = CancelSignal()

        def runner(payload):
            signal.abort("测试取消")
            return {"ok": True, "output": "late"}

        cancelled_executor = Executor(view, resource_governor=gov,
                                      context_archive_enabled=False, runner=runner)
        with self.assertRaises(ExecutionCancelled):
            cancelled_executor.run("read_file", {"path": "a"}, signal=signal)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_cancel_while_queued_removes_waiter_and_releases(self):
        gov = _governor(read=1)
        view = _view()
        executor = Executor(view, resource_governor=gov, resource_timeout_ms=5000,
                            context_archive_enabled=False,
                            runner=lambda payload: {"ok": True, "output": "ok"})
        held = gov.acquire("read", request_id="hold")
        signal = CancelSignal()
        result = {}

        def work():
            try:
                executor.run("read_file", {"path": "a"}, signal=signal)
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc

        thread = threading.Thread(target=work)
        thread.start()
        try:
            queued = _wait_until(lambda: any(
                item["pool"] == "read" for item in gov.snapshot()["waiting"]))
            self.assertTrue(queued)
            signal.abort("排队取消")
            thread.join(3)
        finally:
            gov.release(held)
            if thread.is_alive():
                gov.release(held)
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(result.get("error"), ExecutionCancelled)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_acquire_timeout_and_closed_become_tool_failure(self):
        gov = _governor(read=1)
        view = _view()
        calls = []
        executor = Executor(view, resource_governor=gov, resource_timeout_ms=30,
                            context_archive_enabled=False,
                            runner=lambda payload: (calls.append(payload["name"]) or
                                                    {"ok": True, "output": "ok"}))
        held = gov.acquire("read", request_id="hold")
        try:
            outcome = executor.run("read_file", {"path": "a"})
        finally:
            gov.release(held)
        self.assertFalse(outcome.ok)
        self.assertEqual(calls, [], "等待资源超时不得执行工具")
        self.assertIn("工具未执行", outcome.output)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

        closed = _governor(read=1)
        closed.close()
        closed_executor = Executor(view, resource_governor=closed,
                                   context_archive_enabled=False,
                                   runner=lambda payload: (calls.append(payload["name"]) or
                                                           {"ok": True, "output": "ok"}))
        failure = closed_executor.run("read_file", {"path": "a"})
        self.assertFalse(failure.ok)
        self.assertEqual(calls, [])
        self.assertIn("工具未执行", failure.output)
        self.assertEqual(closed.snapshot()["summary"]["leases"], 0)

    def test_acquire_failure_inside_loop_still_emits_tool_result(self):
        model_gov = _governor(read=1)
        rr.set_governor(model_gov)
        closed = _governor(read=1)
        closed.close()
        view = _view()
        calls = []
        executor = Executor(view, resource_governor=closed,
                            context_archive_enabled=False,
                            runner=lambda payload: (calls.append(payload["name"]) or
                                                    {"ok": True, "output": "ok"}))
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1", "read_file")])],
            [StreamEnd(finish_reason="stop")],
        ])
        events, _, _ = run(transport, executor=executor, session=FakeSession(),
                           view=view, tools=TOOLS)
        results = [event for event in events if event.type == "tool.result"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ok)
        self.assertIn("工具未执行", results[0].output)
        self.assertEqual(calls, [])
        self.assertEqual(events[-1].finish_reason, "stop")

    def test_mcp_and_custom_tools_use_expected_pools(self):
        gov = _governor(read=1, heavy=1)
        view = _view(
            tool_limits={"mcp__fs__read": 10, "custom_echo": 10},
            tool_names=("mcp__fs__read", "custom_echo"),
            all_tools=("mcp__fs__read", "custom_echo"),
        )
        seen = {}

        def runner(payload):
            snap = gov.snapshot()
            seen[payload["name"]] = {name: pool["used"]
                                     for name, pool in snap["pools"].items() if pool["used"]}
            return {"ok": True, "output": "ok"}

        executor = Executor(view, resource_governor=gov,
                            context_archive_enabled=False, runner=runner)
        with mock.patch("core.source_runtime.find_mcp_tool", return_value=None):
            self.assertEqual(resource_wire.tool_source("mcp__fs__read"), ("mcp", "fs"))
            self.assertEqual(resource_wire.tool_source("custom_echo"), ("custom", ""))
            self.assertTrue(executor.run("mcp__fs__read", {}).ok)
            self.assertTrue(executor.run("custom_echo", {}).ok)
        self.assertEqual(seen["mcp__fs__read"], {"mcp:fs": 1})
        self.assertEqual(seen["custom_echo"], {"heavy": 1})
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        rr.hold_bucket("mcp:fs")
        try:
            gate = ResourceGovernorGate(gov)
            lease = gate.acquire("fs", timeout=0.05)
            self.assertEqual(gov.snapshot()["pools"]["mcp:fs"]["used"], 0)
            lease.release()
        finally:
            rr.release_bucket("mcp:fs")

    # ------------------------------------------------------------ 模型槽位/审批

    def test_model_slot_held_only_during_generation(self):
        gov = _governor(read=1)
        rr.set_governor(gov)
        view = _view(alias="slot-a", role="base")
        observations = {}

        def runner(payload):
            snap = gov.snapshot()
            observations["runner_models"] = [item for item in snap["leases"]
                                             if item["pool"] == "model"]
            observations["runner_read"] = snap["pools"]["read"]["used"]
            return {"ok": True, "output": "data"}

        executor = Executor(view, context_archive_enabled=False, runner=runner)
        transport = _ProbeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1", "read_file")])],
            [StreamEnd(finish_reason="stop")],
        ], gov)
        events, _, _ = run(transport, executor=executor, session=FakeSession(),
                           view=view, tools=TOOLS)
        self.assertEqual(len(transport.seen), 2)
        for leases in transport.seen:
            self.assertEqual(len(leases), 1, "生成期间必须持有本实例模型槽位")
            self.assertEqual(leases[0]["key"], "slot-a")
        self.assertEqual(observations["runner_models"], [], "工具执行期间不得占用模型槽位")
        self.assertEqual(observations["runner_read"], 1, "runner 真正执行时应持有工具租约")
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(events[-1].finish_reason, "stop")

    def test_pending_approval_holds_no_tool_or_model_lease(self):
        gov = _governor(read=1)
        rr.set_governor(gov)
        view = _view()
        observations = {}

        def waiter(ticket, should_stop=None):
            snap = gov.snapshot()
            observations["leases"] = list(snap["leases"])
            observations["used"] = {name: pool["used"] for name, pool in snap["pools"].items()
                                    if pool["used"]}
            return "deny"

        executor = Executor(
            view, context_archive_enabled=False, interactive=True,
            precheck=lambda *args: {"needs_confirm": True, "reason": "集成测试审批"},
            requester=lambda *args, **kwargs: {"ticket": "t-approval",
                                               "expires_at": time.time() + 60},
            waiter=waiter,
            runner=lambda payload: {"ok": True, "output": "should-not-run"},
        )
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1", "read_file")])],
            [StreamEnd(finish_reason="stop")],
        ])
        events, _, _ = run(transport, executor=executor, session=FakeSession(),
                           view=view, tools=TOOLS)
        self.assertEqual(observations["leases"], [])
        self.assertEqual(observations["used"], {})
        self.assertEqual(events[-1].finish_reason, "stop")
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_model_wait_emits_events_and_excludes_active_ms(self):
        gov = _governor(read=1)
        rr.set_governor(gov)
        view = _view(alias="slot-b", role="base")
        held = rr.acquire_model("slot-b", turn_id="hold", request_id="hold-model")
        transport = FakeTransport([[StreamEnd(finish_reason="stop")]])
        result = {}
        started = time.monotonic()

        def work():
            try:
                result["events"], _, _ = run(transport, session=FakeSession(), view=view)
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc

        thread = threading.Thread(target=work)
        thread.start()
        try:
            waiting = _wait_until(lambda: any(
                item["pool"] == "model" and item["key"] == "slot-b"
                for item in gov.snapshot()["waiting"]))
            self.assertTrue(waiting, "模型槽位应被占用并进入等待")
            self.assertEqual(_model_leases(gov)[0]["key"], "slot-b")
            time.sleep(0.35)
            rr.release(held)
            thread.join(3)
        finally:
            rr.release(held)
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("error", result)
        events = result["events"]
        self.assertEqual(events[-1].finish_reason, "stop")
        queued = [event for event in events if event.type == "resource.queued"]
        granted = [event for event in events if event.type == "resource.granted"]
        self.assertEqual(len(queued), 1)
        self.assertEqual(len(granted), 1)
        self.assertEqual(queued[0].request_id, granted[0].request_id)
        self.assertEqual(queued[0].resource, "model")
        self.assertEqual(queued[0].key, "slot-b")
        self.assertEqual(queued[0].priority, PRIORITY_NEW_TURN)
        self.assertEqual(queued[0].tool_call_id, "")
        self.assertEqual(granted[0].resource, "model")
        self.assertEqual(granted[0].key, "slot-b")
        self.assertTrue(granted[0].lease)
        self.assertGreater(granted[0].wait_ms, 0)
        self.assertLess(events.index(queued[0]), events.index(granted[0]))
        elapsed_ms = int((time.monotonic() - started) * 1000)
        budget = events[-1].budget
        active_ms = int(budget["used"]["active_ms"])
        self.assertGreaterEqual(elapsed_ms, 300)
        self.assertLess(active_ms, 200, "资源等待时间不应计入活跃预算")
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_tool_wait_events_fields_and_order_validate_stream(self):
        gov = _governor(read=1)
        rr.set_governor(gov)
        view = _view()
        executor = Executor(view, context_archive_enabled=False,
                            runner=lambda payload: {"ok": True, "output": "data"})
        held = gov.acquire("read", priority=PRIORITY_NEW_TURN, request_id="hold")

        def releaser():
            try:
                found = _wait_until(lambda: any(
                    item["pool"] == "read" for item in gov.snapshot()["waiting"]))
                if found:
                    time.sleep(0.02)
            finally:
                gov.release(held)

        thread = threading.Thread(target=releaser)
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1", "read_file")])],
            [StreamEnd(finish_reason="stop")],
        ])
        thread.start()
        try:
            events, _, _ = run(transport, executor=executor, session=FakeSession(),
                               view=view, tools=TOOLS)
            thread.join(3)
        finally:
            gov.release(held)
            thread.join(1)
        E.validate_stream(events)
        queued = [event for event in events
                  if event.type == "resource.queued" and event.tool_call_id == "c1"]
        granted = [event for event in events
                   if event.type == "resource.granted" and event.tool_call_id == "c1"]
        states = [event for event in events
                  if event.type == "tool.state" and event.call_id == "c1"]
        self.assertEqual(len(queued), 1)
        self.assertEqual(len(granted), 1)
        self.assertTrue(states)
        self.assertEqual(states[0].state, "waiting_resource")
        self.assertEqual(states[0].resource, "read")
        self.assertEqual(queued[0].resource, "read")
        self.assertEqual(queued[0].key, "")
        self.assertEqual(queued[0].tool_call_id, "c1")
        self.assertEqual(queued[0].priority, PRIORITY_NEW_TURN)
        self.assertEqual(queued[0].request_id, granted[0].request_id)
        self.assertEqual(granted[0].resource, "read")
        self.assertEqual(granted[0].tool_call_id, "c1")
        self.assertGreater(granted[0].wait_ms, 0)
        self.assertTrue(granted[0].lease)
        call_index = next(index for index, event in enumerate(events)
                          if event.type == "tool.call" and event.call_id == "c1")
        result_index = next(index for index, event in enumerate(events)
                            if event.type == "tool.result" and event.call_id == "c1")
        ordered = [events.index(states[0]), events.index(queued[0]), events.index(granted[0])]
        self.assertTrue(all(call_index < index < result_index for index in ordered))
        self.assertEqual(ordered, sorted(ordered))
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_cancel_while_tool_queued_emits_cancel_result(self):
        gov = _governor(read=1)
        rr.set_governor(gov)
        view = _view()
        executor = Executor(view, context_archive_enabled=False,
                            runner=lambda payload: {"ok": True, "output": "late"})
        held = gov.acquire("read", request_id="hold")
        signal = CancelSignal()
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[call("c1", "read_file")])],
            [StreamEnd(finish_reason="stop")],
        ])
        result = {}

        def work():
            try:
                result["events"], _, _ = run(transport, executor=executor,
                                             session=FakeSession(), view=view,
                                             tools=TOOLS, signal=signal)
            except BaseException as exc:  # noqa: BLE001
                result["error"] = exc

        thread = threading.Thread(target=work)
        thread.start()
        try:
            queued = _wait_until(lambda: any(
                item["pool"] == "read" for item in gov.snapshot()["waiting"]))
            self.assertTrue(queued)
            signal.abort("排队取消")
            thread.join(3)
        finally:
            gov.release(held)
            if thread.is_alive():
                gov.release(held)
            thread.join(1)
        if result.get("error") is not None:
            self.fail(str(result["error"]))
        self.assertFalse(thread.is_alive())
        events = result["events"]
        results = [event for event in events if event.type == "tool.result"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0].ok)
        self.assertIn("取消", results[0].output)
        self.assertEqual(events[-1].finish_reason, "abort")
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_parallel_read_batch_obeys_pool_and_keeps_result_order(self):
        gov = _governor(read=1)
        rr.set_governor(gov)
        view = _view(
            tool_limits={"read_file": 10, "web_search": 10},
            tool_names=("read_file", "web_search"),
            all_tools=("read_file", "web_search"),
            tool_parallel={"read_file": "parallel-read", "web_search": "parallel-read"},
        )
        lock = threading.Lock()
        concurrency = {"active": 0, "peak": 0}
        outputs = []

        def runner(payload):
            with lock:
                concurrency["active"] += 1
                concurrency["peak"] = max(concurrency["peak"], concurrency["active"])
                outputs.append(payload["args"].get("path"))
            try:
                time.sleep(0.05)
                return {"ok": True, "output": "read_file:" + str(payload["args"].get("path"))}
            finally:
                with lock:
                    concurrency["active"] -= 1

        executor = Executor(view, context_archive_enabled=False, runner=runner)
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=[
                call("c1", "read_file", '{"path":"a"}'),
                call("c2", "read_file", '{"path":"b"}')])],
            [StreamEnd(finish_reason="stop")],
        ])
        events, _, _ = run(transport, executor=executor, session=FakeSession(),
                           view=view, tools=TOOLS)
        self.assertEqual(concurrency["peak"], 1, "全局 read 池容量 1 时并发批次必须被限流")
        tool_results = [event for event in events if event.type == "tool.result"]
        self.assertEqual([event.call_id for event in tool_results], ["c1", "c2"])
        self.assertEqual([event.output for event in tool_results],
                         ["read_file:a", "read_file:b"])
        self.assertEqual(sorted(outputs), ["a", "b"])
        resource_events = [event for event in events
                           if event.type in ("resource.queued", "resource.granted")]
        self.assertTrue(resource_events)
        E.validate_stream(events)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)


class StateSnapshotCase(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)

    def test_state_route_contains_resources(self):
        gov = _governor(read=1)
        rr.set_governor(gov)
        handler = _FakeHandler()
        app_like = SimpleNamespace(build_state=lambda: {"models": {}})
        with mock.patch("agent.runs.list_active", return_value=[]), \
                mock.patch("agent.orchestration_store.state_summary",
                           return_value={"schemaVersion": 1, "runs": []}):
            get_routes.get_0_state(handler, "/api/state", {}, app_like)
        self.assertEqual(handler.status, 200)
        self.assertIn("resources", handler.payload)
        self.assertEqual(handler.payload["resources"]["pools"]["read"]["capacity"], 1)
        self.assertEqual(handler.payload["resources"]["summary"]["leases"], 0)

    def test_state_route_survives_snapshot_failure(self):
        handler = _FakeHandler()
        app_like = SimpleNamespace(build_state=lambda: {"models": {}})
        with mock.patch("agent.runs.list_active", return_value=[]), \
                mock.patch("agent.orchestration_store.state_summary",
                           return_value={"schemaVersion": 1, "runs": []}), \
                mock.patch("core.resource_runtime.snapshot",
                           side_effect=RuntimeError("governor down")):
            get_routes.get_0_state(handler, "/api/state", {}, app_like)
        self.assertEqual(handler.status, 200)
        self.assertEqual(handler.payload["resources"]["waiting"], [])
        self.assertEqual(handler.payload["resources"]["summary"]["leases"], 0)


class BudgetWaitCase(unittest.TestCase):
    def test_resource_wait_is_excluded_from_active_ms(self):
        from agent.loop_finalize import _Timing
        from agent.loop_guard_wire import budget_finish_round
        from core.loop_guard import TurnBudget

        budget = TurnBudget(max_rounds=99, max_active_ms=0, max_total_tokens=0)
        turn = SimpleNamespace(timing=_Timing(), budget=budget, usage={},
                               _human_wait_ms=0, _resource_wait_ms=300)
        turn.timing.t0 = 100.0
        with mock.patch("agent.loop_guard_wire.time.monotonic", return_value=100.5):
            budget_finish_round(turn)
        self.assertEqual(budget.active_ms, 200)
        self.assertEqual(turn._resource_wait_ms, 0)


if __name__ == "__main__":
    unittest.main()
