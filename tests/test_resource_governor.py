# -*- coding: utf-8 -*-
"""资源治理器纯内核（设计 §16.1 / §17.1）测试。"""
import json
import queue
import sys
import threading
import time
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
from core.resource_governor import (  # noqa: E402
    AcquireCancelled, AcquireTimeout, AcquireUnavailable, DuplicateRequestError,
    GovernorClosedError, PRIORITY_BACKGROUND, PRIORITY_CONTINUATION, PRIORITY_DOWNLOAD,
    PRIORITY_NEW_TURN, PRIORITY_WORKER, ResourceGovernor, ResourceInfo, UnknownPoolError,
    classify_tool_pool, mcp_pool, normalize_priority,
)
GIB = 1024 ** 3
def good_probe():
    return ResourceInfo(ram_total=16 * GIB, ram_available=8 * GIB,
                        vram_total=4 * GIB, vram_available=4 * GIB,
                        disk_total=100 * GIB, disk_available=90 * GIB, source="test")
def wait_until(predicate, timeout=2.0, interval=0.005):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()
def is_waiting(gov, request_id):
    return any(item["request_id"] == request_id for item in gov.snapshot()["waiting"])
class PoolCapacityTest(unittest.TestCase):
    def setUp(self):
        self.gov = ResourceGovernor(probe=good_probe)
    def tearDown(self):
        self.gov.close()
    def test_standard_capacities_and_non_blocking_read_path(self):
        snap = self.gov.snapshot()
        self.assertEqual(
            {name: snap["pools"][name]["capacity"] for name in ("read", "network", "exec", "heavy")},
            {"read": 4, "network": 4, "exec": 2, "heavy": 1})
        self.assertFalse(snap["conservative"])
        leases = [self.gov.try_acquire("read", request_id=f"r{i}") for i in range(4)]
        self.assertEqual(self.gov.snapshot()["pools"]["read"]["used"], 4)
        with self.assertRaises(AcquireUnavailable) as ctx:
            self.gov.try_acquire("read", request_id="r-over")
        self.assertEqual(ctx.exception.code, "busy")
        self.assertTrue(self.gov.release(leases[0]))
        extra = self.gov.try_acquire("read", request_id="r-extra")
        self.assertEqual(self.gov.snapshot()["pools"]["read"]["used"], 4)
        self.assertEqual(len({lease.lease_id for lease in [*leases, extra]}), 5)
        self.assertTrue(self.gov.release(extra))
        for lease in leases[1:]:
            self.assertTrue(self.gov.release(lease))
        self.assertEqual(self.gov.snapshot()["pools"]["read"]["used"], 0)
    def test_capacity_lowering_does_not_preempt_granted_leases(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 2})
        try:
            first = gov.try_acquire("read")
            second = gov.try_acquire("read")
            self.assertEqual(gov.set_capacity("read", 1), 1)
            snap = gov.snapshot()
            self.assertEqual(snap["pools"]["read"]["capacity"], 1)
            self.assertEqual(snap["pools"]["read"]["used"], 2)
            self.assertEqual(snap["pools"]["read"]["available"], 0)
            with self.assertRaises(AcquireUnavailable):
                gov.try_acquire("read")
            self.assertTrue(gov.release(first))
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 1)
            with self.assertRaises(AcquireUnavailable):
                gov.try_acquire("read")
            self.assertTrue(gov.release(second))
            self.assertEqual(gov.try_acquire("read").units, 1)
        finally:
            gov.close()
    def test_capacity_increase_wakes_waiter(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 1})
        held = gov.try_acquire("read")
        result = {}
        gate = threading.Event()
        def waiter():
            try:
                lease = gov.acquire("read", request_id="cap-wait", timeout_ms=3000)
                result["lease"] = lease
                gate.wait(3)
                gov.release(lease)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                result["error"] = exc
        thread = threading.Thread(target=waiter, daemon=True)
        try:
            thread.start()
            self.assertTrue(wait_until(lambda: is_waiting(gov, "cap-wait")))
            self.assertEqual(gov.set_capacity("read", 2), 2)
            self.assertTrue(wait_until(lambda: "lease" in result or "error" in result))
            self.assertIn("lease", result)
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 2)
            gate.set()
            self.assertTrue(gov.release(held))
            thread.join(2)
            self.assertFalse(thread.is_alive())
        finally:
            gate.set()
            gov.close()
            thread.join(3)
    def test_concurrent_grants_do_not_exceed_capacity(self):
        active = 0
        peak = 0
        lock = threading.Lock()
        two_active = threading.Event()
        finish = threading.Event()
        errors = []
        def worker(index):
            nonlocal active, peak
            try:
                lease = self.gov.acquire("exec", request_id=f"exec-{index}", timeout_ms=3000)
                with lock:
                    active += 1
                    peak = max(peak, active)
                    if active >= 2:
                        two_active.set()
                finish.wait(3)
                with lock:
                    active -= 1
                self.gov.release(lease)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                errors.append(exc)
        threads = [threading.Thread(target=worker, args=(index,), daemon=True)
                   for index in range(5)]
        try:
            for thread in threads:
                thread.start()
            self.assertTrue(two_active.wait(2.0))
            time.sleep(0.02)
            with lock:
                self.assertLessEqual(active, 2)
            self.assertEqual(self.gov.snapshot()["pools"]["exec"]["used"], 2)
        finally:
            finish.set()
            for thread in threads:
                thread.join(3)
            self.gov.close()
        self.assertEqual(errors, [])
        self.assertEqual(peak, 2)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(self.gov.snapshot()["pools"]["exec"]["used"], 0)
class PriorityAndWakeTest(unittest.TestCase):
    def test_priority_order_and_fifo_within_priority(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 1})
        held = gov.try_acquire("read")
        outgoing = queue.Queue()
        gates = {}
        threads = []
        specs = [("low", PRIORITY_DOWNLOAD), ("worker1", PRIORITY_WORKER),
                 ("worker2", PRIORITY_WORKER), ("turn", PRIORITY_NEW_TURN),
                 ("continue", PRIORITY_CONTINUATION)]
        try:
            for rid, priority in specs:
                gates[rid] = threading.Event()
                def worker(request_id=rid, prio=priority):
                    try:
                        lease = gov.acquire("read", priority=prio, request_id=request_id,
                                            timeout_ms=3000)
                        outgoing.put(request_id)
                        gates[request_id].wait(3)
                        gov.release(lease)
                    except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                        outgoing.put(exc)
                thread = threading.Thread(target=worker, daemon=True)
                threads.append(thread)
                thread.start()
                self.assertTrue(wait_until(lambda rid=rid: is_waiting(gov, rid)))
            waiting = gov.snapshot()["waiting"]
            self.assertEqual([item["request_id"] for item in waiting],
                             ["continue", "turn", "worker1", "worker2", "low"])
            self.assertEqual([item["position"] for item in waiting], [1, 2, 3, 4, 5])
            self.assertTrue(all(item["reason"] == "capacity" for item in waiting))
            self.assertEqual(waiting[0]["priority_name"], "continue")
            self.assertEqual(waiting[-1]["priority_name"], "download")
            gov.release(held)
            granted = []
            for _ in specs:
                rid = outgoing.get(timeout=2)
                self.assertNotIsInstance(rid, Exception)
                granted.append(rid)
                gates[rid].set()
            self.assertEqual(granted, ["continue", "turn", "worker1", "worker2", "low"])
        finally:
            for gate in gates.values():
                gate.set()
            for thread in threads:
                thread.join(3)
            gov.close()
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)
    def test_release_wakes_queued_request(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 1})
        held = gov.try_acquire("read", request_id="held")
        result = {}
        def waiter():
            try:
                result["lease"] = gov.acquire("read", request_id="wake", timeout_ms=3000)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                result["error"] = exc
        thread = threading.Thread(target=waiter, daemon=True)
        try:
            thread.start()
            self.assertTrue(wait_until(lambda: is_waiting(gov, "wake")))
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 1)
            self.assertTrue(gov.release(held))
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertIn("lease", result)
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 1)
            self.assertTrue(gov.release(result["lease"]))
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)
        finally:
            gov.close()
            thread.join(3)
    def test_priority_names_are_normalized(self):
        self.assertEqual(normalize_priority("download"), PRIORITY_DOWNLOAD)
        self.assertEqual(normalize_priority("background"), PRIORITY_BACKGROUND)
        self.assertEqual(normalize_priority("worker"), PRIORITY_WORKER)
        self.assertEqual(normalize_priority("turn"), PRIORITY_NEW_TURN)
        self.assertEqual(normalize_priority("continue"), PRIORITY_CONTINUATION)
        with self.assertRaises(ValueError):
            normalize_priority("unknown-priority")
class CancellationAndLifetimeTest(unittest.TestCase):
    def test_timeout_removes_queued_request_and_returns_explicit_error(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 1})
        held = gov.try_acquire("read", request_id="held")
        try:
            with self.assertRaises(AcquireTimeout) as ctx:
                gov.acquire("read", request_id="late", timeout_ms=20)
            self.assertEqual(ctx.exception.code, "timeout")
            self.assertEqual(ctx.exception.request_id, "late")
            snap = gov.snapshot()
            self.assertEqual(snap["pools"]["read"]["used"], 1)
            self.assertEqual(snap["waiting"], [])
            self.assertTrue(gov.release(held))
            lease = gov.try_acquire("read", request_id="late")
            self.assertEqual(lease.request_id, "late")
            self.assertTrue(gov.release(lease))
        finally:
            gov.close()
    def test_cancel_removes_only_queued_requests(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 1})
        held = gov.try_acquire("read", request_id="held")
        result = {}
        def waiter():
            try:
                gov.acquire("read", request_id="queued", timeout_ms=3000)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                result["error"] = exc
        thread = threading.Thread(target=waiter, daemon=True)
        try:
            thread.start()
            self.assertTrue(wait_until(lambda: is_waiting(gov, "queued")))
            self.assertTrue(gov.cancel("queued"))
            self.assertFalse(gov.cancel("queued"))
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertIsInstance(result.get("error"), AcquireCancelled)
            self.assertEqual(result["error"].code, "cancelled")
            self.assertEqual(gov.snapshot()["waiting"], [])
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 1)
            self.assertFalse(gov.cancel("held"))
            self.assertTrue(gov.release(held))
        finally:
            gov.close()
            thread.join(3)
    def test_cancel_all_and_close_cancel_queued_only(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 1})
        held = gov.try_acquire("read", request_id="held")
        errors = {}
        threads = []
        def waiter(request_id):
            try:
                gov.acquire("read", request_id=request_id, timeout_ms=3000)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                errors[request_id] = exc
        try:
            for rid in ("a", "b"):
                thread = threading.Thread(target=waiter, args=(rid,), daemon=True)
                threads.append(thread)
                thread.start()
                self.assertTrue(wait_until(lambda value=rid: is_waiting(gov, value)))
            self.assertEqual(gov.cancel_all(), 2)
            for thread in threads:
                thread.join(2)
            self.assertIsInstance(errors.get("a"), AcquireCancelled)
            self.assertIsInstance(errors.get("b"), AcquireCancelled)
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 1)
            late = threading.Thread(target=waiter, args=("c",), daemon=True)
            threads.append(late)
            late.start()
            self.assertTrue(wait_until(lambda: is_waiting(gov, "c")))
            self.assertEqual(gov.close(), 1)
            late.join(2)
            self.assertFalse(late.is_alive())
            self.assertIsInstance(errors.get("c"), GovernorClosedError)
            with self.assertRaises(GovernorClosedError):
                gov.try_acquire("read")
            with self.assertRaises(GovernorClosedError):
                gov.acquire("read", timeout_ms=10)
            self.assertEqual(gov.close(), 0)
            self.assertTrue(gov.release(held))
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)
        finally:
            gov.close()
            for thread in threads:
                thread.join(3)
    def test_pause_blocks_new_grants_until_resume(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 2})
        result = {}
        def waiter():
            try:
                result["lease"] = gov.acquire("read", request_id="paused-wait", timeout_ms=3000)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                result["error"] = exc
        thread = threading.Thread(target=waiter, daemon=True)
        try:
            gov.pause("maintenance")
            with self.assertRaises(AcquireUnavailable) as ctx:
                gov.try_acquire("read")
            self.assertEqual(ctx.exception.code, "paused")
            thread.start()
            self.assertTrue(wait_until(lambda: is_waiting(gov, "paused-wait")))
            snap = gov.snapshot()
            self.assertTrue(snap["paused"])
            self.assertEqual(snap["pause_reason"], "maintenance")
            self.assertEqual(snap["waiting"][0]["reason"], "paused")
            self.assertEqual(gov.resume(), 1)
            thread.join(2)
            self.assertIn("lease", result)
            self.assertTrue(gov.release(result["lease"]))
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)
        finally:
            gov.close()
            thread.join(3)
class ModelSlotTest(unittest.TestCase):
    def test_model_slots_are_per_instance_and_reusable(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"model:inst-a": 2})
        try:
            first = gov.try_acquire("model", key="inst-a", request_id="m1")
            second = gov.try_acquire("model", key="inst-a", request_id="m2")
            with self.assertRaises(AcquireUnavailable) as ctx:
                gov.try_acquire("model", key="inst-a")
            self.assertEqual(ctx.exception.code, "busy")
            other = gov.try_acquire("model", key="inst-b")
            self.assertEqual((first.pool, first.key), ("model", "inst-a"))
            self.assertEqual(other.key, "inst-b")
            with self.assertRaises(AcquireUnavailable):
                gov.try_acquire("model", key="inst-b")
            self.assertEqual(gov.snapshot()["pools"]["model:inst-a"]["capacity"], 2)
            self.assertEqual(gov.snapshot()["pools"]["model:inst-b"]["capacity"], 1)
            self.assertTrue(gov.release(first))
            reused = gov.try_acquire("model", key="inst-a", request_id="m3")
            self.assertEqual(reused.key, "inst-a")
            self.assertTrue(gov.release(second))
            self.assertTrue(gov.release(other))
            self.assertTrue(gov.release(reused))
            self.assertEqual(gov.snapshot()["pools"]["model:inst-a"]["used"], 0)
        finally:
            gov.close()
class ProbeAndAdmissionTest(unittest.TestCase):
    def test_broken_probe_falls_back_to_conservative_capacities(self):
        def broken():
            raise RuntimeError("no-info")
        gov = ResourceGovernor(probe=broken)
        try:
            snap = gov.snapshot()
            self.assertTrue(snap["conservative"])
            self.assertFalse(snap["detected"])
            self.assertEqual(snap["probe_error"], "RuntimeError")
            self.assertEqual(
                {name: snap["pools"][name]["capacity"] for name in ("read", "network", "exec", "heavy")},
                {"read": 2, "network": 2, "exec": 1, "heavy": 1})
            self.assertEqual(snap["capacity_defaults"], {"model": 1, "mcp": 1})
            self.assertEqual(gov.try_acquire("read").units, 1)
        finally:
            gov.close()
    def test_unknown_pool_is_rejected(self):
        gov = ResourceGovernor(probe=good_probe)
        try:
            with self.assertRaises(UnknownPoolError) as ctx:
                gov.try_acquire("not-a-pool")
            self.assertEqual(ctx.exception.code, "unknown_pool")
            with self.assertRaises(UnknownPoolError):
                gov.set_capacity("not-a-pool", 2)
        finally:
            gov.close()
    def test_ram_admission_waits_and_release_wakes(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"heavy": 2})
        result = {}
        def waiter():
            try:
                result["lease"] = gov.acquire("heavy", ram_bytes=4 * GIB,
                                              request_id="ram-wait", timeout_ms=3000)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                result["error"] = exc
        thread = threading.Thread(target=waiter, daemon=True)
        try:
            first = gov.acquire("heavy", ram_bytes=4 * GIB, request_id="ram-first")
            thread.start()
            self.assertTrue(wait_until(lambda: is_waiting(gov, "ram-wait")))
            snap = gov.snapshot()
            self.assertEqual(snap["waiting"][0]["reason"], "ram")
            self.assertTrue(gov.release(first))
            thread.join(2)
            self.assertIn("lease", result)
            self.assertEqual(gov.snapshot()["resources"]["ram"]["admitted"], 4 * GIB)
            self.assertTrue(gov.release(result["lease"]))
        finally:
            gov.close()
            thread.join(3)
    def test_ram_reserve_and_unknown_vram_admission(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"heavy": 2}, ram_reserve=7 * GIB)
        try:
            with self.assertRaises(AcquireUnavailable):
                gov.try_acquire("heavy", ram_bytes=2 * GIB)
            accepted = gov.try_acquire("heavy", ram_bytes=1 * GIB)
            self.assertEqual(accepted.ram_bytes, 1 * GIB)
            self.assertTrue(gov.release(accepted))
        finally:
            gov.close()
        no_vram = ResourceGovernor(probe=lambda: ResourceInfo(
            ram_total=16 * GIB, ram_available=8 * GIB,
            disk_total=100 * GIB, disk_available=90 * GIB))
        try:
            with self.assertRaises(AcquireUnavailable) as ctx:
                no_vram.try_acquire("heavy", vram_bytes=1)
            self.assertEqual(ctx.exception.code, "admission_unavailable")
        finally:
            no_vram.close()
class ToolClassificationTest(unittest.TestCase):
    def test_read_network_exec_heavy_and_mcp(self):
        for name in ("list_dir", "read_file", "glob", "search_text", "git_inspect",
                     "diff_view", "view_image", "recall_context", "read_output"):
            self.assertEqual(classify_tool_pool(name), "read", name)
        for name in ("web_search", "web_fetch", "http_request", "download_file"):
            self.assertEqual(classify_tool_pool(name), "network", name)
        for name in ("run_command", "run_python", "run_tests", "run_in_background"):
            self.assertEqual(classify_tool_pool(name), "exec", name)
        for name in ("screenshot", "capture_window", "export_pdf", "write_file",
                     "edit_file", "unknown_tool"):
            self.assertEqual(classify_tool_pool(name), "heavy", name)
        self.assertEqual(classify_tool_pool("web_search", source="mcp", mcp_server="fs"), "mcp:fs")
        self.assertEqual(classify_tool_pool("anything", source="mcp"), "mcp:unknown")
        self.assertEqual(classify_tool_pool("custom_tool", source="custom"), "heavy")
        self.assertEqual(mcp_pool("search"), "mcp:search")
        self.assertEqual(mcp_pool(""), "mcp:unknown")
class ReleaseSafetyAndSnapshotTest(unittest.TestCase):
    def test_release_is_idempotent_and_duplicate_safe(self):
        gov = ResourceGovernor(probe=good_probe)
        try:
            lease = gov.try_acquire("read", request_id="once")
            self.assertTrue(gov.release(lease))
            self.assertFalse(gov.release(lease))
            self.assertFalse(gov.release(lease.lease_id))
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)
            lease = gov.try_acquire("read", request_id="twice")
            barrier = threading.Barrier(8)
            lock = threading.Lock()
            results = []
            def releaser():
                barrier.wait()
                value = gov.release(lease)
                with lock:
                    results.append(value)
            threads = [threading.Thread(target=releaser, daemon=True) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(3)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(results.count(True), 1)
            self.assertEqual(results.count(False), 7)
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)
        finally:
            gov.close()
    def test_duplicate_request_id_is_rejected_until_released(self):
        gov = ResourceGovernor(probe=good_probe)
        try:
            lease = gov.try_acquire("read", request_id="same")
            with self.assertRaises(DuplicateRequestError) as ctx:
                gov.try_acquire("read", request_id="same")
            self.assertEqual(ctx.exception.code, "duplicate_request")
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 1)
            self.assertTrue(gov.release(lease))
            again = gov.try_acquire("read", request_id="same")
            self.assertTrue(gov.release(again))
        finally:
            gov.close()
    def test_snapshot_has_capacity_queue_lease_and_json(self):
        gov = ResourceGovernor(probe=good_probe, capacities={"read": 1})
        held = gov.acquire("read", key="file-a", priority=PRIORITY_CONTINUATION,
                           turn_id="turn-1", agent_id="agent-7", request_id="held")
        result = {}
        def waiter():
            try:
                result["lease"] = gov.acquire("read", priority=PRIORITY_WORKER,
                                              turn_id="turn-2", agent_id="worker-2",
                                              request_id="queued-1", timeout_ms=3000)
            except Exception as exc:  # noqa: BLE001 - 记录线程错误供断言
                result["error"] = exc
        thread = threading.Thread(target=waiter, daemon=True)
        try:
            thread.start()
            self.assertTrue(wait_until(lambda: is_waiting(gov, "queued-1")))
            snap = gov.snapshot()
            self.assertIsInstance(json.dumps(snap), str)
            self.assertEqual(json.loads(json.dumps(snap)), snap)
            pool = snap["pools"]["read"]
            self.assertEqual((pool["capacity"], pool["used"], pool["available"], pool["waiting"],
                              pool["leases"]), (1, 1, 0, 1, 1))
            self.assertEqual(pool["queue"], ["queued-1"])
            waiting = snap["waiting"][0]
            self.assertEqual(waiting["position"], 1)
            self.assertEqual(waiting["reason"], "capacity")
            self.assertEqual(waiting["request_id"], "queued-1")
            self.assertEqual(waiting["pool"], "read")
            self.assertEqual(waiting["priority"], PRIORITY_WORKER)
            self.assertEqual(waiting["priority_name"], "worker")
            self.assertEqual((waiting["turn_id"], waiting["agent_id"]), ("turn-2", "worker-2"))
            self.assertIsInstance(waiting["queued_at"], float)
            lease = snap["leases"][0]
            self.assertEqual(lease["lease_id"], held.lease_id)
            self.assertEqual((lease["pool"], lease["key"], lease["units"]), ("read", "file-a", 1))
            self.assertEqual(lease["priority"], PRIORITY_CONTINUATION)
            self.assertEqual(lease["priority_name"], "continue")
            self.assertEqual((lease["turn_id"], lease["agent_id"], lease["request_id"]),
                             ("turn-1", "agent-7", "held"))
            self.assertGreater(lease["acquired_at"], 0)
            self.assertTrue(gov.release(held))
            thread.join(2)
            self.assertIn("lease", result)
            self.assertTrue(gov.release(result["lease"]))
            self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)
        finally:
            gov.close()
            thread.join(3)
if __name__ == "__main__":
    unittest.main()
