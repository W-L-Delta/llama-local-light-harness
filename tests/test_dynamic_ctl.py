# -*- coding: utf-8 -*-
"""ctl 动态来源：无票据拒绝、Executor 免询问标记放行、审计事件。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from core import dynamic_exec  # noqa: E402


class DynamicCtlCase(unittest.TestCase):
    def setUp(self):
        self.workspace = str(ROOT / "tests")
        self.patches = [
            mock.patch.object(ctl, "tools_state", return_value={
                "level": "full", "workspace": self.workspace}),
            mock.patch.object(ctl, "parse_conf", return_value={"tools": {"level": "full"}}),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl, "all_roles", return_value={}),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.sandbox, "is_host_tool", return_value=False),
            mock.patch.object(ctl.shellguard, "audit", return_value={"ok": True}),
            mock.patch.object(ctl.approval, "refuse"),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_dynamic_without_ticket_or_quota_flag_is_refused(self):
        with mock.patch.object(dynamic_exec, "run") as run:
            out = ctl.exec_tool({"name": "custom_a", "args": {}, "level": "full",
                                 "workspace": self.workspace, "conv": "c1"})
        self.assertFalse(out["ok"])
        self.assertTrue(out.get("needs_confirm"))
        run.assert_not_called()

    def test_quota_automatic_allows_dynamic_execution(self):
        with mock.patch.object(dynamic_exec, "run", return_value={
                "ok": True, "tool": "custom_a", "output": "done",
                "meta": {"source": "custom", "audit": {"ok": True}}}) as run:
            out = ctl.exec_tool({"name": "custom_a", "args": {"x": 1}, "level": "full",
                                 "workspace": self.workspace, "conv": "c1",
                                 "quota_automatic": True})
        self.assertTrue(out["ok"], out)
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs["should_stop"], None)


if __name__ == "__main__":
    unittest.main()
