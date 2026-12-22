# -*- coding: utf-8 -*-
"""ctl.exec_tool 接线：host tools 进 core 沙箱，web/todo 不进去；权限/审批层不改。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from core.sandbox import SandboxConsentRequired  # noqa: E402


class SandboxExecToolRoutingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sandbox-route-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.local_calls = []
        self.sandbox_calls = []
        self.sandbox_result = {"ok": True, "tool": "read_file", "output": "via-sandbox"}
        self.patches = [
            mock.patch.object(ctl, "tools_state",
                              return_value={"level": "full", "workspace": str(self.tmp)}),
            mock.patch.object(ctl, "parse_conf", return_value={"sandbox": {"level": "L2"}}),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.approval, "check",
                              return_value={"needs_confirm": False}),
            mock.patch.object(ctl.sandbox, "run_tool", side_effect=self._sandbox_run),
            mock.patch.object(ctl.local_tools, "run",
                              side_effect=lambda name, args, level, ws, web_ok=None:
                              self.local_calls.append((name, args, level, ws))
                              or {"ok": True, "tool": name, "output": "via-local"}),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _sandbox_run(self, name, args, workspace, permission, **kwargs):
        self.sandbox_calls.append((name, args, workspace, permission, kwargs))
        return self.sandbox_result

    def _payload(self, **kw):
        return {"name": "read_file", "args": {"path": "x.txt"}, "level": "read",
                "workspace": str(self.tmp), "conv": "c1", **kw}

    def test_host_tool_routes_through_sandbox(self):
        r = ctl.exec_tool(self._payload())
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(self.local_calls, [])
        self.assertEqual(len(self.sandbox_calls), 1)
        name, args, ws, permission, kwargs = self.sandbox_calls[0]
        self.assertEqual((name, permission, ws),
                         ("read_file", "read", str(Path(self.tmp).resolve())))
        self.assertIn("fallback", kwargs)
        self.assertEqual(kwargs["values"], {"sandbox": {"level": "L2"}})

    def test_consent_required_blocks_without_fallback(self):
        def refuse(*a, **k):
            raise SandboxConsentRequired("降级未确认", {"requested": "L3", "effective": "L2"})
        with mock.patch.object(ctl.sandbox, "run_tool", side_effect=refuse):
            r = ctl.exec_tool(self._payload())
        self.assertFalse(r.get("ok"), r)
        self.assertIn("harness 功能（全局）", r.get("hint", ""))
        self.assertEqual(self.local_calls, [])

    def test_sandbox_error_blocks_without_fallback(self):
        with mock.patch.object(ctl.sandbox, "run_tool",
                               side_effect=ctl.sandbox.SandboxError("worker failed")):
            r = ctl.exec_tool(self._payload())
        self.assertFalse(r.get("ok"), r)
        self.assertIn("不会绕过沙箱", r.get("hint", ""))
        self.assertEqual(self.local_calls, [])

    def test_web_tool_stays_local(self):
        r = ctl.exec_tool(self._payload(name="web_search", args={"query": "x"}))
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(self.sandbox_calls, [])
        self.assertEqual(len(self.local_calls), 1)
        self.assertEqual(self.local_calls[0][0], "web_search")


if __name__ == "__main__":
    unittest.main()
