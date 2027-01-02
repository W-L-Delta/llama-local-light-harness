# -*- coding: utf-8 -*-
"""后台任务与定时命令的 ResourceGovernor 生命周期租约测试。"""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import background_jobs, resource_runtime as rr, sandbox, scheduler_exec  # noqa: E402
from core.resource_governor import ResourceGovernor  # noqa: E402

GIB = 1024 ** 3


def _probe():
    return {"ram_total": 16 * GIB, "ram_available": 8 * GIB,
            "vram_total": 4 * GIB, "vram_available": 4 * GIB,
            "disk_total": 100 * GIB, "disk_available": 90 * GIB}


def _wait(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class BackgroundLeaseTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-bg-resource-")
        self.ws = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self._old_jobs = background_jobs.JOBS
        self.jobs = background_jobs.BackgroundJobs()
        background_jobs.JOBS = self.jobs
        self.addCleanup(self._restore)
        audit = mock.patch("core.shellguard.audit", return_value={"ok": True})
        audit.start()
        self.addCleanup(audit.stop)

    def _restore(self):
        for job in list(self.jobs._jobs.values()):
            if job.status == "running":
                try:
                    self.jobs.stop(job.id, job.conv, wait_seconds=1.0)
                except Exception:  # noqa: BLE001 - 清理不能掩盖断言失败
                    pass
        deadline = time.monotonic() + 3.0
        while (time.monotonic() < deadline
               and any(j.status == "running" for j in self.jobs._jobs.values())):
            time.sleep(0.02)
        background_jobs.JOBS = self._old_jobs

    def _governor(self, background=1):
        gov = ResourceGovernor(probe=_probe, capacities={"background": background})
        rr.set_governor(gov)
        return gov

    def test_completed_job_holds_background_lease_for_whole_run(self):
        gov = self._governor()
        started, release = threading.Event(), threading.Event()

        def run_tool(name, args, workspace, level, **kwargs):
            started.set()
            release.wait(3)
            return {"ok": True, "exit_code": 0}

        with mock.patch.object(sandbox, "run_tool", side_effect=run_tool):
            res = self.jobs.start("c1", "echo hi", str(self.ws))
            self.assertTrue(res["ok"], res)
            job = res["job"]
            try:
                self.assertTrue(started.wait(2), "后台命令应开始执行")
                rows = [item for item in gov.snapshot()["leases"]
                        if item["pool"] == "background"]
                self.assertEqual(len(rows), 1, "整个运行期间必须持有 background 租约")
                self.assertEqual(rows[0]["request_id"], rr.background_request_id(job.id))
                self.assertEqual(rows[0]["priority_name"], "background")
                self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 1)
                self.assertEqual(job.status, "running")
            finally:
                release.set()
        self.assertTrue(_wait(lambda: job.status == "exited"))
        self.assertTrue(_wait(lambda: gov.snapshot()["pools"]["background"]["used"] == 0))
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_timeout_and_failure_release_background_lease(self):
        for mode, expected in (("timeout", "timeout"), ("raise", "failed")):
            gov = self._governor()
            started, release = threading.Event(), threading.Event()

            def run_tool(name, args, workspace, level, mode=mode,
                         started=started, release=release, **kwargs):
                started.set()
                release.wait(3)
                if mode == "raise":
                    raise RuntimeError("boom")
                return {"ok": False, "timed_out": True, "exit_code": -1,
                        "error": "后台命令超时"}

            with mock.patch.object(sandbox, "run_tool", side_effect=run_tool):
                res = self.jobs.start("c1", "echo " + mode, str(self.ws))
                self.assertTrue(res["ok"], res)
                job = res["job"]
                try:
                    self.assertTrue(started.wait(2))
                    self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 1)
                finally:
                    release.set()
            self.assertTrue(_wait(lambda job=job, expected=expected: job.status == expected),
                            job.status)
            self.assertTrue(_wait(
                lambda gov=gov: gov.snapshot()["pools"]["background"]["used"] == 0))
            self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)

    def test_stop_running_job_releases_lease(self):
        gov = self._governor()
        started = threading.Event()

        def run_tool(name, args, workspace, level, **kwargs):
            started.set()
            log_dir = Path(workspace) / Path(str(args.get("_log_file") or "")).parent
            log_dir.mkdir(parents=True, exist_ok=True)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if (log_dir / background_jobs.CANCEL_FILE_NAME).exists():
                    return {"ok": False, "cancelled": True, "exit_code": -1,
                            "error": "已按要求停止后台任务"}
                time.sleep(0.02)
            return {"ok": True, "exit_code": 0}

        with mock.patch.object(sandbox, "run_tool", side_effect=run_tool):
            res = self.jobs.start("c1", "sleep", str(self.ws))
            self.assertTrue(res["ok"], res)
            job = res["job"]
            self.assertTrue(started.wait(2))
            self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 1)
            out = self.jobs.stop(job.id, "c1", wait_seconds=2.0)
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["status"], "cancelled")
            self.assertTrue(_wait(lambda: gov.snapshot()["pools"]["background"]["used"] == 0))
            self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_stop_queued_job_does_not_touch_running_job(self):
        gov = self._governor()
        started, release = threading.Event(), threading.Event()
        calls = []

        def run_tool(name, args, workspace, level, **kwargs):
            calls.append(args.get("command"))
            started.set()
            release.wait(3)
            return {"ok": True, "exit_code": 0}

        with mock.patch.object(sandbox, "run_tool", side_effect=run_tool):
            first = self.jobs.start("c1", "echo first", str(self.ws))["job"]
            self.assertTrue(started.wait(2))
            second = self.jobs.start("c2", "echo second", str(self.ws))["job"]
            try:
                self.assertTrue(_wait(lambda: any(
                    item["request_id"] == rr.background_request_id(second.id)
                    for item in gov.snapshot()["waiting"])))
                self.assertEqual(calls, ["echo first"], "排队中的任务不得提前执行")
                self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 1)
                out = self.jobs.stop(second.id, "c2", wait_seconds=2.0)
                self.assertTrue(out["ok"], out)
                self.assertEqual(out["status"], "cancelled")
                self.assertTrue(_wait(lambda: not any(
                    item["request_id"] == rr.background_request_id(second.id)
                    for item in gov.snapshot()["waiting"])))
                self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 1)
                self.assertEqual(first.status, "running")
                self.assertEqual(calls, ["echo first"])
            finally:
                release.set()
        self.assertTrue(_wait(lambda: first.status == "exited"))
        self.assertTrue(_wait(lambda: gov.snapshot()["pools"]["background"]["used"] == 0))

    def test_background_pool_limits_concurrent_jobs(self):
        gov = self._governor()
        lock = threading.Lock()
        calls = []
        events = []
        active = 0
        peak = 0

        def run_tool(name, args, workspace, level, **kwargs):
            nonlocal active, peak
            event = threading.Event()
            with lock:
                calls.append(args.get("command"))
                events.append(event)
                active += 1
                peak = max(peak, active)
            try:
                event.wait(3)
                return {"ok": True, "exit_code": 0}
            finally:
                with lock:
                    active -= 1

        with mock.patch.object(sandbox, "run_tool", side_effect=run_tool):
            first = self.jobs.start("c1", "echo a", str(self.ws))["job"]
            self.assertTrue(_wait(lambda: len(calls) == 1))
            second = self.jobs.start("c2", "echo b", str(self.ws))["job"]
            try:
                self.assertTrue(_wait(lambda: any(
                    item["request_id"] == rr.background_request_id(second.id)
                    for item in gov.snapshot()["waiting"])))
                self.assertEqual(len(calls), 1)
                self.assertEqual(peak, 1)
                with lock:
                    events[0].set()
                self.assertTrue(_wait(lambda: len(calls) == 2))
                self.assertEqual(peak, 1, "background 池容量 1 时并发不得超限")
                self.assertTrue(_wait(lambda: gov.snapshot()["pools"]["background"]["used"] == 1))
                with lock:
                    events[1].set()
            finally:
                with lock:
                    for event in events:
                        event.set()
        self.assertTrue(_wait(lambda: first.status == "exited" and second.status == "exited"))
        self.assertTrue(_wait(lambda: gov.snapshot()["pools"]["background"]["used"] == 0))
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)


class SchedulerLeaseTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-sched-resource-")
        self.ws = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _patches(self, run_tool):
        return (
            mock.patch.object(scheduler_exec, "check_shell_policy", return_value=None),
            mock.patch.object(scheduler_exec.shellguard, "audit", return_value={"ok": True}),
            mock.patch.object(scheduler_exec.sandbox, "is_host_tool", return_value=True),
            mock.patch.object(scheduler_exec.sandbox, "run_tool", side_effect=run_tool),
        )

    def test_scheduled_command_holds_and_releases_background_lease(self):
        gov = ResourceGovernor(probe=_probe, capacities={"background": 1})
        rr.set_governor(gov)
        seen = []

        def run_tool(name, args, workspace, level, **kwargs):
            snap = gov.snapshot()
            seen.append([item for item in snap["leases"] if item["pool"] == "background"])
            if args.get("command") == "boom":
                raise RuntimeError("sandbox down")
            return {"ok": True, "output": "exit=0\nok\n"}

        patches = self._patches(run_tool)
        with patches[0], patches[1], patches[2], patches[3]:
            code, out, ok = scheduler_exec.run_scheduled_command("echo hi", str(self.ws))
            self.assertEqual((code, ok), (0, True), out)
            self.assertTrue(seen and len(seen[0]) == 1, "命令执行期间应持有 background 租约")
            self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 0)
            code, out, ok = scheduler_exec.run_scheduled_command("boom", str(self.ws))
            self.assertEqual((code, ok), (-1, False))
            self.assertIn("sandbox down", out)
            self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 0)
            self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)

    def test_scheduled_command_lease_timeout_does_not_run(self):
        gov = ResourceGovernor(probe=_probe, capacities={"background": 1})
        rr.set_governor(gov)
        held = gov.acquire("background", request_id="hold-schedule")
        old_timeout = rr.OPERATION_TIMEOUT_MS
        rr.OPERATION_TIMEOUT_MS = 80
        self.addCleanup(setattr, rr, "OPERATION_TIMEOUT_MS", old_timeout)
        run_tool = mock.Mock(return_value={"ok": True, "output": "exit=0\n"})
        patches = self._patches(run_tool)
        try:
            with patches[0], patches[1], patches[2], patches[3]:
                code, out, ok = scheduler_exec.run_scheduled_command("echo hi", str(self.ws))
            self.assertEqual((code, ok), (-1, False))
            self.assertIn("资源", out)
            run_tool.assert_not_called()
            self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 1)
            self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)
        finally:
            gov.release(held)
        self.assertEqual(gov.snapshot()["pools"]["background"]["used"], 0)


if __name__ == "__main__":
    unittest.main()
