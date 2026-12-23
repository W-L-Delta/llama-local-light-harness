# -*- coding: utf-8 -*-
"""沙箱 core：请求/实际级别、降级、风险确认、回落边界（用 fake adapter）。"""
import copy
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
    HOST_TOOLS, ProbeResult, RunSpec, SandboxConsentRequired, SandboxError,
)

ALL = {"fs_isolation": True, "net_isolation": True, "privilege_hardening": True}
FS_ONLY = {"fs_isolation": True, "net_isolation": False, "privilege_hardening": False}
NONE = {"fs_isolation": False, "net_isolation": False, "privilege_hardening": False}


def cfg(level="off", ack=""):
    return {"sandbox": {"level": level, "ack": ack}}


class FakeBackend:
    name = "fake"

    def __init__(self, features, result=None, error=None):
        self.features = dict(features)
        self.result = result or {"ok": True, "tool": "fake", "output": "ran"}
        self.error = error
        self.probes = 0
        self.runs = []

    def probe(self):
        self.probes += 1
        return ProbeResult(backend=self.name, features=self.features,
                           reasons={k: "missing " + k for k, v in self.features.items() if not v})

    def run(self, spec: RunSpec):
        self.runs.append(spec)
        if self.error:
            raise self.error
        return self.result


class LevelTest(unittest.TestCase):
    def setUp(self):
        sandbox.reset_probe_cache()

    def tearDown(self):
        sandbox.reset_probe_cache()

    def test_all_features_full_level_not_degraded(self):
        b = FakeBackend(ALL)
        st = sandbox.status(backend=b, values=cfg("L3"))
        self.assertEqual(st["requested"], "L3")
        self.assertEqual(st["effective"], "L3")
        self.assertEqual(st["supported"], "L3")
        self.assertFalse(st["degraded"])
        self.assertFalse(st["consent_required"])
        self.assertEqual(st["missing"], [])

    def test_missing_hardening_degrades_l3_to_l2(self):
        b = FakeBackend({"fs_isolation": True, "net_isolation": True,
                         "privilege_hardening": False})
        st = sandbox.status(backend=b, values=cfg("L3"))
        self.assertEqual(st["effective"], "L2")
        self.assertTrue(st["degraded"])
        self.assertEqual(st["missing"], ["privilege_hardening"])
        self.assertTrue(st["consent_required"])

    def test_missing_network_degrades_l3_to_l1(self):
        b = FakeBackend({"fs_isolation": True, "net_isolation": False,
                         "privilege_hardening": False})
        st = sandbox.status(backend=b, values=cfg("L3"))
        self.assertEqual(st["effective"], "L1")
        self.assertEqual(set(st["missing"]), {"net_isolation", "privilege_hardening"})

    def test_requested_lower_level_does_not_auto_upgrade(self):
        b = FakeBackend(ALL)
        st = sandbox.status(backend=b, values=cfg("L2"))
        self.assertEqual(st["effective"], "L2")
        self.assertFalse(st["degraded"])

    def test_no_features_requested_l1_effective_l0(self):
        b = FakeBackend(NONE)
        st = sandbox.status(backend=b, values=cfg("L1"))
        self.assertEqual(st["supported"], "L0")
        self.assertEqual(st["effective"], "L0")
        self.assertTrue(st["degraded"])
        self.assertTrue(st["consent_required"])

    def test_off_shows_highest_supported_but_not_enabled(self):
        b = FakeBackend(ALL)
        st = sandbox.status(backend=b, values=cfg("off"))
        self.assertFalse(st["enabled"])
        self.assertEqual(st["requested"], "off")
        self.assertEqual(st["effective"], "off")
        self.assertEqual(st["supported"], "L3")
        self.assertFalse(st["consent_required"])

    def test_unknown_config_level_falls_back_to_default_l2(self):
        b = FakeBackend(ALL)
        st = sandbox.status(backend=b, values=cfg("L9"))
        self.assertEqual(st["requested"], "L2")
        self.assertEqual(st["requested"], sandbox.DEFAULT_LEVEL)
        self.assertTrue(st["enabled"])
        self.assertEqual(st["effective"], "L2")
        self.assertFalse(st["degraded"])
        self.assertFalse(st["consent_required"])

    def test_host_tools_set(self):
        self.assertTrue({"read_file", "list_dir", "glob", "grep", "write_file", "edit_file",
                         "apply_patch", "delete_file", "move_file", "run_command",
                         "run_python"} <= HOST_TOOLS)
        self.assertNotIn("web_search", HOST_TOOLS)
        self.assertNotIn("web_fetch", HOST_TOOLS)
        self.assertNotIn("todo_write", HOST_TOOLS)
        self.assertNotIn("ask_user", HOST_TOOLS)
        self.assertTrue(sandbox.is_host_tool("read_file"))
        self.assertFalse(sandbox.is_host_tool("web_search"))


class RequestedLevelTest(unittest.TestCase):
    """请求档位：缺段/缺键/留空/未知按 DEFAULT_LEVEL；显式关闭词才 OFF。"""

    def setUp(self):
        sandbox.reset_probe_cache()

    def tearDown(self):
        sandbox.reset_probe_cache()

    def test_default_constants_are_l2(self):
        self.assertEqual(sandbox.DEFAULT_LEVEL, "L2")
        self.assertEqual(sandbox.DEFAULT_REQUESTED, "L2")
        self.assertEqual(sandbox.DEFAULT_REQUESTED, sandbox.DEFAULT_LEVEL)
        self.assertEqual(sandbox.engine.DEFAULT_LEVEL, "L2")

    def test_missing_sandbox_section_defaults_to_l2(self):
        b = FakeBackend(ALL)
        st = sandbox.status(backend=b, values={})
        self.assertEqual(st["requested"], "L2")
        self.assertTrue(st["enabled"])
        self.assertEqual(st["effective"], "L2")
        self.assertFalse(st["degraded"])
        self.assertFalse(st["consent_required"])

    def test_missing_level_key_defaults_to_l2(self):
        for values in ({"sandbox": {"ack": ""}}, {"sandbox": {}}, {"other": {"level": "off"}}):
            with self.subTest(values=values):
                st = sandbox.status(backend=FakeBackend(ALL), values=values)
                self.assertEqual(st["requested"], "L2")
                self.assertTrue(st["enabled"])

    def test_non_mapping_sandbox_section_defaults_to_l2(self):
        st = sandbox.status(backend=FakeBackend(ALL), values={"sandbox": "off"})
        self.assertEqual(st["requested"], "L2")
        self.assertTrue(st["enabled"])

    def test_blank_or_unknown_level_defaults_to_l2(self):
        for raw in ("", "   ", "\t\n", None, "L9", "bogus", "high"):
            with self.subTest(raw=raw):
                st = sandbox.status(backend=FakeBackend(ALL), values={"sandbox": {"level": raw}})
                self.assertEqual(st["requested"], "L2")
                self.assertTrue(st["enabled"])
                self.assertEqual(st["effective"], "L2")

    def test_explicit_off_aliases_disable_sandbox(self):
        for raw in ("off", "OFF", " off ", "0", "false", "False", "disabled", "none",
                    "l0", "未隔离", 0, False):
            with self.subTest(raw=raw):
                self.assertEqual(sandbox.engine._normalize_requested(raw), "off")
                st = sandbox.status(backend=FakeBackend(ALL), values=cfg(raw))
                self.assertEqual(st["requested"], "off")
                self.assertFalse(st["enabled"])
                self.assertEqual(st["effective"], "off")
                self.assertFalse(st["consent_required"])
                self.assertEqual(st["supported"], "L3")

    def test_levels_and_aliases(self):
        expected = {
            "L1": "L1", "l1": "L1", "1": "L1", "file": "L1", "文件": "L1",
            "L2": "L2", "l2": "L2", "2": "L2", "net": "L2", "网络": "L2",
            "L3": "L3", "l3": "L3", "3": "L3", "strict": "L3", "严格": "L3",
        }
        for raw, want in expected.items():
            with self.subTest(raw=raw):
                self.assertEqual(sandbox.engine.requested_from_values(cfg(raw)), want)
                st = sandbox.status(backend=FakeBackend(ALL), values=cfg(raw))
                self.assertEqual(st["requested"], want)
                self.assertTrue(st["enabled"])

    def test_normalize_requested_keeps_explicit_api_semantics(self):
        self.assertEqual(sandbox.engine._normalize_requested(""), "off")
        self.assertEqual(sandbox.engine._normalize_requested("   "), "off")
        self.assertEqual(sandbox.engine._normalize_requested(None), "off")
        self.assertEqual(sandbox.engine._normalize_requested("off"), "off")
        self.assertIsNone(sandbox.engine._normalize_requested("L9"))
        self.assertIsNone(sandbox.engine._normalize_requested("bogus"))


class RunToolTest(unittest.TestCase):
    def setUp(self):
        sandbox.reset_probe_cache()
        tmp = Path(tempfile.mkdtemp(prefix="sandbox-audit-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        self.audit_file = tmp / "sandbox.log"
        p = mock.patch.object(sandbox_audit, "AUDIT_FILE", self.audit_file)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        sandbox.reset_probe_cache()

    def test_off_runs_fallback_without_probing(self):
        b = FakeBackend(ALL)
        b.probe = mock.Mock(side_effect=AssertionError("off 不应探测"))
        calls = []
        out = sandbox.run_tool("read_file", {}, "/tmp/ws", "read", fallback=lambda: calls.append(1) or {"ok": True},
                               backend=b, values=cfg("off"))
        self.assertTrue(out["ok"])
        self.assertEqual(calls, [1])

    def test_default_values_runs_backend_at_l2(self):
        b = FakeBackend(ALL)
        out = sandbox.run_tool(
            "read_file", {}, "/tmp/ws", "read",
            fallback=lambda: {"ok": False, "wrong": True}, backend=b, values={})
        self.assertTrue(out["ok"])
        self.assertEqual(len(b.runs), 1)
        self.assertEqual(b.runs[0].sandbox_level, "L2")
        events = [json.loads(x) for x in
                  self.audit_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["event"] for e in events], ["run"])
        self.assertEqual(events[0]["requested"], "L2")
        self.assertEqual(events[0]["effective"], "L2")

    def test_missing_sandbox_section_blocks_at_default_l2_without_consent(self):
        b = FakeBackend(FS_ONLY)
        fallback = []
        with self.assertRaises(SandboxConsentRequired) as cm:
            sandbox.run_tool("read_file", {}, "/tmp/ws", "read",
                             fallback=lambda: fallback.append(1), backend=b,
                             values={"sandbox": {}})
        self.assertEqual(cm.exception.status["requested"], "L2")
        self.assertEqual(cm.exception.status["effective"], "L1")
        self.assertEqual(cm.exception.status["missing"], ["net_isolation"])
        self.assertTrue(cm.exception.status["consent_required"])
        self.assertEqual(fallback, [])
        self.assertEqual(b.runs, [])

    def test_degraded_without_consent_blocks_without_fallback(self):
        b = FakeBackend(FS_ONLY)
        fallback = []
        with self.assertRaises(SandboxConsentRequired) as cm:
            sandbox.run_tool("read_file", {}, "/tmp/ws", "read", fallback=lambda: fallback.append(1),
                             backend=b, values=cfg("L3"))
        self.assertIn("L1", cm.exception.status["effective"] if "effective" in cm.exception.status else
                      str(cm.exception.status.get("effective")))
        self.assertEqual(fallback, [])
        self.assertEqual(b.runs, [])

    def test_accepted_degradation_runs_backend_at_effective_level(self):
        b = FakeBackend(FS_ONLY)
        st = sandbox.status(backend=b, values=cfg("L3"))
        out = sandbox.run_tool(
            "write_file", {"path": "a.txt"}, "/tmp/ws", "write",
            fallback=lambda: {"ok": False, "wrong": True},
            backend=b, values=cfg("L3", st["consent_signature"]))
        self.assertTrue(out["ok"])
        self.assertEqual(len(b.runs), 1)
        spec = b.runs[0]
        self.assertEqual(spec.sandbox_level, "L1")
        self.assertEqual(spec.permission, "write")
        self.assertEqual(spec.tool, "write_file")

    def test_accepted_effective_l0_uses_fallback_not_backend(self):
        b = FakeBackend(NONE)
        st = sandbox.status(backend=b, values=cfg("L1"))
        calls = []
        out = sandbox.run_tool(
            "read_file", {}, "/tmp/ws", "read",
            fallback=lambda: calls.append(1) or {"ok": True, "fallback": True},
            backend=b, values=cfg("L1", st["consent_signature"]))
        self.assertTrue(out.get("fallback"))
        self.assertEqual(calls, [1])
        self.assertEqual(b.runs, [])

    def test_consent_signature_changes_when_capability_changes(self):
        b1 = FakeBackend(ALL)
        b1.name = "fake-a"
        st1 = sandbox.status(backend=b1, values=cfg("L3"))
        self.assertFalse(st1["degraded"])
        b2 = FakeBackend(FS_ONLY)
        b2.name = "fake-b"
        st2 = sandbox.status(backend=b2, values=cfg("L3"))
        self.assertTrue(st2["degraded"])
        self.assertNotEqual(st2["consent_signature"], "")

    def test_backend_failure_is_fail_closed(self):
        b = FakeBackend(ALL, error=RuntimeError("boom"))
        fallback = []
        with self.assertRaises(SandboxError):
            sandbox.run_tool("read_file", {}, "/tmp/ws", "read",
                             fallback=lambda: fallback.append(1) or {"ok": True},
                             backend=b, values=cfg("L2"))
        self.assertEqual(fallback, [])

    def test_blocked_and_run_are_audited(self):
        b = FakeBackend(FS_ONLY)
        with self.assertRaises(SandboxConsentRequired):
            sandbox.run_tool("read_file", {}, "/tmp/ws", "read", backend=b, values=cfg("L3"))
        st = sandbox.status(backend=b, values=cfg("L3"))
        sandbox.run_tool("read_file", {}, "/tmp/ws", "read", backend=b,
                         values=cfg("L3", st["consent_signature"]))
        events = [json.loads(x) for x in
                  self.audit_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["event"] for e in events], ["blocked", "run"])
        self.assertEqual(events[0]["effective"], "L1")
        self.assertEqual(events[0]["requested"], "L3")
        self.assertEqual(events[1]["tool"], "read_file")

    def test_fallback_is_audited(self):
        b = FakeBackend(NONE)
        st = sandbox.status(backend=b, values=cfg("L1"))
        sandbox.run_tool("read_file", {}, "/tmp/ws", "read", fallback=lambda: {"ok": True},
                         backend=b, values=cfg("L1", st["consent_signature"]))
        events = [json.loads(x) for x in
                  self.audit_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["event"] for e in events], ["fallback"])
        self.assertEqual(events[0]["reason"], "no-isolation")

    def test_non_host_tool_rejected(self):
        with self.assertRaises(SandboxError):
            sandbox.run_tool("web_search", {}, "/tmp/ws", "read", backend=FakeBackend(ALL),
                             values=cfg("L2"))


class ConfigTest(unittest.TestCase):
    def setUp(self):
        sandbox.reset_probe_cache()
        self.state = cfg("off", "old-ack")
        tmp = Path(tempfile.mkdtemp(prefix="sandbox-audit-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        self.audit_file = tmp / "sandbox.log"
        self.patches = [
            mock.patch("config.parse_conf", side_effect=lambda: copy.deepcopy(self.state)),
            mock.patch("config.update_conf", side_effect=self._update),
            mock.patch.object(sandbox_audit, "AUDIT_FILE", self.audit_file),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        sandbox.reset_probe_cache()

    def _update(self, updates):
        for section, values in updates.items():
            self.state.setdefault(section, {}).update(values)

    def test_set_level_normalizes_and_clears_ack(self):
        b = FakeBackend(ALL)
        with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
            st = sandbox.set_requested_level("l2")
        self.assertEqual(st["requested"], "L2")
        self.assertEqual(self.state["sandbox"]["level"], "L2")
        self.assertEqual(self.state["sandbox"]["ack"], "")

    def test_set_invalid_level_rejected(self):
        with self.assertRaises(ValueError):
            sandbox.set_requested_level("L9")

    def test_set_level_off_aliases_explicitly_disable(self):
        b = FakeBackend(ALL)
        for raw in ("off", "OFF", "", "   ", "0", "false", "disabled", "none", "l0", "未隔离"):
            with self.subTest(raw=raw):
                self.state = cfg("L3", "old-ack")
                with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
                    st = sandbox.set_requested_level(raw)
                self.assertEqual(st["requested"], "off")
                self.assertFalse(st["enabled"])
                self.assertEqual(st["effective"], "off")
                self.assertEqual(self.state["sandbox"]["level"], "off")
                self.assertEqual(self.state["sandbox"]["ack"], "")

    def test_status_without_values_uses_config_default_l2(self):
        self.state = {}
        b = FakeBackend(ALL)
        st = sandbox.status(backend=b)
        self.assertEqual(st["requested"], "L2")
        self.assertTrue(st["enabled"])
        self.assertEqual(st["effective"], "L2")
        self.assertFalse(st["degraded"])
        self.assertEqual(sandbox.engine.requested_from_values(None), "L2")

    def test_requested_from_values_none_reads_parse_conf(self):
        self.state = {"sandbox": {"level": "off"}}
        self.assertEqual(sandbox.engine.requested_from_values(None), "off")
        self.state = {}
        self.assertEqual(sandbox.engine.requested_from_values(None), "L2")

    def test_accept_downgrade_with_missing_config_defaults_to_l2(self):
        self.state = {}
        b = FakeBackend(FS_ONLY)
        with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
            before = sandbox.status(backend=b)
            self.assertEqual(before["requested"], "L2")
            self.assertTrue(before["enabled"])
            self.assertEqual(before["effective"], "L1")
            self.assertTrue(before["degraded"])
            self.assertTrue(before["consent_required"])
            self.assertEqual(before["missing"], ["net_isolation"])
            st = sandbox.accept_downgrade()
        self.assertEqual(st["requested"], "L2")
        self.assertEqual(st["effective"], "L1")
        self.assertTrue(st["degraded"])
        self.assertFalse(st["consent_required"])
        self.assertTrue(st["consent_signature"])
        self.assertEqual(self.state["sandbox"]["ack"], st["consent_signature"])
        events = [json.loads(x) for x in
                  self.audit_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["event"] for e in events], ["risk-accepted"])
        self.assertEqual(events[0]["requested"], "L2")
        self.assertEqual(events[0]["effective"], "L1")

    def test_accept_with_default_l2_and_full_backend_does_not_write_ack(self):
        self.state = {}
        b = FakeBackend(ALL)
        with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
            st = sandbox.accept_downgrade()
        self.assertEqual(st["requested"], "L2")
        self.assertEqual(st["effective"], "L2")
        self.assertFalse(st["degraded"])
        self.assertFalse(st["consent_required"])
        self.assertEqual(self.state.get("sandbox", {}).get("ack", ""), "")

    def test_default_l2_accepted_l0_explicitly_falls_back(self):
        self.state = {}
        b = FakeBackend(NONE)
        calls = []
        with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
            st = sandbox.accept_downgrade()
            out = sandbox.run_tool(
                "read_file", {}, "/tmp/ws", "read",
                fallback=lambda: calls.append(1) or {"ok": True, "fallback": True})
        self.assertEqual(st["requested"], "L2")
        self.assertEqual(st["effective"], "L0")
        self.assertTrue(st["degraded"])
        self.assertFalse(st["consent_required"])
        self.assertEqual(st["missing"], ["fs_isolation", "net_isolation"])
        self.assertTrue(out.get("fallback"))
        self.assertEqual(calls, [1])
        self.assertEqual(b.runs, [])
        events = [json.loads(x) for x in
                  self.audit_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["event"] for e in events], ["risk-accepted", "fallback"])
        self.assertEqual(events[0]["requested"], "L2")
        self.assertEqual(events[1]["requested"], "L2")
        self.assertEqual(events[1]["reason"], "no-isolation")

    def test_accept_downgrade_writes_current_signature(self):
        self.state = cfg("L3", "")
        b = FakeBackend(FS_ONLY)
        with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
            st = sandbox.accept_downgrade()
        self.assertFalse(st["consent_required"])
        self.assertEqual(self.state["sandbox"]["ack"], st["consent_signature"])
        self.assertEqual(st["effective"], "L1")

    def test_accept_without_degradation_does_not_write_ack(self):
        self.state = cfg("L1", "old-ack")
        b = FakeBackend(ALL)
        with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
            st = sandbox.accept_downgrade()
        self.assertFalse(st["degraded"])
        self.assertEqual(self.state["sandbox"]["ack"], "old-ack")

    def test_audit_records_level_and_risk_accept(self):
        self.state = cfg("L3", "")
        b = FakeBackend(FS_ONLY)
        with mock.patch.object(sandbox.engine, "get_backend", return_value=b):
            sandbox.set_requested_level("L3")
            sandbox.accept_downgrade()
        events = [json.loads(x) for x in
                  self.audit_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["event"] for e in events], ["level-set", "risk-accepted"])
        self.assertEqual(events[0]["level"], "L3")
        self.assertEqual(events[1]["effective"], "L1")
        self.assertEqual(events[1]["missing"], ["net_isolation", "privilege_hardening"])


if __name__ == "__main__":
    unittest.main()
