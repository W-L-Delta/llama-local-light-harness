# -*- coding: utf-8 -*-
"""P0 资源边界补齐：模型加载/切卡、Office/PDF/归档字节、后台/定时估算与容量配置 API。"""
import json
import math
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent.executor import Executor  # noqa: E402
from api import post_sys  # noqa: E402
from core import (background_jobs, jobrunner, resource_estimates,  # noqa: E402
                  resource_runtime as rr, sandbox, scheduler_exec)
from core.resource_governor import (AcquireTimeout, ResourceGovernor)  # noqa: E402
from _agent_loop_helpers import make_view  # noqa: E402
import tools_extra2_archive  # noqa: E402

GIB = 1024 ** 3
MIB = 1024 ** 2


def _probe(**over):
    data = {"ram_total": 16 * GIB, "ram_available": 8 * GIB,
            "vram_total": 8 * GIB, "vram_available": 8 * GIB,
            "disk_total": 100 * GIB, "disk_available": 90 * GIB}
    data.update(over)
    return data


def _wait(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _callable_probe(value):
    return value if callable(value) else (lambda data=value: data)


def _model_info(**over):
    base = {"role": "base", "size": 4 * GIB, "ctx": 8192, "parallel": 1,
            "ctk": "f16", "ctv": "f16", "ngl": 32, "layers": 32,
            "vision": False, "mtp": False}
    base.update(over)
    return base


_META = {"layers": 32, "heads": 32, "embd": 4096, "heads_kv": 8,
         "key_len": 128, "value_len": 128}


class ModelEstimatorTest(unittest.TestCase):
    def test_formula_components_context_and_slots(self):
        cpu = resource_estimates.estimate_model_load(_model_info(parallel=1), _META)
        more = resource_estimates.estimate_model_load(
            _model_info(parallel=4, ctx=16384, ctk="q8_0", ctv="q8_0"), _META)
        self.assertTrue(cpu["known"])
        self.assertEqual(cpu["weights_bytes"], 4 * GIB)
        self.assertEqual(cpu["slots"], 1)
        self.assertGreater(more["kv_total_mb"], cpu["kv_total_mb"])
        self.assertGreater(more["vram_bytes"], cpu["vram_bytes"])
        self.assertGreater(more["runtime_ram_mb"], cpu["runtime_ram_mb"],
                           "更多槽位要增加运行时余量")
        gpu_core = (cpu["weights_gpu_mb"] + cpu["kv_gpu_mb"] + cpu["buffer_mb"]
                    + cpu["moe_cache_mb"])
        margin = max(128.0, gpu_core * 0.15)
        self.assertAlmostEqual(cpu["vram_mb"], gpu_core + margin, delta=0.6)
        self.assertAlmostEqual(cpu["ram_mb"], cpu["weights_cpu_mb"] + cpu["kv_cpu_mb"]
                               + cpu["runtime_ram_mb"], delta=0.6)
        self.assertGreaterEqual(cpu["runtime_bytes"],
                                int((cpu["buffer_mb"] + cpu["runtime_ram_mb"]) * MIB))
        self.assertEqual(cpu["disk_bytes"], 0)

    def test_partial_offload_moves_weights_to_ram(self):
        full = resource_estimates.estimate_model_load(
            _model_info(ngl=32, parallel=1), _META)
        none = resource_estimates.estimate_model_load(
            _model_info(ngl=0, parallel=1), _META)
        self.assertLess(none["weights_gpu_mb"], full["weights_gpu_mb"])
        self.assertGreater(none["weights_cpu_mb"], full["weights_cpu_mb"])
        self.assertGreater(none["ram_bytes"], full["ram_bytes"])
        self.assertLess(none["vram_bytes"], full["vram_bytes"])
        self.assertLess(none["gpu_share"], full["gpu_share"])

    def test_unknown_metadata_and_missing_size_are_explicit(self):
        fallback = resource_estimates.estimate_model_load(_model_info(layers=40), {})
        self.assertTrue(fallback["fallback_kv"])
        self.assertGreater(fallback["kv_bytes"], 0)
        unknown = resource_estimates.estimate_model_load({"ctx": 8192}, {})
        self.assertFalse(unknown["known"])
        self.assertEqual(unknown["weights_bytes"], 0)

    def test_auxiliary_weights_are_counted_when_enabled(self):
        base = resource_estimates.estimate_model_load(_model_info(), _META)
        with_aux = resource_estimates.estimate_model_load(
            _model_info(vision=True, mmproj_size=512 * MIB, mtp=True,
                        mtp_size=256 * MIB), _META)
        self.assertEqual(with_aux["weights_bytes"], base["weights_bytes"] + 768 * MIB)
        self.assertGreater(with_aux["vram_bytes"], base["vram_bytes"])


class ModelAdmissionTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)
        self.info = _model_info()
        self.plan = resource_estimates.estimate_model_load(self.info, _META)

    def _governor(self, probe):
        gov = ResourceGovernor(probe=_callable_probe(probe), capacities={"heavy": 1}, model_capacity=1,
                               ram_reserve=0, vram_reserve=0)
        rr.set_governor(gov)
        return gov

    def test_vram_unknown_falls_back_to_ram_conservatively(self):
        gov = self._governor(_probe(vram_available=None, vram_total=None))
        lease = rr.acquire_model_load("base", plan=self.plan, timeout_ms=100)
        self.assertIsNotNone(lease)
        rows = [row for row in gov.snapshot()["leases"] if row["pool"] == "model"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "load:base")
        self.assertEqual(rows[0]["vram_bytes"], 0)
        self.assertEqual(rows[0]["ram_bytes"],
                         self.plan["ram_bytes"] + self.plan["vram_bytes"])
        rr.remember_model_load("base", lease)
        self.assertIn("base", rr.model_load_roles())
        self.assertEqual(rr.release_model_load("base"), 1)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_vram_known_keeps_separate_vram_admission(self):
        gov = self._governor(_probe())
        lease = rr.acquire_model_load("base", plan=self.plan, timeout_ms=100)
        rows = [row for row in gov.snapshot()["leases"] if row["pool"] == "model"]
        self.assertEqual(rows[0]["ram_bytes"], self.plan["ram_bytes"])
        self.assertEqual(rows[0]["vram_bytes"], self.plan["vram_bytes"])
        rr.remember_model_load("base", lease)
        self.assertEqual(rr.model_load_roles(), ["base"])
        self.assertEqual(rr.release_model_load(), 1)

    def test_low_ram_rejects_after_timeout_without_record(self):
        gov = self._governor(_probe(ram_available=8 * MIB, vram_available=None,
                                    vram_total=None))
        with self.assertRaises(AcquireTimeout):
            rr.acquire_model_load("base", plan=self.plan, timeout_ms=40)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)
        self.assertEqual(rr.model_load_roles(), [])

    def test_load_lease_does_not_hold_generation_slot(self):
        gov = self._governor(_probe())
        lease = rr.acquire_model_load("base", plan=self.plan, timeout_ms=100)
        rr.remember_model_load("base", lease)
        slot = gov.acquire("model", key="base", timeout_ms=100)
        self.assertEqual(slot.key, "base")
        gov.release(slot)
        self.assertEqual(rr.release_model_load("base"), 1)


class JobRunnerModelAdmissionTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)

    def _runner(self):
        self.gov = ResourceGovernor(probe=_callable_probe(_probe()), capacities={"background": 2},
                                    model_capacity=1, ram_reserve=0, vram_reserve=0)
        rr.set_governor(self.gov)
        return jobrunner.JobRunner()

    def _patch(self, models):
        values = {"models": {"active": "base"}, "tools": {}}
        return (mock.patch.object(jobrunner, "parse_conf", return_value=values),
                mock.patch.object(jobrunner, "build_models", return_value=models))

    def test_successful_load_keeps_lease_and_releases_on_stop(self):
        info = _model_info()
        runner = self._runner()
        calls = []
        with self._patch({"base": info})[0], self._patch({"base": info})[1]:
            with mock.patch.object(runner, "_exec", side_effect=lambda cmd: calls.append(cmd) or 0):
                runner.start("pool-instance", steps=[["launcher", "-InstanceRole", "base"]])
                deadline = time.time() + 3
                while runner.running and time.time() < deadline:
                    time.sleep(0.01)
        self.assertEqual(runner.code, 0)
        self.assertEqual(len(calls), 1, "准入通过后应执行启动脚本")
        rows = [row for row in self.gov.snapshot()["leases"] if row["pool"] == "model"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "load:base")
        self.assertGreater(rows[0]["ram_bytes"], 0)
        self.assertGreater(rows[0]["vram_bytes"], 0)
        self.assertIn("资源准入通过", "\n".join(runner.snapshot()["output"]))
        runner2 = jobrunner.JobRunner()
        with self._patch({"base": info})[0], self._patch({"base": info})[1]:
            with mock.patch.object(runner2, "_exec", return_value=0):
                runner2.start("pool-instance", steps=[["launcher", "--instance-stop", "9"]],
                              release_roles=["base"])
                deadline = time.time() + 3
                while runner2.running and time.time() < deadline:
                    time.sleep(0.01)
        self.assertEqual(self.gov.snapshot()["summary"]["leases"], 0)

    def test_switch_releases_previous_and_admits_target(self):
        base = _model_info(role="base")
        target = _model_info(role="deepseek", size=2 * GIB)
        runner = self._runner()
        with self._patch({"base": base})[0], self._patch({"base": base})[1]:
            with mock.patch.object(runner, "_exec", return_value=0):
                runner.start("pool-instance", steps=[["launcher", "-InstanceRole", "base"]])
                deadline = time.time() + 3
                while runner.running and time.time() < deadline:
                    time.sleep(0.01)
        self.assertEqual(rr.model_load_roles(), ["base"])
        runner2 = jobrunner.JobRunner()
        with self._patch({"base": base, "deepseek": target})[0], \
                self._patch({"base": base, "deepseek": target})[1], \
                mock.patch.object(jobrunner.JobRunner, "_active_role", return_value="base"):
            with mock.patch.object(runner2, "_exec", return_value=0):
                runner2.start("apply", ["deepseek"], steps=[["launcher", "--restart"]])
                deadline = time.time() + 3
                while runner2.running and time.time() < deadline:
                    time.sleep(0.01)
        self.assertEqual(runner2.code, 0)
        self.assertEqual(rr.model_load_roles(), ["deepseek"])

    def test_admission_failure_does_not_run_script(self):
        info = _model_info()
        runner = jobrunner.JobRunner()
        self.gov = ResourceGovernor(probe=_callable_probe(_probe(ram_available=8 * MIB,
                                                                 vram_available=None,
                                                                 vram_total=None)),
                                    capacities={"background": 2}, model_capacity=1,
                                    ram_reserve=0, vram_reserve=0)
        rr.set_governor(self.gov)
        calls = []
        patches = self._patch({"base": info})
        with patches[0], patches[1], \
                mock.patch.object(rr, "MODEL_LOAD_TIMEOUT_MS", 40), \
                mock.patch.object(runner, "_exec", side_effect=lambda cmd: calls.append(cmd) or 0):
            runner.start("pool-instance", steps=[["launcher", "-InstanceRole", "base"]])
            deadline = time.time() + 3
            while runner.running and time.time() < deadline:
                time.sleep(0.01)
        self.assertEqual(runner.code, -1)
        self.assertEqual(calls, [], "准入未通过不得启动脚本")
        output = "\n".join(runner.snapshot()["output"])
        self.assertIn("模型加载资源准入未通过", output)
        self.assertIn("未启动加载脚本", output)
        self.assertEqual(rr.model_load_roles(), [])
        self.assertEqual(self.gov.snapshot()["summary"]["leases"], 0)


class BackgroundEstimateTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-bg-p0-")
        self.ws = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_command_heuristics_disk_and_config_cap(self):
        section = {"resource_background_ram_mb": "24", "resource_background_ram_max_mb": "100"}
        small = resource_estimates.estimate_background_job("echo hi", section=section)
        heavy = resource_estimates.estimate_background_job(
            "python -m pytest tests", section=section)
        self.assertEqual(small["ram_mb"], 24)
        self.assertGreater(heavy["ram_mb"], small["ram_mb"])
        self.assertEqual(heavy["ram_mb"], 100, "超过配置上限要封顶")
        self.assertEqual(heavy["disk_bytes"],
                         background_jobs.MAX_LOG_BYTES + resource_estimates.LOG_DIR_OVERHEAD_BYTES)
        self.assertTrue(heavy["matched"])
        section2 = {"resource_background_ram_mb": "abc",
                    "resource_background_ram_max_mb": "0"}
        fallback = resource_estimates.background_settings(section2)
        self.assertEqual(fallback["default_ram_mb"], resource_estimates.BACKGROUND_DEFAULT_RAM_MB)
        self.assertEqual(fallback["max_ram_mb"], resource_estimates.BACKGROUND_MAX_RAM_MB)
        self.assertEqual(len(fallback["errors"]), 2)

    def test_background_job_lease_carries_bytes_and_low_ram_waits(self):
        gov = ResourceGovernor(probe=_callable_probe(_probe(ram_available=8 * MIB)),
                               capacities={"background": 1},
                               ram_reserve=0)
        rr.set_governor(gov)
        jobs = background_jobs.BackgroundJobs()
        old_jobs = background_jobs.JOBS
        background_jobs.JOBS = jobs
        self.addCleanup(setattr, background_jobs, "JOBS", old_jobs)
        calls = []
        audit = mock.patch("core.shellguard.audit", return_value={"ok": True})
        audit.start()
        self.addCleanup(audit.stop)
        with mock.patch.object(sandbox, "run_tool",
                               side_effect=lambda *a, **k: calls.append(a) or {"ok": True,
                                                                                "exit_code": 0}):
            started = jobs.start("c1", "echo hi", str(self.ws))
            self.assertTrue(started["ok"], started)
            job = started["job"]
            self.assertTrue(_wait(lambda: any(
                item["request_id"] == rr.background_request_id(job.id)
                for item in gov.snapshot()["waiting"])))
            time.sleep(0.05)
            self.assertEqual(calls, [], "内存不足不得开始执行")
            waiting = [item for item in gov.snapshot()["waiting"]
                       if item["request_id"] == rr.background_request_id(job.id)]
            self.assertEqual(waiting[0]["ram_bytes"],
                             resource_estimates.estimate_background_job("echo hi")["ram_bytes"])
            out = jobs.stop(job.id, "c1", wait_seconds=2.0)
            self.assertEqual(out.get("status"), "cancelled", out)
            self.assertTrue(_wait(lambda: gov.snapshot()["summary"]["waiting"] == 0))
            self.assertEqual(gov.snapshot()["summary"]["leases"], 0)

    def test_background_job_success_holds_computed_bytes(self):
        gov = ResourceGovernor(probe=_callable_probe(_probe()), capacities={"background": 1},
                               ram_reserve=0)
        rr.set_governor(gov)
        jobs = background_jobs.BackgroundJobs()
        old_jobs = background_jobs.JOBS
        background_jobs.JOBS = jobs
        self.addCleanup(setattr, background_jobs, "JOBS", old_jobs)
        audit = mock.patch("core.shellguard.audit", return_value={"ok": True})
        audit.start()
        self.addCleanup(audit.stop)
        observed = {}

        def run_tool(name, args, workspace, level, **kwargs):
            row = [item for item in gov.snapshot()["leases"] if item["pool"] == "background"][0]
            observed.update(row)
            return {"ok": True, "exit_code": 0}

        with mock.patch.object(sandbox, "run_tool", side_effect=run_tool):
            started = jobs.start("c1", "echo hi", str(self.ws))
            job = started["job"]
            self.assertTrue(_wait(lambda: job.status == "exited"))
        plan = resource_estimates.estimate_background_job("echo hi")
        self.assertEqual(observed["ram_bytes"], plan["ram_bytes"])
        self.assertEqual(observed["disk_bytes"], plan["disk_bytes"])
        self.assertTrue(_wait(lambda: gov.snapshot()["summary"]["leases"] == 0))

    def test_scheduler_rejects_when_ram_insufficient(self):
        gov = ResourceGovernor(probe=_callable_probe(_probe(ram_available=8 * MIB)),
                               capacities={"background": 1},
                               ram_reserve=0)
        rr.set_governor(gov)
        old_timeout = rr.OPERATION_TIMEOUT_MS
        rr.OPERATION_TIMEOUT_MS = 60
        self.addCleanup(setattr, rr, "OPERATION_TIMEOUT_MS", old_timeout)
        run_tool = mock.Mock(return_value={"ok": True, "output": "exit=0\n"})
        patches = (
            mock.patch.object(scheduler_exec, "check_shell_policy", return_value=None),
            mock.patch.object(scheduler_exec.shellguard, "audit", return_value={"ok": True}),
            mock.patch.object(scheduler_exec.sandbox, "is_host_tool", return_value=True),
            mock.patch.object(scheduler_exec.sandbox, "run_tool", run_tool),
        )
        with patches[0], patches[1], patches[2], patches[3]:
            code, out, ok = scheduler_exec.run_scheduled_command("echo hi", str(self.ws))
        self.assertEqual((code, ok), (-1, False))
        self.assertIn("资源准入未通过", out)
        run_tool.assert_not_called()
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(gov.snapshot()["summary"]["waiting"], 0)

    def test_scheduler_lease_uses_estimated_bytes(self):
        gov = ResourceGovernor(probe=_callable_probe(_probe()), capacities={"background": 1},
                               ram_reserve=0)
        rr.set_governor(gov)
        observed = {}

        def run_tool(name, args, workspace, level, **kwargs):
            row = [item for item in gov.snapshot()["leases"] if item["pool"] == "background"][0]
            observed.update(row)
            return {"ok": True, "output": "exit=0\n"}

        patches = (
            mock.patch.object(scheduler_exec, "check_shell_policy", return_value=None),
            mock.patch.object(scheduler_exec.shellguard, "audit", return_value={"ok": True}),
            mock.patch.object(scheduler_exec.sandbox, "is_host_tool", return_value=True),
            mock.patch.object(scheduler_exec.sandbox, "run_tool", side_effect=run_tool),
        )
        with patches[0], patches[1], patches[2], patches[3]:
            code, out, ok = scheduler_exec.run_scheduled_command("python -m pytest tests",
                                                                  str(self.ws))
        self.assertEqual((code, ok), (0, True), out)
        plan = resource_estimates.estimate_background_job(
            "python -m pytest tests",
            log_limit_bytes=resource_estimates.SCHEDULER_LOG_CAP_BYTES)
        self.assertEqual(observed["ram_bytes"], plan["ram_bytes"])
        self.assertEqual(observed["disk_bytes"], plan["disk_bytes"])
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)


class ExecutorBytesTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-exec-bytes-")
        self.ws = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _governor(self, probe=None, **kwargs):
        gov = ResourceGovernor(probe=_callable_probe(probe or _probe()), capacities={"heavy": 1},
                               ram_reserve=0, vram_reserve=0, disk_reserve=0, **kwargs)
        rr.set_governor(gov)
        return gov

    def _executor(self, tool, runner, timeout=2000, **over):
        view = make_view(perm="write", effective_perm="write", workspace=str(self.ws),
                         tool_names=(tool,), all_tools=(tool,), tool_limits={tool: 10}, **over)
        return Executor(view, resource_governor=self._gov, resource_timeout_ms=timeout,
                        context_archive_enabled=False, runner=runner)

    def test_office_export_lease_carries_estimated_bytes(self):
        self._gov = self._governor()
        args = {"path": "a.docx", "content": "x" * 20000}
        plan = resource_estimates.estimate_tool_bytes("create_docx", args, str(self.ws), "write")
        seen = {}

        def runner(payload):
            row = [item for item in self._gov.snapshot()["leases"] if item["pool"] == "heavy"][0]
            seen.update(row)
            return {"ok": True, "output": "ok"}

        outcome = self._executor("create_docx", runner).run("create_docx", args)
        self.assertTrue(outcome.ok, outcome.output)
        self.assertGreater(plan["ram_bytes"], 0)
        self.assertGreater(plan["disk_bytes"], 0)
        self.assertEqual(seen["ram_bytes"], plan["ram_bytes"])
        self.assertEqual(seen["disk_bytes"], plan["disk_bytes"])
        self.assertEqual(self._gov.snapshot()["summary"]["leases"], 0)

    def test_pdf_export_estimate_uses_source_size_and_admission(self):
        self._gov = self._governor()
        source = self.ws / "report.md"
        source.write_text("# title\n" + "content " * 2000, encoding="utf-8")
        args = {"source": "report.md", "path": "out.pdf"}
        plan = resource_estimates.estimate_tool_bytes("export_pdf", args, str(self.ws), "write")
        self.assertGreater(plan["ram_bytes"], source.stat().st_size * 4)
        self.assertGreater(plan["disk_bytes"], source.stat().st_size * 2)
        seen = {}

        def runner(payload):
            row = [item for item in self._gov.snapshot()["leases"] if item["pool"] == "heavy"][0]
            seen.update(row)
            return {"ok": True, "output": "ok"}

        outcome = self._executor("export_pdf", runner).run("export_pdf", args)
        self.assertTrue(outcome.ok, outcome.output)
        self.assertEqual(seen["ram_bytes"], plan["ram_bytes"])
        self.assertEqual(seen["disk_bytes"], plan["disk_bytes"])

    def test_disk_insufficient_rejects_archive_before_runner(self):
        self._gov = self._governor(_probe(disk_available=1 * MIB))
        archive = self.ws / "big.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("a.bin", b"x" * 50000)
            zf.writestr("b.bin", b"y" * 50000)
        args = {"action": "extract", "path": "big.zip", "destination": "out"}
        calls = []
        plan = resource_estimates.estimate_tool_bytes("archive", args, str(self.ws), "write")
        self.assertGreater(plan["disk_bytes"], 100000)
        outcome = self._executor(
            "archive", lambda payload: calls.append(payload["name"]) or {"ok": True, "output": "ok"},
            timeout=40).run("archive", args)
        self.assertFalse(outcome.ok)
        self.assertEqual(calls, [], "磁盘不足不得调用 runner")
        self.assertIn("工具未执行", outcome.output)
        self.assertIn("磁盘", outcome.output)
        self.assertIn("MB", outcome.output)
        self.assertEqual(self._gov.snapshot()["summary"]["leases"], 0)

    def test_small_archive_still_completes_with_bytes_admitted(self):
        self._gov = self._governor()
        archive = self.ws / "small.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("dir/a.txt", "hello")
        args = {"action": "extract", "path": "small.zip", "destination": "out"}

        def runner(payload):
            result = tools_extra2_archive._tool_archive(payload["args"], str(self.ws), "write")
            return {"ok": True, "output": result} if isinstance(result, str) else result

        outcome = self._executor("archive", runner).run("archive", args)
        self.assertTrue(outcome.ok, outcome.output)
        self.assertTrue((self.ws / "out" / "dir" / "a.txt").is_file())
        self.assertEqual(self._gov.snapshot()["summary"]["leases"], 0)

    def test_unrelated_tool_requests_zero_bytes(self):
        plan = resource_estimates.estimate_tool_bytes("read_file", {"path": "a.md"},
                                                      str(self.ws), "read")
        self.assertEqual((plan["ram_bytes"], plan["disk_bytes"], plan["vram_bytes"]),
                         (0, 0, 0))


class ResourceConfigApiTest(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)

    def test_split_validates_ranges_and_keeps_other_keys(self):
        updates, rest = rr.split_resource_config_payload({
            "resource_read_pool": "5", "resource_exec_pool": 2,
            "resource_ram_reserve_mb": "", "level": "write", "download_max_mb": 1024,
        })
        self.assertEqual(updates, {"resource_read_pool": "5", "resource_exec_pool": "2",
                                   "resource_ram_reserve_mb": ""})
        self.assertEqual(rest, {"level": "write", "download_max_mb": 1024})
        for payload in ({"resource_read_pool": "65"}, {"resource_read_pool": "-1"},
                        {"resource_read_pool": "abc"}, {"resource_read_pool": True},
                        {"resource_background_ram_mb": "0"},
                        {"resource_unknown": "1"}):
            with self.assertRaises(ValueError, msg=str(payload)):
                rr.split_resource_config_payload(payload)

    def test_tools_config_route_saves_only_resource_keys(self):
        payload = {"resource_read_pool": "5", "resource_ram_reserve_mb": "4096",
                   "resource_background_ram_mb": "40", "level": "write"}
        with mock.patch("core.resource_runtime.reload_config_meta", return_value={}) as reloaded:
            out = self._post_config(payload)
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["payload"]["resource_config"]["saved"],
                         ["resource_background_ram_mb", "resource_ram_reserve_mb",
                          "resource_read_pool"])
        self.assertEqual(out["updates"], [{"tools": {
            "resource_read_pool": "5", "resource_ram_reserve_mb": "4096",
            "resource_background_ram_mb": "40"}}])
        self.assertEqual(out["rest"], [{"level": "write"}])
        self.assertTrue(out["backup"], "写配置前必须备份")
        reloaded.assert_called_once()
        invalid = self._post_config({"resource_read_pool": "65"})
        self.assertEqual(invalid["status"], 400)
        self.assertEqual(invalid["updates"], [])
        self.assertFalse(invalid["backup"])

    def test_reload_meta_shows_saved_raw_but_keeps_running_capacity(self):
        values = {"tools": {"resource_read_pool": "1",
                            "resource_background_ram_mb": "40",
                            "resource_background_ram_max_mb": "600"}}
        with mock.patch("config.parse_conf", return_value=values), \
                mock.patch("core.resource_governor.default_probe", return_value=_probe()):
            rr.reset()
            first = rr.snapshot()
            self.assertEqual(first["pools"]["read"]["capacity"], 1)
            self.assertEqual(first["config"]["keys"]["resource_background_ram_mb"]["effective_mb"], 40)
            values["tools"]["resource_read_pool"] = "5"
            values["tools"]["resource_background_ram_max_mb"] = "800"
            rr.reload_config_meta()
            second = rr.snapshot()
        self.assertEqual(second["config"]["keys"]["resource_read_pool"]["raw"], "5")
        self.assertEqual(second["config"]["keys"]["resource_read_pool"]["effective"], 1)
        self.assertEqual(second["pools"]["read"]["capacity"], 1,
                         "保存后刷新配置快照，不在运行中重建治理器")
        self.assertEqual(second["config"]["keys"]["resource_background_ram_max_mb"]["effective_mb"], 800)
    def _post_config(self, payload):
        class Handler:
            status = None
            body = None

            def _json(self, body, status=200):
                self.body = body
                self.status = status

            def _error(self, message, status=400):
                self.body = {"error": message}
                self.status = status

        class App:
            def __init__(self):
                self.updates = []
                self.rest = []
                self.backup = False
                self.sandbox = SimpleNamespace(status=lambda: {"level": "L2"})

            def backup_conf(self):
                self.backup = True

            def update_conf(self, updates):
                self.updates.append(updates)

            def apply_tool_config(self, rest):
                self.rest.append(dict(rest))
                return {"ok": True}

        h, app = Handler(), App()
        post_sys.post_14_tools_config(h, "/api/tools/config", payload, app)
        return {"status": h.status, "payload": h.body, "updates": app.updates, "rest": app.rest, "backup": app.backup}

if __name__ == "__main__":
    unittest.main()
