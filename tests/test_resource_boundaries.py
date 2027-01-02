# -*- coding: utf-8 -*-
"""ResourceGovernor 剩余边界：真实 VRAM 探测、跨进程模型加载租约、直接工具门控。"""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from api import get_routes  # noqa: E402
from core import (resource_probe, resource_runtime as rr, resource_shared,  # noqa: E402
                  sandbox, tuner_runner, update_assistant_apply)
from core import resource_governor as governor_module  # noqa: E402
from core.resource_governor import (  # noqa: E402
    AcquireTimeout, AcquireUnavailable, ResourceGovernor, ResourceGovernorError,
    ResourceInfo,
)
import tools  # noqa: E402

GIB = 1024 ** 3
MIB = 1024 ** 2

def _probe(**over):
    data = {"ram_total": 16 * GIB, "ram_available": 8 * GIB,
            "vram_total": 8 * GIB, "vram_available": 8 * GIB,
            "disk_total": 100 * GIB, "disk_available": 90 * GIB}
    data.update(over)
    return data

def _resources(ram_available=8 * GIB, ram_reserve=0,
               vram_available=8 * GIB, vram_reserve=0):
    return {"ram": {"available": ram_available, "reserve": ram_reserve},
            "vram": {"available": vram_available, "reserve": vram_reserve}}
class VramProbeCase(unittest.TestCase):
    def setUp(self):
        resource_probe.clear_vram_cache()
        self.addCleanup(resource_probe.clear_vram_cache)

    def test_parse_nvidia_smi_sums_gpus_and_ignores_bad_rows(self):
        text = ("NVIDIA A, 8192, 2048\n"
                "NVIDIA B, 4096, 5000\n"
                "no commas here\n"
                "broken, not-a-number, 1\n")
        parsed = resource_probe.parse_nvidia_smi(text)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["count"], 2)
        self.assertEqual(parsed["total_bytes"], (8192 + 4096) * MIB)
        self.assertEqual(parsed["used_bytes"], (2048 + 4096) * MIB,
                         "used 超过单卡总量时按总量封顶")
        self.assertEqual(parsed["available_bytes"], 6144 * MIB)
        self.assertEqual(len(parsed["gpus"]), 2)

    def test_probe_vram_parses_caches_and_keeps_source(self):
        calls = []

        def runner(_timeout):
            calls.append(1)
            return "NVIDIA A, 8192, 1024\nNVIDIA B, 8192, 0\n"

        first = resource_probe.probe_vram(runner=runner, timeout=1.0, use_cache=True)
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["source"], "nvidia-smi")
        self.assertEqual(first["total"], 16384 * MIB)
        self.assertEqual(first["available"], 15360 * MIB)
        self.assertFalse(first["cached"])
        second = resource_probe.probe_vram(runner=runner, timeout=1.0, use_cache=True)
        self.assertTrue(second["cached"])
        self.assertEqual(len(calls), 1, "缓存期内不应重复调用 nvidia-smi")
        resource_probe.clear_vram_cache()
        resource_probe.probe_vram(runner=runner, timeout=1.0, use_cache=True)
        self.assertEqual(len(calls), 2)

    def test_probe_vram_timeout_and_missing_binary_degrade(self):
        def timeout_runner(_timeout):
            raise subprocess.TimeoutExpired(["nvidia-smi"], 1)

        timed = resource_probe.probe_vram(runner=timeout_runner, timeout=0.1, use_cache=False)
        self.assertEqual(timed["status"], "timeout")
        self.assertEqual(timed["source"], "nvidia-smi")
        self.assertIsNone(timed["available"])
        self.assertIn("未返回", timed["error"])

        def missing_runner(_timeout):
            raise FileNotFoundError("nvidia-smi")

        missing = resource_probe.probe_vram(runner=missing_runner, timeout=0.1, use_cache=False)
        self.assertEqual(missing["status"], "unavailable")
        self.assertIsNone(missing["total"])
        self.assertIn("找不到 nvidia-smi", missing["error"])

    def test_default_probe_falls_back_when_vram_probe_fails(self):
        failed = {"status": "timeout", "source": "nvidia-smi", "total": None,
                  "available": None, "used": None, "gpus": [], "error": "timed out",
                  "at": time.time(), "cached": False}
        with mock.patch.object(resource_probe, "probe_vram", return_value=failed):
            info = governor_module.default_probe()
        self.assertIsInstance(info, ResourceInfo)
        self.assertIsNone(info.vram_available)
        self.assertEqual(info.vram_source, "nvidia-smi")
        self.assertEqual(info.probe_detail["vram"]["status"], "timeout")
        self.assertIsNotNone(info.ram_available)

    def test_refresh_probe_updates_snapshot_and_status_route_exposes_source(self):
        values = iter([_probe(vram_available=1 * GIB), _probe(vram_available=2 * GIB)])
        gov = ResourceGovernor(probe=lambda: next(values), ram_reserve=0, vram_reserve=0)
        self.addCleanup(gov.close)
        self.assertEqual(gov.snapshot()["resources"]["vram"]["available"], 1 * GIB)
        gov.refresh_probe()
        self.assertEqual(gov.snapshot()["resources"]["vram"]["available"], 2 * GIB)

        info = ResourceInfo(ram_total=16 * GIB, ram_available=8 * GIB,
                            vram_total=8 * GIB, vram_available=8 * GIB,
                            disk_total=100 * GIB, disk_available=90 * GIB,
                            source="windows-stdlib", vram_source="nvidia-smi",
                            probe_detail={"vram": {"status": "ok", "source": "nvidia-smi"}})
        handler = SimpleNamespace()
        handler._json = lambda payload, status=200: setattr(handler, "payload", payload)
        app_like = SimpleNamespace(build_state=lambda: {"models": {}})
        with mock.patch("config.parse_conf", return_value={"tools": {}}), \
                mock.patch("core.resource_governor.default_probe", return_value=info), \
                mock.patch("agent.runs.list_active", return_value=[]), \
                mock.patch("agent.orchestration_store.state_summary",
                           return_value={"schemaVersion": 1, "runs": []}):
            rr.reset()
            get_routes.get_0_state(handler, "/api/state", {}, app_like)
        snapshot = handler.payload["resources"]
        resources = snapshot["resources"]
        self.assertEqual(resources["source"], "windows-stdlib")
        self.assertEqual(resources["vram_source"], "nvidia-smi")
        self.assertEqual(resources["vram"]["source"], "nvidia-smi")
        self.assertEqual(resources["probe"]["vram"]["status"], "ok")
        self.assertEqual(snapshot["config"]["probe"]["vram_source"], "nvidia-smi")
        self.assertEqual(snapshot["config"]["probe"]["probe"]["vram"]["source"], "nvidia-smi")
class SharedModelLoadCase(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-resource-shared-")
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(
            os.environ, {"TLH_RESOURCE_STATE_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(rr.reset)

    def _write_state(self, leases):
        path = resource_shared.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": 1, "leases": leases}), encoding="utf-8")

    def _sleeper(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (proc.kill(), proc.wait(timeout=5)))
        return proc

    def test_acquire_release_and_slot_exclusion(self):
        lease = resource_shared.acquire(
            "base", ram_bytes=1024, resources=_resources(), timeout_ms=200, ttl_seconds=0.2)
        self.assertTrue(lease.lease_id.startswith("ml-"))
        self.assertEqual(len(resource_shared.snapshot()["leases"]), 1)
        with self.assertRaises(AcquireTimeout):
            resource_shared.acquire("base", ram_bytes=1024, resources=_resources(),
                                    timeout_ms=30, ttl_seconds=0.2)
        other = resource_shared.acquire("deepseek", ram_bytes=1024, resources=_resources(),
                                        timeout_ms=200, ttl_seconds=0.2)
        self.assertNotEqual(other.lease_id, lease.lease_id)
        self.assertTrue(resource_shared.release(lease.lease_id))
        again = resource_shared.acquire("base", ram_bytes=1024, resources=_resources(),
                                        timeout_ms=200, ttl_seconds=0.2)
        self.assertTrue(again.lease_id)
        self.assertFalse(resource_shared.release("missing"))

    def test_ttl_and_dead_pid_records_are_reaped(self):
        lease = resource_shared.acquire("base", ram_bytes=1, resources=_resources(),
                                        timeout_ms=100, ttl_seconds=0.05)
        time.sleep(0.08)
        self.assertEqual(resource_shared.snapshot()["leases"], [])
        self.assertFalse(resource_shared.release(lease.lease_id), "过期记录释放应为空操作")
        now = time.time()
        self._write_state([
            {"lease_id": "dead", "role": "dead", "slot": "load", "pid": 999999,
             "ram_bytes": 1, "vram_bytes": 0, "source": "panel", "acquired_at": now,
             "expires_at": 0, "ephemeral": False},
            {"lease_id": "ttl", "role": "ttl", "slot": "load", "pid": os.getpid(),
             "ram_bytes": 1, "vram_bytes": 0, "source": "launcher", "acquired_at": now,
             "expires_at": now - 1, "ephemeral": True},
        ])
        snap = resource_shared.snapshot()
        self.assertEqual(snap["leases"], [])
        self.assertEqual(snap["error"], "")

    def test_other_process_bytes_are_counted_and_unknown_resources_fail_closed(self):
        sleeper = self._sleeper()
        now = time.time()
        self._write_state([{
            "lease_id": "external", "role": "other", "slot": "load", "pid": sleeper.pid,
            "ram_bytes": 8 * GIB, "vram_bytes": 0, "source": "launcher",
            "acquired_at": now, "expires_at": 0, "ephemeral": False,
        }])
        with self.assertRaises(AcquireTimeout):
            resource_shared.acquire(
                "base", ram_bytes=1024, resources=_resources(ram_available=8 * GIB),
                timeout_ms=30, ttl_seconds=1)
        with self.assertRaises(AcquireUnavailable) as ctx:
            resource_shared.acquire(
                "unknown", ram_bytes=1,
                resources={"ram": {"available": None, "reserve": 0},
                           "vram": {"available": None, "reserve": 0}},
                timeout_ms=30, ttl_seconds=1)
        self.assertEqual(ctx.exception.code, "admission_unavailable")

    def test_corrupt_state_fails_closed_and_is_visible_in_snapshot(self):
        path = resource_shared.state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ResourceGovernorError) as ctx:
            resource_shared.acquire("base", ram_bytes=1, resources=_resources(), timeout_ms=30)
        self.assertEqual(ctx.exception.code, "shared_state_unavailable")
        snap = resource_shared.snapshot()
        self.assertEqual(snap["leases"], [])
        self.assertIn("损坏", snap["error"])

    def test_runtime_acquire_model_load_registers_shared_slot_and_releases(self):
        gov = ResourceGovernor(probe=lambda: _probe(), capacities={"read": 1},
                               ram_reserve=0, vram_reserve=0)
        rr.set_governor(gov)
        plan = {"known": True, "ram_bytes": 1024, "vram_bytes": 512, "role": "base"}
        lease = rr.acquire_model_load("base", plan=plan, timeout_ms=300)
        self.assertIsNotNone(lease)
        records = resource_shared.snapshot()["leases"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["role"], "base")
        self.assertEqual(records[0]["slot"], "load")
        self.assertEqual(records[0]["source"], "panel")
        self.assertEqual(records[0]["ram_bytes"], 1024)
        rr.remember_model_load("base", lease)
        self.assertEqual(rr.model_load_roles(), ["base"])
        self.assertEqual(rr.release_model_load("base"), 1)
        self.assertEqual(resource_shared.snapshot()["leases"], [])

        tune = rr.acquire_model_load("base", plan=plan, timeout_ms=300, slot="tune",
                                     source="panel")
        self.assertIsNotNone(tune)
        rows = gov.snapshot()["leases"]
        self.assertEqual([row["key"] for row in rows if row["pool"] == "model"], ["tune:base"])
        self.assertEqual(resource_shared.snapshot()["leases"][0]["slot"], "tune")
        tune.release()
        self.assertEqual(resource_shared.snapshot()["leases"], [])

    def test_runtime_model_load_is_blocked_by_live_external_record(self):
        gov = ResourceGovernor(probe=lambda: _probe(), capacities={"read": 1},
                               ram_reserve=0, vram_reserve=0)
        rr.set_governor(gov)
        sleeper = self._sleeper()
        now = time.time()
        self._write_state([{
            "lease_id": "external", "role": "other", "slot": "load", "pid": sleeper.pid,
            "ram_bytes": 8 * GIB, "vram_bytes": 0, "source": "launcher",
            "acquired_at": now, "expires_at": 0, "ephemeral": False,
        }])
        plan = {"known": True, "ram_bytes": 1024, "vram_bytes": 0, "role": "base"}
        with self.assertRaises(AcquireTimeout):
            rr.acquire_model_load("base", plan=plan, timeout_ms=40)
        self.assertEqual(gov.snapshot()["summary"]["leases"], 0)
        self.assertEqual(len(resource_shared.snapshot()["leases"]), 1)

    def test_cli_acquire_release_roundtrip_and_failure_json(self):
        gov = ResourceGovernor(probe=lambda: _probe(), capacities={"read": 1},
                               ram_reserve=0, vram_reserve=0)
        rr.set_governor(gov)
        import resource_lease_cli as cli

        plan = {"known": True, "ram_bytes": 1024, "vram_bytes": 0, "role": "base"}
        with mock.patch("config.parse_conf", return_value={"tools": {}}), \
                mock.patch("models.build_models", return_value={"base": {"role": "base"}}), \
                mock.patch.object(rr, "model_load_plan", return_value=plan):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["acquire", "--role", "base", "--timeout-ms", "300",
                                 "--ttl-seconds", "5"])
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["role"], "base")
            self.assertEqual(payload["ram_bytes"], 1024)
            self.assertEqual(payload["origin"], "launcher")
            lease_id = payload["lease_id"]
            self.assertEqual(len(resource_shared.snapshot()["leases"]), 1)
            for row in gov.snapshot()["leases"]:
                if row["pool"] == "model":
                    gov.release(row["lease_id"])  # 真实 CLI 是独立进程，退出即丢进程内租约

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["release", "--lease-id", lease_id])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())["released"], 1)
            self.assertEqual(resource_shared.snapshot()["leases"], [])

            held = gov.acquire("model", key="load:base", request_id="held-cli")
            try:
                with mock.patch("config.parse_conf", return_value={"tools": {}}):
                    out = io.StringIO()
                    err = io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        code = cli.main(["acquire", "--role", "base", "--timeout-ms", "30"])
                self.assertEqual(code, 3)
                failed = json.loads(out.getvalue())
                self.assertFalse(failed["ok"])
                self.assertTrue(failed["code"])
            finally:
                gov.release(held)
class DirectToolGateCase(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self.addCleanup(rr.reset)
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-direct-gate-")
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        patcher = mock.patch.object(rr, "DIRECT_TOOL_TIMEOUT_MS", 150)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _governor(self, capacities):
        gov = ResourceGovernor(probe=lambda: _probe(), capacities=capacities,
                               ram_reserve=0, vram_reserve=0)
        rr.set_governor(gov)
        return gov

    def test_direct_tools_run_is_denied_when_pool_full_and_runs_after_release(self):
        gov = self._governor({"read": 1})
        held = gov.acquire("read", request_id="hold-read")
        calls = []

        def spy(args, workspace, level, web_ok, **kwargs):
            calls.append((workspace, level))
            return {"ok": True, "tool": "list_dir", "output": "spy"}

        with mock.patch.dict(tools.HANDLERS, {"list_dir": spy}):
            denied = tools.run("list_dir", {"path": "."}, "read", str(self.ws))
            self.assertFalse(denied["ok"])
            self.assertIn("资源准入未通过", denied["error"])
            self.assertEqual(calls, [], "资源不足时直接调用不得落到 handler")
            gov.release(held)
            allowed = tools.run("list_dir", {"path": "."}, "read", str(self.ws))
        self.assertTrue(allowed["ok"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(gov.snapshot()["pools"]["read"]["used"], 0)

    def test_tools_run_inside_background_lease_does_not_double_gate(self):
        gov = self._governor({"background": 1, "read": 1, "exec": 1})
        calls = []

        def spy(args, workspace, level, web_ok):
            calls.append(1)
            return {"ok": True, "tool": "list_dir", "output": "spy"}

        with mock.patch.dict(tools.HANDLERS, {"list_dir": spy}):
            with rr.background_lease("job-1"):
                result = tools.run("list_dir", {"path": "."}, "read", str(self.ws))
        self.assertTrue(result["ok"])
        self.assertEqual(len(calls), 1)
        snapshot = gov.snapshot()
        self.assertEqual(snapshot["pools"]["read"]["used"], 0)
        self.assertEqual(snapshot["pools"]["background"]["used"], 0)

    def test_direct_sandbox_entry_is_gated_before_fallback(self):
        gov = self._governor({"exec": 1, "heavy": 1})
        held = gov.acquire("exec", request_id="hold-exec")
        calls = []

        def fallback():
            calls.append(1)
            return {"ok": True, "tool": "run_command", "output": "spy"}

        values = {"sandbox": {"level": "off"}}
        with self.assertRaises(sandbox.SandboxError) as ctx:
            sandbox.run_tool("run_command", {"command": "echo hi"}, str(self.ws),
                             "full", fallback=fallback, values=values)
        self.assertIn("资源准入未通过", str(ctx.exception))
        self.assertEqual(calls, [])
        gov.release(held)
        result = sandbox.run_tool("run_command", {"command": "echo hi"}, str(self.ws),
                                  "full", fallback=fallback, values=values)
        self.assertTrue(result["ok"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(gov.snapshot()["pools"]["exec"]["used"], 0)
class _FakeLease:
    def __init__(self):
        self.released = False

    def release(self):
        self.released = True
        return True
class TunerAdmissionCase(unittest.TestCase):
    def _info(self, **over):
        base = {"role": "base", "path": "", "ctx": 4096, "parallel": 1,
                "ngl": 1, "layers": 1}
        base.update(over)
        return base

    def test_tuning_run_acquires_tune_lease_before_search_and_releases(self):
        tuner = tuner_runner.Tuner()
        handle = _FakeLease()
        seen = {}

        class DummySession:
            build = ""

            def measure(self, params):
                return {"ok": False, "error": "unused"}

        def fake_search(*args, **kwargs):
            seen["released_during_search"] = handle.released
            return {"ok": False, "error": "stop"}

        with mock.patch.object(tuner_runner, "parse_conf",
                               return_value={"models": {"active": "base"}}), \
                mock.patch.object(tuner_runner, "build_models",
                                  return_value={"base": self._info()}), \
                mock.patch.object(tuner_runner, "gguf_meta", return_value={"layers": 1}), \
                mock.patch.object(tuner_runner, "hardware_snapshot", return_value={}), \
                mock.patch.object(tuner_runner, "layer_count", return_value=1), \
                mock.patch.object(tuner_runner, "server_info", return_value={"path": ""}), \
                mock.patch.object(tuner_runner, "probe_specs", return_value=[]), \
                mock.patch.object(tuner_runner, "_gate_context", return_value={
                    "avail": 0, "base": {}, "headroom_mb": 0, "ubatch_max": 0,
                    "fits": lambda *a, **k: True}), \
                mock.patch.object(tuner_runner, "_ProbeSession", return_value=DummySession()), \
                mock.patch.object(tuner_runner, "run_search", side_effect=fake_search), \
                mock.patch.object(tuner_runner, "keepalive_state",
                                  return_value={"enabled": False}), \
                mock.patch.object(tuner_runner.resource_runtime, "acquire_model_load",
                                  return_value=handle) as acquire, \
                mock.patch.object(tuner, "_log"), \
                mock.patch.object(tuner, "_stop_running", return_value=[]), \
                mock.patch.object(tuner, "_restore_running") as restore:
            tuner._run("base", {"minutes": 1, "max_candidates": 1, "duel_rounds": 1,
                                "threshold_pct": 0, "ram_reserve_gb": 3,
                                "stop_service": True})
        self.assertFalse(seen["released_during_search"], "搜索期间必须持有租约")
        self.assertTrue(handle.released, "精调结束必须释放租约")
        acquire.assert_called_once()
        self.assertEqual(acquire.call_args.kwargs.get("slot"), "tune")
        self.assertEqual(acquire.call_args.args[0], "base")
        restore.assert_called_once()

    def test_tuning_admission_failure_fails_run_without_leaking_lease(self):
        tuner = tuner_runner.Tuner()
        class DummySession:
            build = ""

            def measure(self, params):
                return {"ok": False, "error": "unused"}

        with mock.patch.object(tuner_runner, "parse_conf",
                               return_value={"models": {"active": "base"}}), \
                mock.patch.object(tuner_runner, "build_models",
                                  return_value={"base": self._info()}), \
                mock.patch.object(tuner_runner, "gguf_meta", return_value={"layers": 1}), \
                mock.patch.object(tuner_runner, "hardware_snapshot", return_value={}), \
                mock.patch.object(tuner_runner, "layer_count", return_value=1), \
                mock.patch.object(tuner_runner, "server_info", return_value={"path": ""}), \
                mock.patch.object(tuner_runner, "probe_specs", return_value=[]), \
                mock.patch.object(tuner_runner, "_gate_context", return_value={
                    "avail": 0, "base": {}, "headroom_mb": 0, "ubatch_max": 0,
                    "fits": lambda *a, **k: True}), \
                mock.patch.object(tuner_runner, "_ProbeSession", return_value=DummySession()), \
                mock.patch.object(tuner_runner, "run_search") as search, \
                mock.patch.object(tuner_runner, "keepalive_state",
                                  return_value={"enabled": False}), \
                mock.patch.object(tuner_runner.resource_runtime, "acquire_model_load",
                                  side_effect=AcquireTimeout("busy")) as acquire, \
                mock.patch.object(tuner, "_log"), \
                mock.patch.object(tuner, "_stop_running", return_value=[]), \
                mock.patch.object(tuner, "_restore_running") as restore:
            tuner._run("base", {"minutes": 1, "max_candidates": 1, "duel_rounds": 1,
                                "threshold_pct": 0, "ram_reserve_gb": 3,
                                "stop_service": True})
        search.assert_not_called()
        acquire.assert_called_once()
        restore.assert_called_once()
        self.assertEqual(tuner.snapshot()["phase"], "失败")
        self.assertIn("模型加载资源准入未通过", tuner.snapshot()["error"])

    def test_restore_is_fail_closed_when_admission_blocked_and_remembers_on_success(self):
        tuner = tuner_runner.Tuner()
        with mock.patch.object(tuner_runner.resource_runtime, "acquire_model_load",
                               side_effect=AcquireTimeout("busy")) as acquire, \
                mock.patch.object(tuner_runner.resource_runtime,
                                  "remember_model_load") as remember, \
                mock.patch.object(tuner, "_run_cmd") as run_cmd:
            tuner._restore_running([("single", "")], {"models": {"active": "base"}},
                                   fallback_role="base")
        run_cmd.assert_not_called()
        remember.assert_not_called()
        acquire.assert_called_once()
        self.assertEqual(acquire.call_args.kwargs.get("owner"), "continuation")

        handle = _FakeLease()
        with mock.patch.object(tuner_runner.resource_runtime, "acquire_model_load",
                               return_value=handle), \
                mock.patch.object(tuner_runner.resource_runtime,
                                  "remember_model_load") as remember, \
                mock.patch.object(tuner, "_run_cmd") as run_cmd, \
                mock.patch.object(tuner, "_log"):
            tuner._restore_running([("single", "")], {"models": {"active": "base"}},
                                   fallback_role="base")
        run_cmd.assert_called_once()
        remember.assert_called_once_with("base", handle)
class UpdateRestartPreflightCase(unittest.TestCase):
    @staticmethod
    def _load_apply():
        path = ROOT / "scripts" / "apply-tlh-update.py"
        spec = importlib.util.spec_from_file_location("tlh_apply_resource_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_restart_outcome_blocks_when_model_load_in_progress(self):
        module = self._load_apply()
        check = {"blocked": True, "leases": [{"lease_id": "ml-1"}], "error": ""}
        with mock.patch.object(module, "restart_blocked_by_model_load", return_value=check), \
                mock.patch.object(module, "_start_restart") as start:
            outcome = module._restart_outcome(
                {"restart": {"command": ["tlh.exe"], "cwd": "/tmp"}}, enabled=True)
        start.assert_not_called()
        self.assertEqual(outcome["status"], "blocked")
        self.assertFalse(outcome["attempted"])
        self.assertTrue(outcome["manualRequired"])
        self.assertEqual(outcome["modelLoad"][0]["lease_id"], "ml-1")

    def test_restart_outcome_reports_shared_state_warning(self):
        module = self._load_apply()
        check = {"blocked": False, "leases": [], "error": "state broken"}
        with mock.patch.object(module, "restart_blocked_by_model_load", return_value=check), \
                mock.patch.object(module, "_start_restart", return_value=4242):
            outcome = module._restart_outcome(
                {"restart": {"command": ["tlh.exe"], "cwd": "/tmp"}}, enabled=True)
        self.assertTrue(outcome["started"])
        self.assertEqual(outcome["pid"], 4242)
        self.assertEqual(outcome["modelLoadWarning"], "state broken")

    def test_wait_quiet_observes_shared_lease_until_released(self):
        tmp = tempfile.TemporaryDirectory(prefix="tlh-update-preflight-")
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"TLH_RESOURCE_STATE_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        lease = resource_shared.acquire("base", ram_bytes=1, resources=_resources(),
                                        timeout_ms=200, ttl_seconds=5)
        blocked = update_assistant_apply.restart_blocked_by_model_load(timeout=0.05)
        self.assertTrue(blocked["blocked"])
        self.assertEqual(len(blocked["leases"]), 1)
        resource_shared.release(lease.lease_id)
        clear = update_assistant_apply.restart_blocked_by_model_load(timeout=0.05)
        self.assertFalse(clear["blocked"])
        self.assertEqual(clear["leases"], [])
class LauncherGateSurfaceCase(unittest.TestCase):
    def test_windows_and_posix_launchers_call_shared_model_lease_before_start(self):
        ps1 = (ROOT / "scripts" / "start-llama.ps1").read_text(encoding="utf-8-sig")
        common_ps1 = (ROOT / "scripts" / "start-llama-common.ps1").read_text(
            encoding="utf-8-sig")
        common_sh = (ROOT / "scripts" / "start-llama-common.sh").read_text(encoding="utf-8")
        self.assertIn("Request-ModelLoadLease -Role $role", ps1)
        self.assertIn("Release-ModelLoadLease -LeaseId $modelLeaseId", ps1)
        self.assertLess(ps1.index("Request-ModelLoadLease -Role $role"),
                        ps1.index("$proc = Start-Process -FilePath $exePath"))
        self.assertIn("function Request-ModelLoadLease", common_ps1)
        self.assertIn("resource_lease_cli.py", common_ps1)
        self.assertIn("acquire_model_load_lease", common_sh)
        self.assertIn("release_model_load_lease", common_sh)
        self.assertIn("resource_lease_cli.py", common_sh)
        do_start = common_sh[common_sh.index("do_start() {"):common_sh.index("do_foreground() {")]
        self.assertLess(do_start.index('acquire_model_load_lease "$ROLE_NAME"'),
                        do_start.index('nohup "$server"'))
        self.assertIn('release_model_load_lease "$model_lease_id"', do_start)
        do_foreground = common_sh[common_sh.index("do_foreground() {")
                                  :common_sh.index("do_stop() {")]
        self.assertIn('acquire_model_load_lease "$ROLE_NAME"', do_foreground)

    def test_cli_helper_script_is_present_next_to_panel(self):
        helper = ROOT / "panel" / "resource_lease_cli.py"
        self.assertTrue(helper.is_file())
        self.assertIn("def main", helper.read_text(encoding="utf-8"))

if __name__ == "__main__":
    unittest.main()
