# -*- coding: utf-8 -*-
"""自定义工具安全边界：manifest 默认档案/内存配额、执行结果传递与跨进程存储锁。"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PANEL = str(ROOT / "panel")
sys.path.insert(0, PANEL)

from core import custom_tools_exec as ex  # noqa: E402
from core import dynamic_exec as de  # noqa: E402
from core import sandbox, source_runtime as sr  # noqa: E402
from core.custom_tools import CustomToolStore  # noqa: E402
from core.custom_tools_io import LOCK_FILE_NAME  # noqa: E402
from core.custom_tools_manifest import validate_manifest  # noqa: E402
from core.custom_tools_policy import (  # noqa: E402
    DEFAULT_MEMORY_MB,
    MAX_MEMORY_MB,
    MIN_MEMORY_MB,
)
from core.custom_tools_schema import CustomToolError, public_record  # noqa: E402


def base_manifest(**overrides):
    data = {
        "schema": 1,
        "name": "custom_probe",
        "description": "测试工具",
        "params": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
        },
    }
    data.update(overrides)
    return data


class ManifestProfileTests(unittest.TestCase):
    def test_default_profile_is_readonly_unless_writes_are_declared(self):
        plain = validate_manifest(base_manifest())
        self.assertEqual(plain["sandbox_profile"], "readonly")
        self.assertEqual(plain["memory_mb"], DEFAULT_MEMORY_MB)
        writing = validate_manifest(base_manifest(
            writes={"params": ["path"], "snapshot": False}))
        self.assertEqual(writing["sandbox_profile"], "workspace")
        snapshot = validate_manifest(base_manifest(
            writes={"params": [], "snapshot": True}))
        self.assertEqual(snapshot["sandbox_profile"], "workspace")

    def test_explicit_profile_and_contradictions(self):
        explicit_ro = validate_manifest(base_manifest(sandbox_profile="readonly"))
        self.assertEqual(explicit_ro["sandbox_profile"], "readonly")
        explicit_rw = validate_manifest(base_manifest(sandbox_profile="workspace"))
        self.assertEqual(explicit_rw["sandbox_profile"], "workspace")
        with self.assertRaises(CustomToolError) as ctx:
            validate_manifest(base_manifest(
                sandbox_profile="readonly", writes={"params": ["path"], "snapshot": False}))
        self.assertEqual(ctx.exception.code, "invalid_manifest")
        self.assertEqual(ctx.exception.field, "sandbox_profile")
        for bad in ("full", "read", "", 1, True):
            with self.subTest(bad=bad):
                with self.assertRaises(CustomToolError) as ctx:
                    validate_manifest(base_manifest(sandbox_profile=bad))
                self.assertEqual(ctx.exception.field, "sandbox_profile")

    def test_memory_quota_is_bounded_integer(self):
        for good in (MIN_MEMORY_MB, DEFAULT_MEMORY_MB, MAX_MEMORY_MB):
            with self.subTest(good=good):
                self.assertEqual(validate_manifest(base_manifest(memory_mb=good))["memory_mb"], good)
        for bad in (MIN_MEMORY_MB - 1, MAX_MEMORY_MB + 1, True, "256", 1.5, None):
            with self.subTest(bad=bad):
                with self.assertRaises(CustomToolError) as ctx:
                    validate_manifest(base_manifest(memory_mb=bad))
                self.assertEqual(ctx.exception.code, "invalid_manifest")
                self.assertEqual(ctx.exception.field, "memory_mb")

    def test_public_record_exposes_profile_and_memory(self):
        record = public_record(validate_manifest(base_manifest()))
        self.assertEqual(record["sandbox_profile"], "readonly")
        self.assertEqual(record["memory_mb"], DEFAULT_MEMORY_MB)
        self.assertEqual(record["permission"], "full")
        self.assertEqual(record["kind"], "exec")
        older = public_record({"name": "custom_x", "writes": {"params": ["p"]}})
        self.assertEqual(older["sandbox_profile"], "workspace")


class StoreProfileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ct-hard-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "custom-tools"
        self.store = CustomToolStore(root=self.root)
        self.params = {"type": "object", "properties": {"path": {"type": "string"}}}

    def test_create_persists_safe_default_and_update_respects_profile(self):
        created = self.store.create(
            {"name": "ro", "description": "只读", "params": self.params}, "print('x')\n")
        self.assertEqual(created["sandbox_profile"], "readonly")
        self.assertEqual(created["memory_mb"], DEFAULT_MEMORY_MB)
        manifest = json.loads((self.root / "ro" / "tool.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["sandbox_profile"], "readonly")
        self.assertEqual(manifest["memory_mb"], DEFAULT_MEMORY_MB)
        updated = self.store.update("ro", {"memory_mb": 1024, "sandbox_profile": "workspace"})
        self.assertEqual(updated["sandbox_profile"], "workspace")
        self.assertEqual(updated["memory_mb"], 1024)
        self.assertEqual(updated["version"], 2)
        with self.assertRaises(CustomToolError) as ctx:
            self.store.update("ro", {"sandbox_profile": "readonly",
                                     "writes": {"params": ["path"], "snapshot": False}})
        self.assertEqual(ctx.exception.code, "invalid_manifest")
        self.assertEqual(ctx.exception.field, "sandbox_profile")
        self.assertEqual(self.store.load("ro")["version"], 2)
        created_writer = self.store.create(
            {"name": "writer", "description": "写", "params": self.params,
             "writes": {"params": ["path"], "snapshot": False}}, "print('x')\n")
        self.assertEqual(created_writer["sandbox_profile"], "workspace")

    def test_legacy_manifest_without_field_stays_compatible(self):
        target = self.root / "legacy"
        target.mkdir(parents=True)
        manifest = base_manifest(
            name="custom_legacy", writes={"params": ["path"], "snapshot": False})
        (target / "tool.json").write_text(json.dumps(manifest), encoding="utf-8")
        (target / "tool.py").write_text("print('x')\n", encoding="utf-8")
        record = self.store.load("legacy")
        self.assertEqual(record["sandbox_profile"], "workspace")
        self.assertEqual(record["memory_mb"], DEFAULT_MEMORY_MB)


def _outer(stdout="ok", stderr="", exit_code=0, timed_out=False):
    return {"ok": True, "tool": "run_python", "output": ex.MARKER + json.dumps({
        "runner_ok": True, "stdout": stdout, "stderr": stderr, "exit_code": exit_code,
        "timed_out": timed_out, "truncated": {"stdout": False, "stderr": False},
        "elapsed_ms": 1,
    }, ensure_ascii=True)}


class ExecutionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ct-bound-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.workspace = self.base / "ws"
        self.workspace.mkdir()
        self.store = CustomToolStore(root=self.base / "tools")

    def _run(self, name, args=None):
        return ex.run_custom_tool(name, args or {}, str(self.workspace), store=self.store)

    def test_readonly_and_workspace_profiles_reach_sandbox(self):
        self.store.create({"name": "ro", "description": "r", "memory_mb": 256}, "print('x')\n")
        self.store.create({"name": "rw", "description": "w",
                           "params": {"type": "object",
                                      "properties": {"path": {"type": "string"}}},
                           "writes": {"params": ["path"], "snapshot": False}}, "print('x')\n")
        calls = []

        def fake(name, args, workspace, permission, **kwargs):
            calls.append({"name": name, "permission": permission, "kwargs": dict(kwargs)})
            return _outer(stdout="ok")

        with mock.patch.object(ex.sandbox, "run_tool", side_effect=fake):
            ro = self._run("ro")
            rw = self._run("rw")
        self.assertTrue(ro["ok"], ro)
        self.assertTrue(rw["ok"], rw)
        self.assertEqual(calls[0]["kwargs"]["profile"], "readonly")
        self.assertEqual(calls[0]["kwargs"]["memory_mb"], 256)
        self.assertEqual(calls[1]["kwargs"]["profile"], "workspace")
        self.assertEqual(calls[1]["kwargs"]["memory_mb"], DEFAULT_MEMORY_MB)
        self.assertEqual(ro["sandbox_profile"], "readonly")
        self.assertEqual(ro["isolation"]["filesystem"], "read_only")
        self.assertEqual(ro["isolation"]["network"], "denied")
        self.assertEqual(ro["isolation"]["memory_mb"], 256)
        self.assertTrue(ro["isolation"]["memory_enforced"])
        self.assertEqual(ro["audit"]["sandbox_profile"], "readonly")
        self.assertEqual(ro["audit"]["memory_mb"], 256)
        self.assertEqual(rw["sandbox_profile"], "workspace")
        self.assertEqual(rw["isolation"]["filesystem"], "workspace_write")
        self.assertEqual(rw["isolation"]["network"], "sandbox_policy")

    def test_readonly_unsupported_fails_closed_without_isolation_claim(self):
        self.store.create({"name": "ro", "description": "r"}, "print('x')\n")
        with mock.patch.object(ex.sandbox, "run_tool",
                               side_effect=sandbox.SandboxUnavailable("平台不支持只读")):
            result = self._run("ro")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "sandbox_unavailable")
        self.assertNotIn("isolation", result)
        self.assertEqual(result["stdout"], "")
        self.assertEqual(result["audit"]["sandbox_profile"], "readonly")
        self.assertIn("不会在面板进程执行", result["error"])

    def test_dynamic_facade_reports_profile_without_claiming_readonly_tool(self):
        fake = {"ok": True, "tool": "custom_ro", "stdout": "done", "stderr": "",
                "exit_code": 0, "elapsed_ms": 5, "truncated": False, "audit": {"x": 1},
                "sandbox_profile": "readonly", "memory_mb": 256,
                "isolation": {"profile": "readonly", "filesystem": "read_only",
                              "network": "denied", "memory_mb": 256,
                              "memory_enforced": True},
                "artifacts": [], "changed": False}
        with mock.patch.object(sr, "custom_store", return_value=object()), \
                mock.patch("core.custom_tools_exec.run_custom_tool", return_value=fake):
            out = de.run("custom_ro", {}, "ws", "full")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["meta"]["sandbox_profile"], "readonly")
        self.assertEqual(out["meta"]["isolation"]["filesystem"], "read_only")
        self.assertTrue(out["meta"]["mutating"])


class CrossProcessLockTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ct-lock-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "custom-tools"
        self.store = CustomToolStore(root=self.root)
        self.store.create({"name": "racy", "description": "初始"}, "print('x')\n")
        self.child_dir = self.base / "children"
        self.child_dir.mkdir()

    def _script(self, name, body):
        path = self.child_dir / name
        lines = [
            "import json, os, sys, time",
            f"sys.path.insert(0, {PANEL!r})",
            "from core.custom_tools import CustomToolStore",
            f"ROOT = {str(self.root)!r}",
            body,
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def _holder(self):
        return self._script("holder.py", "\n".join([
            "store = CustomToolStore(ROOT)",
            "with store._lock:",
            "    print('LOCKED', flush=True)",
            "    time.sleep(30)",
        ]))

    def _updater(self):
        return self._script("updater.py", "\n".join([
            "store = CustomToolStore(ROOT, lock_timeout=30)",
            "count = int(sys.argv[1]); label = sys.argv[2]",
            "for index in range(count):",
            "    store.update('racy', {'description': f'{label}-{index}'})",
            "print('DONE', flush=True)",
        ]))

    def test_lock_file_is_hidden_from_scan_and_records_owner(self):
        lock_path = self.root / LOCK_FILE_NAME
        self.assertTrue(lock_path.is_file())
        info = json.loads(lock_path.read_text(encoding="utf-8"))
        self.assertEqual(info["pid"], os.getpid())
        self.assertTrue(info["acquired"])
        scan = self.store.scan()
        self.assertEqual(scan["counts"]["total"], 1)
        self.assertEqual([item["name"] for item in scan["tools"]], ["custom_racy"])

    def test_waits_for_timeout_then_recovers_after_process_exit(self):
        proc = subprocess.Popen([sys.executable, str(self._holder())],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace")
        self.addCleanup(self._kill, proc)
        line = proc.stdout.readline().strip()
        self.assertEqual(line, "LOCKED", proc.stderr.read() if line != "LOCKED" else "")
        manifest_path = self.root / "racy" / "tool.json"
        before = manifest_path.read_text(encoding="utf-8")
        short = CustomToolStore(root=self.root, lock_timeout=0.4)
        started = time.monotonic()
        with self.assertRaises(CustomToolError) as ctx:
            short.update("racy", {"description": "被阻塞"})
        self.assertEqual(ctx.exception.code, "tool_locked")
        self.assertEqual(ctx.exception.field, "path")
        self.assertIn("另一个进程", str(ctx.exception))
        self.assertGreaterEqual(time.monotonic() - started, 0.35)
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), before)
        self._kill(proc)
        recovered = short.update("racy", {"description": "退出后恢复"})
        self.assertEqual(recovered["version"], 2)
        self.assertEqual(recovered["description"], "退出后恢复")

    def test_exception_releases_lock_for_other_process(self):
        with self.assertRaises(RuntimeError):
            with self.store._lock:
                raise RuntimeError("boom")
        done = subprocess.run(
            [sys.executable, str(self._updater()), "1", "after-error"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.store.load("racy")["version"], 2)

    def test_stale_unlocked_lock_file_does_not_block(self):
        lock_path = self.root / LOCK_FILE_NAME
        lock_path.write_text(json.dumps({"pid": 999999, "acquired": "stale"}),
                             encoding="utf-8")
        updated = self.store.update("racy", {"description": "覆盖陈旧锁文件"})
        self.assertEqual(updated["version"], 2)
        info = json.loads(lock_path.read_text(encoding="utf-8"))
        self.assertEqual(info["pid"], os.getpid())

    def test_two_processes_serialize_updates_without_lost_versions(self):
        script = self._updater()
        procs = [
            subprocess.Popen([sys.executable, str(script), "5", label],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             encoding="utf-8", errors="replace")
            for label in ("p1", "p2")
        ]
        self.addCleanup(lambda: [self._kill(proc) for proc in procs])
        for proc in procs:
            out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
            self.assertIn("DONE", out)
        final = self.store.load("racy")
        self.assertEqual(final["version"], 11)
        self.assertTrue(final["description"].startswith(("p1-", "p2-")))

    @staticmethod
    def _kill(proc):
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        for stream in (proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass


if __name__ == "__main__":
    unittest.main()
