# -*- coding: utf-8 -*-
"""外部审计报告（2026-12-24）P1-1 / P2-2 回归：download_file/template 越界审批与下载覆盖快照。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import tools_checkpoint  # noqa: E402
from core import approval, checkpoints, panelpaths  # noqa: E402


class _ApprovalBase(unittest.TestCase):
    ask = "never"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-appr-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.outside = self.tmp / "outside.bin"
        patches = [
            mock.patch.object(approval, "STATE_FILE", self.tmp / "state.json"),
            mock.patch.object(approval, "AUDIT_FILE", self.tmp / "audit.log"),
            mock.patch.object(approval, "_ask_mode", lambda role: self.ask),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        approval._STATE = None
        approval._TICKETS.clear()
        self.addCleanup(approval._TICKETS.clear)

    def check(self, name, args, level="full", conv="c1"):
        return approval.check(conv, name, args, level, "", str(self.ws))


class OutsidePathApprovalTest(_ApprovalBase):
    def test_download_file_outside_dest_path_requires_confirm_even_never_and_grant(self):
        args = {"url": "https://example.com/a.bin", "dest_path": str(self.outside)}
        v = self.check("download_file", args)
        self.assertTrue(v["outside"], v)
        self.assertEqual(v["risk"], "high", v)
        self.assertTrue(v["needs_confirm"], v)
        self.assertEqual([Path(p).resolve() for p in (v.get("outside_paths") or [])],
                         [self.outside.resolve()])
        # 「始终允许」不豁免越界：grant 后仍要每次确认
        approval.grant("c1", "download_file")
        v2 = self.check("download_file", args)
        self.assertTrue(v2["outside"])
        self.assertTrue(v2["needs_confirm"], v2)

    def test_download_file_inside_dest_path_is_not_outside(self):
        v = self.check("download_file", {"url": "https://example.com/a.bin", "dest_path": "sub/a.bin"})
        self.assertFalse(v["outside"], v)
        self.assertFalse(v["needs_confirm"], v)

    def test_template_dest_outside_is_flagged_high(self):
        v = self.check("template", {"action": "create", "name": "python-cli", "dest": str(self.outside)}, level="write")
        self.assertTrue(v["outside"], v)
        self.assertEqual(v["risk"], "high", v)
        self.assertTrue(v["needs_confirm"], v)

    def test_download_file_write_level_still_requires_confirm_outside(self):
        v = self.check("download_file", {"url": "https://example.com/a.bin", "dest_path": str(self.outside)}, level="write")
        self.assertTrue(v["needs_confirm"], v)
        self.assertTrue(v["outside"])


class DownloadSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-dl-snap-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.data = self.tmp / "data"
        self.p = mock.patch.object(panelpaths, "DATA_DIR", self.data)
        self.p.start()
        self.addCleanup(self.p.stop)
        checkpoints._LAST_CREATED_AT = 0.0

    def test_overwrite_true_existing_dest_is_snapshotted_and_undo_restores(self):
        target = self.ws / "doc.txt"
        target.write_text("old-doc", encoding="utf-8")
        r = checkpoints.snapshot_before("download_file", {"dest_path": "doc.txt", "overwrite": True},
                                        str(self.ws), "write", "c1")
        self.assertTrue(r and r.get("ok"), r)
        target.write_text("new-download", encoding="utf-8")
        out = tools_checkpoint._tool_undo({"checkpoint_id": "latest", "_conv": "c1"}, str(self.ws), "write")
        self.assertIn(r["id"], out)
        self.assertEqual(target.read_text(encoding="utf-8"), "old-doc")

    def test_no_overwrite_or_missing_dest_makes_no_snapshot(self):
        self.assertIsNone(checkpoints.snapshot_before(
            "download_file", {"dest_path": "new.txt"}, str(self.ws), "write", "c1"))
        self.assertEqual(checkpoints.list_checkpoints(str(self.ws), "c1"), [])
        (self.ws / "doc.txt").write_text("old", encoding="utf-8")
        self.assertIsNone(checkpoints.snapshot_before(
            "download_file", {"dest_path": "doc.txt"}, str(self.ws), "write", "c1"))
        self.assertIsNone(checkpoints.snapshot_before(
            "download_file", {"dest_path": "doc.txt", "overwrite": "true"}, str(self.ws), "write", "c1"))
        self.assertEqual(checkpoints.list_checkpoints(str(self.ws), "c1"), [])

    def test_ctl_download_file_overwrite_snapshots_existing_target(self):
        target = self.ws / "doc.txt"
        target.write_text("old-doc", encoding="utf-8")

        def fake_run(name, args, level, ws, web_ok=None):
            (Path(ws) / args["dest_path"]).write_text("new-download", encoding="utf-8")
            return {"ok": True, "tool": name, "output": "downloaded"}

        patches = [
            mock.patch.object(ctl, "tools_state", return_value={"level": "full", "workspace": str(self.ws)}),
            mock.patch.object(ctl, "parse_conf", return_value={"sandbox": {"level": "off"}}),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.approval, "check", return_value={"needs_confirm": False, "kind": "write", "risk": "mid"}),
            mock.patch.object(ctl.local_tools, "run", side_effect=fake_run),
            mock.patch.object(checkpoints, "checkpoints_dir", return_value=self.data / "checkpoints"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        r = ctl.exec_tool({"name": "download_file",
                           "args": {"url": "https://example.com/x", "dest_path": "doc.txt", "overwrite": True},
                           "level": "full", "workspace": str(self.ws), "conv": "c1"})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(target.read_text(encoding="utf-8"), "new-download")
        snaps = checkpoints.list_checkpoints(str(self.ws), "c1")
        self.assertEqual(len(snaps), 1, snaps)
        self.assertEqual(snaps[0]["tool"], "download_file")
        out = tools_checkpoint._tool_undo({"checkpoint_id": snaps[0]["id"], "_conv": "c1"}, str(self.ws), "write")
        self.assertIn(snaps[0]["id"], out)
        self.assertEqual(target.read_text(encoding="utf-8"), "old-doc")


if __name__ == "__main__":
    unittest.main()
