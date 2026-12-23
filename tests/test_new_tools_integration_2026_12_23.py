# -*- coding: utf-8 -*-
"""新工具（2026-12-23 批次）集成守卫：schedule add 强制审批、ctl 自动快照→undo、run_tests 注入、通知 API。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import tools  # noqa: E402
from core import approval, checkpoints, notifications  # noqa: E402
from tools_catalog import TOOL_KIND, TOOLS  # noqa: E402


class ScheduleAddMustConfirmTest(unittest.TestCase):
    def _check(self, args, ask="never", rec=None):
        rec = rec or {"grants": [], "asked": []}
        with mock.patch.object(approval, "_ask_mode", return_value=ask), \
                mock.patch.object(approval, "_conv_rec", return_value=rec):
            return approval.check("c1", "schedule", args, "full", "", "D:/ws")

    def test_add_requires_confirm_even_with_never_or_grant(self):
        args = {"action": "add", "command": "echo fixed", "interval_sec": 60}
        v = self._check(args, ask="never")
        self.assertTrue(v["needs_confirm"], v)
        self.assertIn("固定命令", v["reason"])
        self.assertTrue(self._check(args, ask="never", rec={"grants": ["schedule"], "asked": []})["needs_confirm"])

    def test_non_add_actions_follow_normal_policy(self):
        for action in ("list", "remove", "pause", "resume"):
            v = self._check({"action": action, "id": "x"}, ask="never")
            self.assertFalse(v["needs_confirm"], (action, v))


class CtlSnapshotHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="newtool-ctl-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.note = self.tmp / "note.txt"
        self.note.write_text("old content", encoding="utf-8")
        self.cp_dir = self.tmp / "_cp"

    def test_write_file_snapshot_then_undo_restores(self):
        def fake_run(name, args, level, ws, web_ok=None):
            p = Path(ws) / args["path"]
            p.write_text(args["content"], encoding="utf-8")
            return {"ok": True, "tool": name, "output": "written"}

        patches = [
            mock.patch.object(ctl, "tools_state", return_value={"level": "full", "workspace": str(self.tmp)}),
            mock.patch.object(ctl, "parse_conf", return_value={"sandbox": {"level": "off"}}),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.approval, "check", return_value={"needs_confirm": False}),
            mock.patch.object(ctl.local_tools, "run", side_effect=fake_run),
            mock.patch.object(checkpoints, "checkpoints_dir", return_value=self.cp_dir),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        r = ctl.exec_tool({"name": "write_file", "args": {"path": "note.txt", "content": "new content"},
                           "level": "full", "workspace": str(self.tmp), "conv": "c1"})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "new content")
        snaps = checkpoints.list_checkpoints(str(self.tmp), "c1")
        self.assertEqual(len(snaps), 1, snaps)
        cid = snaps[0]["id"]
        # 其它会话看不到
        self.assertEqual(checkpoints.list_checkpoints(str(self.tmp), "c2"), [])
        # undo：只还原快照里的已有文件（直接调 handler，避开本测试对 local_tools.run 的 mock）
        from tools_checkpoint import _tool_undo
        out = _tool_undo({"checkpoint_id": cid, "_conv": "c1"}, str(self.tmp), "write")
        self.assertIsInstance(out, str, out)
        self.assertIn("恢复 1 个文件", out)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "old content")

    def test_new_file_write_creates_no_snapshot_and_undo_does_not_delete(self):
        def fake_run(name, args, level, ws, web_ok=None):
            (Path(ws) / args["path"]).write_text(args["content"], encoding="utf-8")
            return {"ok": True, "tool": name, "output": "written"}

        patches = [
            mock.patch.object(ctl, "tools_state", return_value={"level": "full", "workspace": str(self.tmp)}),
            mock.patch.object(ctl, "parse_conf", return_value={"sandbox": {"level": "off"}}),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.approval, "check", return_value={"needs_confirm": False}),
            mock.patch.object(ctl.local_tools, "run", side_effect=fake_run),
            mock.patch.object(checkpoints, "checkpoints_dir", return_value=self.cp_dir),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        r = ctl.exec_tool({"name": "write_file", "args": {"path": "brand-new.txt", "content": "created"},
                           "level": "full", "workspace": str(self.tmp), "conv": "c1"})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(checkpoints.list_checkpoints(str(self.tmp), "c1"), [])
        self.assertEqual((self.tmp / "brand-new.txt").read_text(encoding="utf-8"), "created")


class CtlRunTestsInjectionTest(unittest.TestCase):
    def test_run_tests_auto_detected_command_injected_for_worker(self):
        tmp = Path(tempfile.mkdtemp(prefix="newtool-rt-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        (tmp / "tests").mkdir()
        (tmp / "tests" / "test_a.py").write_text("import unittest\n", encoding="utf-8")
        seen = {}

        def fake_sandbox(name, args, ws, permission, **kw):
            seen["name"] = name
            seen["args"] = dict(args)
            seen["permission"] = permission
            return {"ok": True, "tool": name, "output": '{"ok": true, "exit_code": 0}'}

        with mock.patch.object(ctl, "tools_state", return_value={"level": "full", "workspace": str(tmp)}), \
                mock.patch.object(ctl, "parse_conf", return_value={"sandbox": {"level": "L2"}}), \
                mock.patch.object(ctl, "web_cfg", return_value={}), \
                mock.patch.object(ctl, "log", lambda *a, **k: None), \
                mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None), \
                mock.patch.object(ctl.approval, "check", return_value={"needs_confirm": False}), \
                mock.patch.object(ctl.sandbox, "run_tool", side_effect=fake_sandbox):
            r = ctl.exec_tool({"name": "run_tests", "args": {"cwd": "tests"}, "level": "full",
                               "workspace": str(tmp), "conv": "c1"})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(seen["name"], "run_tests")
        self.assertEqual(seen["permission"], "full")
        self.assertIn("-m unittest discover", seen["args"].get("_resolved_command", ""))
        self.assertEqual(seen["args"].get("_framework"), "unittest")
        self.assertEqual(seen["args"].get("_conv"), "c1")


class NotificationsRouteTest(unittest.TestCase):
    def test_get_notifications_returns_pending_items(self):
        from api.get_routes import get_notifications

        class H:
            def __init__(self):
                self.body = None

            def _json(self, obj):
                self.body = obj
                return obj

        h = H()
        with mock.patch.object(notifications, "pop_pending", return_value=[{"id": "n1", "message": "完成"}]) as pop:
            out = get_notifications(h, "/api/notifications", {"conv": ["c1"]}, None)
        pop.assert_called_once_with("c1")
        self.assertEqual(out, {"ok": True, "items": [{"id": "n1", "message": "完成"}]})
        out2 = get_notifications(h, "/api/notifications", {}, None)
        self.assertEqual(out2, {"ok": True, "items": []})


class SchedulerExecTest(unittest.TestCase):
    def test_sandboxed_runner_uses_audit_and_parses_exit(self):
        from core import scheduler_exec
        result = {"ok": True, "tool": "run_command", "output": "exit=0\nhello\n"}
        with mock.patch.object(scheduler_exec.shellguard, "audit", return_value={"ok": True}) as audit, \
                mock.patch.object(scheduler_exec.sandbox, "is_host_tool", return_value=True), \
                mock.patch.object(scheduler_exec.sandbox, "run_tool", return_value=result) as run:
            code, out, ok = scheduler_exec.run_scheduled_command("echo hello", "D:/ws")
        self.assertEqual((code, ok), (0, True))
        self.assertIn("hello", out)
        self.assertEqual(run.call_args.args[0], "run_command")
        events = [c.args[0].get("event") for c in audit.call_args_list]
        self.assertEqual(events[0], "schedule-start")
        self.assertIn("schedule-run", events)

    def test_sandbox_failure_does_not_fall_back_to_host_shell(self):
        from core import scheduler_exec
        with mock.patch.object(scheduler_exec.shellguard, "audit", return_value={"ok": True}) as audit, \
                mock.patch.object(scheduler_exec.sandbox, "is_host_tool", return_value=True), \
                mock.patch.object(scheduler_exec.sandbox, "run_tool", side_effect=RuntimeError("no sandbox")) as run, \
                mock.patch("tools.run", side_effect=AssertionError("must not call host tools.run")):
            code, out, ok = scheduler_exec.run_scheduled_command("echo x", "D:/ws")
        self.assertFalse(ok)
        self.assertEqual(code, -1)
        self.assertIn("no sandbox", out)
        self.assertIn("schedule-error", [c.args[0].get("event") for c in audit.call_args_list])


class FrontendNotifyPollTest(unittest.TestCase):
    def test_init_polls_notifications_and_toasts(self):
        init = (ROOT / "web" / "assets" / "chat" / "init.js").read_text(encoding="utf-8")
        self.assertIn("/api/notifications?conv=", init)
        self.assertIn("window.pollNotifications", init)
        self.assertIn("setInterval(pollNotifications, 4000)", init)
        self.assertIn("window.toast", init)


class ToolKindTest(unittest.TestCase):
    def test_new_tool_kinds_and_levels(self):
        by = {t["name"]: t for t in TOOLS}
        self.assertEqual(TOOL_KIND["download_file"], "write")
        self.assertEqual(TOOL_KIND["schedule"], "background")
        self.assertEqual(TOOL_KIND["run_tests"], "exec")
        self.assertEqual((by["download_file"]["level"], by["download_file"]["approval"]), ("write", True))
        self.assertEqual((by["undo"]["level"], by["undo"]["approval"]), ("write", True))
        self.assertEqual((by["notify"]["level"], by["notify"]["approval"]), ("read", False))
        self.assertEqual((TOOL_KIND["template"], by["template"]["approval"]), ("write", True))


if __name__ == "__main__":
    unittest.main()
