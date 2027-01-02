# -*- coding: utf-8 -*-
"""沙箱引擎执行档案（readonly/workspace）与内存配额参数：传递、审计与 fail-closed。"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import sandbox  # noqa: E402
from core.sandbox import audit as sandbox_audit  # noqa: E402
from core.sandbox.contract import (  # noqa: E402
    ProbeResult,
    RunSpec,
    SandboxConsentRequired,
    SandboxError,
    SandboxUnavailable,
)

ALL = {"fs_isolation": True, "net_isolation": True, "privilege_hardening": True}
FS_ONLY = {"fs_isolation": True, "net_isolation": False, "privilege_hardening": False}
NO_PRIVILEGE = {"fs_isolation": True, "net_isolation": True, "privilege_hardening": False}
NONE = {"fs_isolation": False, "net_isolation": False, "privilege_hardening": False}


def cfg(level, ack=""):
    return {"sandbox": {"level": level, "ack": ack}}


class FakeBackend:
    name = "fake-profiles"

    def __init__(self, features):
        self.features = dict(features)
        self.runs = []

    def probe(self):
        return ProbeResult(backend=self.name, features=dict(self.features), reasons={})

    def run(self, spec):
        self.runs.append(spec)
        return {"ok": True, "tool": spec.tool, "output": "ok"}


class ProfileEngineTests(unittest.TestCase):
    def setUp(self):
        sandbox.reset_probe_cache()
        tmp = Path(tempfile.mkdtemp(prefix="sandbox-profile-audit-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        self.audit_file = tmp / "sandbox.log"
        patcher = mock.patch.object(sandbox_audit, "AUDIT_FILE", self.audit_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        sandbox.reset_probe_cache()

    def events(self):
        if not self.audit_file.exists():
            return []
        return [json.loads(line) for line in
                self.audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_readonly_requires_enabled_sandbox_and_never_falls_back(self):
        backend = FakeBackend(ALL)
        fallback = []
        with self.assertRaises(SandboxUnavailable):
            sandbox.run_tool(
                "run_python", {}, "/tmp/ws", "full",
                fallback=lambda: fallback.append(1) or {"ok": True}, backend=backend,
                values=cfg("off"), profile="readonly", memory_mb=128)
        self.assertEqual(fallback, [])
        self.assertEqual(backend.runs, [])

    def test_readonly_requires_both_fs_and_net_isolation(self):
        for features in (FS_ONLY, NONE):
            with self.subTest(features=features):
                backend = FakeBackend(features)
                fallback = []
                with self.assertRaises(SandboxUnavailable) as ctx:
                    sandbox.run_tool(
                        "run_python", {}, "/tmp/ws", "full",
                        fallback=lambda box=fallback: box.append(1) or {"ok": True},
                        backend=backend, values=cfg("L1"), profile="readonly")
                self.assertIn("只读档案", str(ctx.exception))
                self.assertIn("不会回落", str(ctx.exception))
                self.assertEqual(fallback, [])
                self.assertEqual(backend.runs, [])

    def test_readonly_unsupported_is_audited_as_blocked(self):
        backend = FakeBackend(FS_ONLY)
        with self.assertRaises(SandboxUnavailable):
            sandbox.run_tool("run_python", {}, "/tmp/ws", "full", backend=backend,
                             values=cfg("L1"), profile="readonly", memory_mb=128)
        events = self.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "blocked")
        self.assertEqual(events[0]["reason"], "readonly-unsupported")
        self.assertEqual(events[0]["tool"], "run_python")

    def test_readonly_passes_profile_and_memory_to_backend(self):
        backend = FakeBackend(ALL)
        out = sandbox.run_tool("run_python", {"code": "x"}, "/tmp/ws", "full",
                               backend=backend, values=cfg("L2"),
                               profile="readonly", memory_mb=256)
        self.assertTrue(out["ok"])
        self.assertEqual(len(backend.runs), 1)
        spec = backend.runs[0]
        self.assertEqual(spec.profile, "readonly")
        self.assertEqual(spec.memory_mb, 256)
        self.assertEqual(spec.sandbox_level, "L2")
        events = self.events()
        self.assertEqual(events[-1]["event"], "run")
        self.assertEqual(events[-1]["profile"], "readonly")
        self.assertEqual(events[-1]["memory_mb"], 256)

    def test_default_behavior_remains_workspace_without_memory_limit(self):
        backend = FakeBackend(ALL)
        sandbox.run_tool("read_file", {"path": "a.txt"}, "/tmp/ws", "read",
                         backend=backend, values=cfg("L2"))
        spec = backend.runs[0]
        self.assertEqual(spec.profile, "workspace")
        self.assertEqual(spec.memory_mb, 0)
        events = self.events()
        self.assertEqual(events[-1]["profile"], "workspace")
        self.assertEqual(events[-1]["memory_mb"], 0)

    def test_workspace_profile_can_request_memory_quota(self):
        backend = FakeBackend(ALL)
        sandbox.run_tool("run_python", {"code": "x"}, "/tmp/ws", "full",
                         backend=backend, values=cfg("L2"),
                         profile="workspace", memory_mb=128)
        spec = backend.runs[0]
        self.assertEqual(spec.profile, "workspace")
        self.assertEqual(spec.memory_mb, 128)

    def test_unknown_profile_and_invalid_memory_are_rejected(self):
        backend = FakeBackend(ALL)
        for bad in ("write", "read", "full", "bogus"):
            with self.subTest(profile=bad):
                with self.assertRaises(SandboxError):
                    sandbox.run_tool("run_python", {}, "/tmp/ws", "full", backend=backend,
                                     values=cfg("L2"), profile=bad)
        for bad in (-1, True, "128", 1.5):
            with self.subTest(memory=bad):
                with self.assertRaises(SandboxError):
                    sandbox.run_tool("run_python", {}, "/tmp/ws", "full", backend=backend,
                                     values=cfg("L2"), memory_mb=bad)
        self.assertEqual(backend.runs, [])

    def test_readonly_still_requires_consent_when_requested_level_degrades(self):
        backend = FakeBackend(NO_PRIVILEGE)
        with self.assertRaises(SandboxConsentRequired):
            sandbox.run_tool("run_python", {}, "/tmp/ws", "full", backend=backend,
                             values=cfg("L3"), profile="readonly", memory_mb=128)
        self.assertEqual(backend.runs, [])
        status = sandbox.status(backend=backend, values=cfg("L3"))
        out = sandbox.run_tool("run_python", {}, "/tmp/ws", "full", backend=backend,
                               values=cfg("L3", status["consent_signature"]),
                               profile="readonly", memory_mb=128)
        self.assertTrue(out["ok"])
        spec = backend.runs[0]
        self.assertEqual(spec.profile, "readonly")
        self.assertEqual(spec.sandbox_level, "L2")
        self.assertEqual(spec.memory_mb, 128)

    def test_run_spec_defaults_keep_old_contract(self):
        spec = RunSpec(tool="read_file", args={}, workspace="/tmp/ws",
                       permission="read", sandbox_level="L2")
        self.assertEqual(spec.timeout, 120.0)
        self.assertEqual(spec.profile, "workspace")
        self.assertEqual(spec.memory_mb, 0)


if __name__ == "__main__":
    unittest.main()
