# -*- coding: utf-8 -*-
"""信任档位并发、每工具/来源限流、混合审批与取消顺序的定向测试。"""
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import events as E  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from agent.executor import ExecutionCancelled, Executor, ToolOutcome  # noqa: E402
from agent.loop_parallel import CANCEL_NOTE  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent import view as view_mod  # noqa: E402
from core import resource_runtime as rr  # noqa: E402
from core import tool_parallel as tp  # noqa: E402
from core.mcp_errors import McpConcurrencyError  # noqa: E402
from core.mcp_runtime import ResourceGovernorGate  # noqa: E402
from core.resource_governor import ResourceGovernor  # noqa: E402
from _agent_loop_helpers import (  # noqa: E402
    TOOLS, FakeExecutor, FakeSession, FakeTransport, call, make_view, run,
)

GB = 1024 ** 3
READ_NAMES = ("read_file", "glob", "list_dir", "search_text")


def _probe():
    return {"ram_total": 16 * GB, "ram_available": 8 * GB,
            "disk_total": 64 * GB, "disk_available": 32 * GB}


def _governor(**capacities):
    base = {"read": 4, "network": 4, "exec": 2, "heavy": 1}
    base.update(capacities)
    return ResourceGovernor(capacities=base, model_capacity=1, probe=_probe)


class TrustPolicyCase(unittest.TestCase):
    attrs = {"read_file": "parallel-read", "glob": "parallel-safe",
             "write_file": "serial", "list_dir": "parallel-read",
             "search_text": "parallel-read"}

    def test_caps_are_explicit_and_conservative(self):
        self.assertEqual(tp.TRUST_PARALLEL_CAPS,
                         {"t1": 0, "t2": 0, "t3": 2, "t4": 4})
        self.assertEqual(tp.TOOL_CONCURRENCY_CAPS["read"], 2)
        self.assertEqual(tp.TOOL_CONCURRENCY_CAPS["write"], 1)
        self.assertEqual(tp.TOOL_CONCURRENCY_CAPS["heavy"], 1)

    def test_tiers_gate_workers(self):
        self.assertEqual(tp.plan_parallel(["read_file", "glob"], self.attrs,
                                          trust_level="t1").reason, "trust:t1")
        self.assertFalse(tp.plan_parallel(["read_file", "glob"], self.attrs,
                                          trust_level="t2").use_parallel)
        p3 = tp.plan_parallel(["read_file", "glob", "list_dir", "search_text"],
                              self.attrs, trust_level="t3")
        self.assertTrue(p3.use_parallel)
        self.assertEqual(p3.workers, 2)
        p4 = tp.plan_parallel(["read_file", "glob", "list_dir", "search_text"],
                              self.attrs, trust_level="t4")
        self.assertTrue(p4.use_parallel)
        self.assertEqual(p4.workers, 4)
        self.assertEqual(tp.plan_parallel(["read_file", "glob"], self.attrs, trust_level="t4",
                                          max_workers=2).workers, 2)

    def test_custom_follows_base_and_missing_base_closes(self):
        self.assertEqual(tp.plan_parallel(["read_file", "glob"], self.attrs, trust_level="custom",
                                          trust_base="t3").workers, 2)
        self.assertEqual(tp.plan_parallel(["read_file", "glob", "list_dir", "search_text"],
                                          self.attrs,
                                          trust_level="custom", trust_base="t4").workers, 4)
        self.assertFalse(tp.plan_parallel(["read_file", "glob"], self.attrs, trust_level="custom",
                                          trust_base="t2").use_parallel)
        self.assertFalse(tp.plan_parallel(["read_file", "glob"], self.attrs,
                                          trust_level="custom").use_parallel)

    def test_legacy_view_keeps_old_behavior(self):
        self.assertEqual(tp.plan_parallel(["read_file", "glob"], self.attrs,
                                          trust_level="standard").workers, 2)
        self.assertEqual(tp.plan_parallel(["read_file", "glob"], self.attrs,
                                          trust_level="standard",
                                          max_workers=4).workers, 4)
        self.assertTrue(tp.should_parallelize(["read_file", "glob"], self.attrs,
                                              max_workers=2))

    def test_per_tool_cap_limits_same_tool_batch(self):
        plan = tp.plan_parallel(["read_file", "read_file", "read_file", "read_file"], self.attrs,
                                trust_level="t4", max_workers=4)
        self.assertTrue(plan.use_parallel)
        self.assertEqual(plan.workers, 2, "同一只读工具最多 2 个并发")
        mixed = tp.plan_parallel(["read_file", "glob", "list_dir", "search_text"], self.attrs,
                                 trust_level="t4", max_workers=4)
        self.assertEqual(mixed.workers, 4)

    def test_tool_classes_are_explicit(self):
        self.assertEqual(tp.tool_concurrency_class("read_file"), "read")
        self.assertEqual(tp.tool_concurrency_class("web_search"), "read")
        self.assertEqual(tp.tool_concurrency_class("write_file"), "write")
        self.assertEqual(tp.tool_concurrency_class("run_command"), "heavy")
        self.assertEqual(tp.tool_concurrency_class("mcp__s__a"), "heavy")
        self.assertEqual(tp.tool_concurrency_class("custom_x"), "heavy")

    def test_write_heavy_and_mcp_are_never_parallelized(self):
        attrs = {"write_file": "parallel-read", "run_command": "parallel-read",
                 "mcp__s__a": "parallel-read", "mcp__s__b": "parallel-read"}
        self.assertFalse(tp.plan_parallel(["write_file", "write_file"], attrs,
                                          trust_level="t4").use_parallel)
        self.assertFalse(tp.plan_parallel(["run_command", "run_command"], attrs,
                                          trust_level="t4").use_parallel)
        plan = tp.plan_parallel(["mcp__s__a", "mcp__s__b"], attrs, trust_level="t4",
                                sources={"mcp__s__a": "mcp", "mcp__s__b": "mcp"})
        self.assertFalse(plan.use_parallel)
        self.assertIn("source:mcp", plan.reason)


class GateCase(unittest.TestCase):
    def _run(self, names, trust):
        calls = [{"name": name, "id": i} for i, name in enumerate(names)]
        state = {"active": 0, "max": 0}
        lock = threading.Lock()

        def worker(item):
            with lock:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
            try:
                time.sleep(0.03)
                return item["id"]
            finally:
                with lock:
                    state["active"] -= 1

        attrs = {name: "parallel-read" for name in set(names)}
        out = tp.run_parallel(calls, worker, attributes=attrs, trust_level=trust,
                              max_workers=4)
        return out, state

    def test_same_tool_gate_and_mixed_workers(self):
        out, state = self._run(["read_file"] * 4, "t4")
        self.assertEqual(out, [0, 1, 2, 3])
        self.assertEqual(state["max"], 2)
        out, state = self._run(list(READ_NAMES), "t4")
        self.assertEqual(out, [0, 1, 2, 3])
        self.assertEqual(state["max"], 4)
        out, state = self._run(list(READ_NAMES), "t3")
        self.assertEqual(out, [0, 1, 2, 3])
        self.assertEqual(state["max"], 2)
        self.assertIsNone(tp.run_parallel([{"name": "read_file"}], lambda x: x,
                                          attributes={"read_file": "parallel-read"},
                                          trust_level="t2"))


class TimedExec:
    def __init__(self, delay=0.05):
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.calls = []

    def run(self, name, args, signal=None, force_confirm=""):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append(name)
        try:
            time.sleep(self.delay)
            return ToolOutcome(ok=True, output=name + ":" + str(args.get("path", "")))
        finally:
            with self.lock:
                self.active -= 1


def _tier_view(tier, names=READ_NAMES, **over):
    base = dict(
        tool_limits={name: 10 for name in names},
        tool_names=tuple(names),
        all_tools=tuple(names),
        tool_parallel={name: "parallel-read" for name in names},
        trust_level=tier,
    )
    base.update(over)
    return make_view(**base)


def _args_for(name):
    return {
        "read_file": '{"path":"a"}',
        "glob": '{"pattern":"*"}',
        "list_dir": '{"path":"."}',
        "search_text": '{"query":"x"}',
        "write_file": '{"path":"c","content":"x"}',
        "run_command": '{"command":"echo hi"}',
    }.get(name, "{}")


def _run_calls(names, view, executor, **kw):
    tool_calls = [call("c%d" % (i + 1), name, _args_for(name))
                  for i, name in enumerate(names)]
    transport = FakeTransport([
        [StreamEnd(finish_reason="tool_calls", tool_calls=tool_calls)],
        [StreamEnd(finish_reason="stop")],
    ])
    return run(transport, executor=executor, session=FakeSession(), view=view,
               tools=TOOLS, **kw)


class LoopTierCase(unittest.TestCase):
    def test_t1_t2_run_serial_and_t3_t4_concurrent(self):
        for tier in ("t1", "t2"):
            with self.subTest(tier=tier):
                ex = TimedExec()
                events, _, _ = _run_calls(READ_NAMES, _tier_view(tier), ex)
                self.assertEqual(ex.max_active, 1)
                results = [e for e in events if e.type == "tool.result"]
                self.assertEqual([e.call_id for e in results],
                                 ["c1", "c2", "c3", "c4"])
        for tier, expected in (("t3", 2), ("t4", 4)):
            with self.subTest(tier=tier):
                ex = TimedExec()
                events, _, _ = _run_calls(READ_NAMES, _tier_view(tier), ex)
                self.assertEqual(ex.max_active, expected)
                results = [e for e in events if e.type == "tool.result"]
                self.assertEqual([e.call_id for e in results],
                                 ["c1", "c2", "c3", "c4"])

    def test_legacy_standard_and_per_tool_cap(self):
        ex = TimedExec()
        _, _, _ = _run_calls(READ_NAMES, _tier_view("standard"), ex)
        self.assertEqual(ex.max_active, 2, "旧夹具无 T 档时保留原并发")
        ex = TimedExec()
        names = ("read_file", "read_file", "read_file", "read_file")
        calls = [call("c%d" % (i + 1), "read_file", '{"path":"%s"}' % i)
                 for i in range(4)]
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=calls)],
            [StreamEnd(finish_reason="stop")],
        ])
        events, _, _ = run(transport, executor=ex, session=FakeSession(),
                           view=_tier_view("t4", names), tools=TOOLS)
        self.assertEqual(ex.max_active, 2, "T4 同一工具也受每工具 2 个并发限制")
        self.assertEqual(len([e for e in events if e.type == "tool.result"]), 4)

    def test_mcp_write_and_heavy_stay_serial_even_at_t4(self):
        cases = [
            (("mcp__s1__a", "mcp__s1__b"),
             {"mcp__s1__a": "parallel-read", "mcp__s1__b": "parallel-read"}),
            (("write_file", "write_file"),
             {"write_file": "parallel-read"}),
            (("run_command", "run_command"),
             {"run_command": "parallel-read"}),
        ]
        for names, attrs in cases:
            with self.subTest(names=names):
                ex = TimedExec()
                view = _tier_view("t4", names, tool_parallel=attrs)
                _run_calls(names, view, ex)
                self.assertEqual(ex.max_active, 1)
                self.assertEqual(ex.calls, list(names))

    def test_tool_failure_keeps_call_order(self):
        ex = FakeExecutor([
            ToolOutcome(ok=False, output="first failed"),
            ToolOutcome(ok=True, output="second ok"),
        ])
        names = ("read_file", "glob")
        events, _, _ = _run_calls(names, _tier_view("t3", names), ex)
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual([e.call_id for e in results], ["c1", "c2"])
        self.assertEqual([e.output for e in results], ["first failed", "second ok"])
        self.assertFalse(results[0].ok)
        self.assertTrue(results[1].ok)


class AbortExec:
    def __init__(self, signal):
        self.signal = signal

    def run(self, name, args, signal=None, force_confirm=""):
        self.signal.abort("操作者停止")
        raise ExecutionCancelled("已取消")


class RaceExec:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.lock = threading.Lock()

    def run(self, name, args, signal=None, force_confirm=""):
        with self.lock:
            outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class CancelAndErrorCase(unittest.TestCase):
    def test_cancel_in_parallel_run_finishes_abort_and_fills_results(self):
        signal = CancelSignal()
        names = ("read_file", "glob")
        events, _, session = _run_calls(names, _tier_view("t3", names),
                                        AbortExec(signal), signal=signal)
        calls = [e for e in events if e.type == "tool.call"]
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(e.output == CANCEL_NOTE for e in results))
        self.assertEqual(events[-1].finish_reason, "abort")
        self.assertTrue(events[-1].message.get("interrupted"))
        tool_msgs = [m for m in session.messages if m.get("role") == "tool"]
        self.assertEqual([m["content"] for m in tool_msgs], [CANCEL_NOTE, CANCEL_NOTE])

    def test_worker_exception_gets_error_finish_and_placeholders(self):
        names = ("read_file", "glob")
        ex = RaceExec([ToolOutcome(ok=True, output="ok"), RuntimeError("boom")])
        events, _, _ = _run_calls(names, _tier_view("t3", names), ex)
        calls = [e for e in events if e.type == "tool.call"]
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual(len(calls), 2)
        self.assertEqual([e.call_id for e in results], [e.call_id for e in calls])
        self.assertEqual(events[-1].finish_reason, "error")
        self.assertIn("error", [e.type for e in events])
        E.validate(events)


class MixedApprovalCase(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)

    def _world(self, calls_spec, trust="t3", signal=None, abort_on_wait=False):
        gov = _governor(read=4, heavy=1)
        rr.set_governor(gov)
        observations = {}
        lock = threading.Lock()
        active = {"n": 0, "peak": 0}

        def waiter(ticket, should_stop=None):
            snapshot = gov.snapshot()
            observations["leases"] = list(snapshot["leases"])
            observations["used"] = {
                name: pool["used"] for name, pool in snapshot["pools"].items()
                if pool["used"]}
            if abort_on_wait:
                signal.abort("操作者停止")
                return "aborted"
            return "allow"

        def precheck(conv, name, args, level, role, workspace):
            return {"needs_confirm": name == "write_file", "reason": "定向测试审批"}

        def runner(payload):
            name = payload["name"]
            if name == "read_file":
                with lock:
                    active["n"] += 1
                    active["peak"] = max(active["peak"], active["n"])
                try:
                    time.sleep(0.05)
                    return {"ok": True, "output": "read:" + str(payload["args"].get("path"))}
                finally:
                    with lock:
                        active["n"] -= 1
            observations["heavy_used"] = gov.snapshot()["pools"]["heavy"]["used"]
            return {"ok": True, "output": "written"}

        view = make_view(
            perm="write", effective_perm="write",
            tool_names=("read_file", "write_file"),
            all_tools=("read_file", "write_file"),
            tool_limits={"read_file": 10, "write_file": 10},
            tool_parallel={"read_file": "parallel-read", "write_file": "serial"},
            tool_levels={"read_file": "read", "write_file": "write"},
            trust_level=trust,
        )
        executor = Executor(
            view, allow_write=True, interactive=True,
            precheck=precheck,
            requester=lambda *a, **k: {"ticket": "t-write", "expires_at": time.time() + 60},
            waiter=waiter, runner=runner, context_archive_enabled=False,
        )
        tool_calls = []
        read_index = 0
        for i, name in enumerate(calls_spec):
            if name == "read_file":
                args = '{"path":"%s"}' % ("ab"[read_index % 2])
                read_index += 1
            else:
                args = _args_for(name)
            tool_calls.append(call("c%d" % (i + 1), name, args))
        transport = FakeTransport([
            [StreamEnd(finish_reason="tool_calls", tool_calls=tool_calls)],
            [StreamEnd(finish_reason="stop")],
        ])
        events, _, session = run(transport, executor=executor, session=FakeSession(),
                                 view=view, tools=TOOLS, signal=signal)
        return gov, observations, active, events, session

    def test_auto_reads_run_then_approval_waits_without_lease_and_uses_heavy_pool(self):
        gov, obs, active, events, session = self._world(
            ["read_file", "read_file", "write_file"])
        self.assertEqual(active["peak"], 2, "前两个只读自动调用应并发")
        self.assertEqual(obs["leases"], [], "等待审批时不得持有任何资源租约")
        self.assertEqual(obs["used"], {})
        self.assertEqual(obs["heavy_used"], 1, "写类工具执行时占用 heavy 池租约")
        types = [e.type for e in events if e.type in ("tool.call", "tool.approval",
                                                      "tool.result")]
        self.assertEqual(types, ["tool.call", "tool.call", "tool.result", "tool.result",
                                 "tool.call", "tool.approval", "tool.result"])
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual([e.call_id for e in results], ["c1", "c2", "c3"])
        self.assertEqual([e.output for e in results], ["read:a", "read:b", "written"])
        tool_msgs = [m for m in session.messages if m.get("role") == "tool"]
        self.assertEqual([m["content"] for m in tool_msgs],
                         ["read:a", "read:b", "written"])
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)

    def test_pending_call_before_auto_reads_keeps_order_then_runs_group(self):
        gov, obs, active, events, _ = self._world(
            ["write_file", "read_file", "read_file"])
        self.assertEqual(active["peak"], 2, "审批完成后的连续只读段仍可并发")
        self.assertEqual(obs["leases"], [])
        self.assertEqual(obs["heavy_used"], 1)
        types = [e.type for e in events if e.type in ("tool.call", "tool.approval",
                                                      "tool.result")]
        self.assertEqual(types, ["tool.call", "tool.approval", "tool.result",
                                 "tool.call", "tool.call", "tool.result", "tool.result"])
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual([e.call_id for e in results], ["c1", "c2", "c3"])
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_non_contiguous_mixed_batch_falls_back_serial(self):
        names = ("read_file", "write_file")
        view = _tier_view("t4", names, tool_parallel={
            "read_file": "parallel-read", "write_file": "serial"})
        ex = TimedExec()
        _run_calls(["read_file", "write_file", "read_file"], view, ex)
        self.assertEqual(ex.max_active, 1)
        self.assertEqual(ex.calls, ["read_file", "write_file", "read_file"])

    def test_mixed_batch_parallelizes_contiguous_runs_around_serial_barrier(self):
        names = ("read_file", "write_file")
        view = _tier_view("t4", names, tool_parallel={
            "read_file": "parallel-read", "write_file": "serial"})
        ex = TimedExec()
        seq = ["read_file", "read_file", "write_file", "read_file", "read_file"]
        events, _, _ = _run_calls(seq, view, ex)
        self.assertEqual(ex.max_active, 2, "串行写两侧的连续只读段各自可并发")
        self.assertEqual(ex.calls, seq, "跨段不得改变原调用顺序")
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual([e.call_id for e in results],
                         ["c1", "c2", "c3", "c4", "c5"])
        kinds = [e.type for e in events if e.type in ("tool.call", "tool.result")]
        self.assertEqual(kinds, ["tool.call", "tool.call", "tool.result", "tool.result",
                                 "tool.call", "tool.result", "tool.call", "tool.call",
                                 "tool.result", "tool.result"])

    def test_cancel_during_mixed_approval_fills_cancel_and_aborts(self):
        signal = CancelSignal()
        gov, obs, active, events, _ = self._world(
            ["read_file", "read_file", "write_file"], signal=signal, abort_on_wait=True)
        self.assertEqual(active["peak"], 2)
        self.assertEqual(obs["leases"], [])
        results = [e for e in events if e.type == "tool.result"]
        self.assertEqual([e.call_id for e in results], ["c1", "c2", "c3"])
        self.assertEqual(results[-1].output, CANCEL_NOTE)
        self.assertEqual(events[-1].finish_reason, "abort")
        self.assertTrue(events[-1].message.get("interrupted"))
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)


class McpGateCase(unittest.TestCase):
    def test_mcp_per_server_gate_remains_one(self):
        gov = _governor()
        gate = ResourceGovernorGate(gov)
        first = gate.acquire("s1", timeout=0.2)
        try:
            with self.assertRaises(McpConcurrencyError):
                gate.acquire("s1", timeout=0.05)
            other = gate.acquire("s2", timeout=0.2)
            other.release()
        finally:
            first.release()
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)


class ViewTrustBaseCase(unittest.TestCase):
    def test_view_carries_custom_trust_base(self):
        index = {"workspaces": [{
            "id": "w1", "folder": "D:/ws", "includeListing": False,
            "convs": [{"id": "c1", "perm": "read", "model": "qwen"}],
        }]}
        tools = {
            "level": "read", "workspace": "D:/ws", "workspace_note": "",
            "tools": [{"name": "read", "level": "read", "kind": "read"}],
        }
        models = {"base": {
            "alias": "qwen", "tools_level": "read", "max_tokens": 1024,
            "trust": "custom", "trust_base": "t4", "trust_limits": {},
            "exists": True,
        }}
        resolved = view_mod.resolve("c1", index=index, tools=tools,
                                    models=models, active="base")
        self.assertEqual(resolved.trust_level, "custom")
        self.assertEqual(resolved.trust_base, "t4")
        self.assertEqual(tp.trust_parallel_workers(resolved.trust_level,
                                                   resolved.trust_base), 4)


if __name__ == "__main__":
    unittest.main()
