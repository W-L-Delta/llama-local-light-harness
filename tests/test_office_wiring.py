# -*- coding: utf-8 -*-
"""Office / PDF 10 工具的共享接线守卫：目录、审批、快照与 ctl 注入。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import tools  # noqa: E402
import tools_catalog  # noqa: E402
import tools_catalog_office  # noqa: E402
import tools_office  # noqa: E402
import tools_pdf  # noqa: E402
from core import approval, checkpoints, panelpaths, tool_parallel  # noqa: E402
from core import office_pdf_write  # noqa: E402

OFFICE_TOOLS = {
    "read_document": ("read", False, "read", {"standard": 2, "office": 1}),
    "create_docx": ("write", True, "write", {"office": 2}),
    "create_xlsx": ("write", True, "write", {"office": 2}),
    "create_pptx": ("write", True, "write", {"office": 3}),
    "edit_docx": ("write", True, "write", {"office": 3}),
    "edit_xlsx": ("write", True, "write", {"office": 2}),
    "edit_pptx": ("write", True, "write", {"office": 3}),
    "export_pdf": ("write", True, "write", {"office": 3}),
    "pdf_pages": ("write", True, "write", {"office": 3}),
    "diff_document": ("read", False, "read", {"office": 3}),
}
WRITE_NAMES = ("create_docx", "create_xlsx", "create_pptx", "edit_docx", "edit_xlsx",
               "edit_pptx", "export_pdf", "pdf_pages")


class OfficeCatalogTest(unittest.TestCase):
    def test_ten_tools_metadata_and_counts(self):
        by = {t["name"]: t for t in tools.TOOLS}
        self.assertEqual(len(tools.TOOLS), 55)
        self.assertEqual(len(tools.BY_NAME), 55)
        self.assertEqual(set(OFFICE_TOOLS) & set(by), set(OFFICE_TOOLS))
        for name, (level, need_approval, kind, tags) in OFFICE_TOOLS.items():
            entry = by[name]
            self.assertEqual(entry["level"], level, name)
            self.assertEqual(entry["approval"], need_approval, name)
            self.assertEqual(tools.TOOL_KIND[name], kind, name)
            self.assertEqual(tools_catalog.TOOL_TAGS[name], tags, name)
            self.assertTrue(entry["desc"], name)
            self.assertTrue(tools_catalog.DESC_EN.get(name), name)

    def test_schemas_match_handler_aliases_and_defaults(self):
        props = {t["name"]: t["params"]["properties"] for t in tools.TOOLS}
        required = {t["name"]: t["params"].get("required", []) for t in tools.TOOLS}
        read = props["read_document"]
        self.assertTrue({"path", "pages", "page", "paragraphs", "paragraph", "tables",
                         "table", "sheets", "sheet", "range", "cell_range", "slides",
                         "slide", "max_chars"} <= set(read))
        self.assertEqual(required["read_document"], ["path"])
        self.assertEqual((read["max_chars"]["default"], read["max_chars"]["minimum"],
                          read["max_chars"]["maximum"]), (8000, 200, 12000))
        docx = props["create_docx"]
        self.assertTrue({"path", "content", "markdown", "blocks", "title", "overwrite"} <= set(docx))
        self.assertIs(docx["overwrite"]["default"], True)
        self.assertEqual(required["create_docx"], ["path"])
        self.assertTrue({"path", "sheets", "csv", "csv_name", "title", "overwrite"}
                        <= set(props["create_xlsx"]))
        self.assertTrue({"path", "slides", "title", "overwrite"} <= set(props["create_pptx"]))
        self.assertEqual(required["create_pptx"], ["path", "slides"])
        self.assertTrue({"path", "output", "replace", "replacements", "placeholders",
                         "tables", "include_headers", "overwrite"} <= set(props["edit_docx"]))
        self.assertIs(props["edit_docx"]["include_headers"]["default"], False)
        self.assertTrue({"path", "output", "operations", "ops", "set", "updates",
                         "cells", "overwrite"} <= set(props["edit_xlsx"]))
        self.assertTrue({"path", "output", "operations", "ops", "overwrite"}
                        <= set(props["edit_pptx"]))
        self.assertEqual(required["edit_pptx"], ["path", "operations"])
        self.assertTrue({"source", "input", "path", "output", "overwrite", "timeout_sec"}
                        <= set(props["export_pdf"]))
        self.assertEqual(props["export_pdf"]["timeout_sec"]["default"], 60)
        self.assertEqual(required["export_pdf"], ["source", "path"])
        pages = props["pdf_pages"]
        self.assertEqual(pages["action"]["enum"], ["merge", "extract", "rotate", "split"])
        self.assertTrue({"inputs", "path", "source", "output", "path_out", "pages", "angle",
                         "output_dir", "ranges", "chunks", "pages_per_file", "overwrite"}
                        <= set(pages))
        self.assertEqual(required["pdf_pages"], ["action"])
        diff = props["diff_document"]
        self.assertTrue({"path", "a", "other", "b", "context", "max_chars"} <= set(diff))
        self.assertEqual((diff["context"]["default"], diff["max_chars"]["default"]), (3, 8000))

    def test_handlers_and_parallel_attrs(self):
        self.assertIs(tools.HANDLERS["read_document"], tools_office._tool_read_document)
        self.assertIs(tools.HANDLERS["create_docx"], tools_office._tool_create_docx)
        self.assertIs(tools.HANDLERS["edit_xlsx"], tools_office._tool_edit_xlsx)
        self.assertIs(tools.HANDLERS["diff_document"], tools_office._tool_diff_document)
        self.assertIs(tools.HANDLERS["export_pdf"], tools_pdf._tool_export_pdf)
        self.assertIs(tools.HANDLERS["pdf_pages"], tools_pdf._tool_pdf_pages)
        self.assertEqual(set(tools_catalog_office.OFFICE_TOOL_PARALLEL), set(OFFICE_TOOLS))
        for name in ("read_document", "diff_document"):
            self.assertEqual(tool_parallel.catalog_parallel_attr(name), "parallel-read", name)
        for name in WRITE_NAMES:
            self.assertEqual(tool_parallel.catalog_parallel_attr(name), "serial", name)


class OfficeApprovalTest(unittest.TestCase):
    def test_kinds_and_risks(self):
        for name, (_level, _approval, kind, _tags) in OFFICE_TOOLS.items():
            self.assertEqual(approval._kind(name), kind, name)
        for name in ("read_document", "diff_document"):
            self.assertEqual(approval._risk(name, {}, ""), "low", name)
        for name in WRITE_NAMES:
            self.assertEqual(approval._risk(name, {}, ""), "mid", name)

    def test_outside_scan_covers_paths_and_pdf_inputs(self):
        ws = str(Path(tempfile.gettempdir()) / "tlh-office-ws")
        outside = str((Path(tempfile.gettempdir()).parent / "tlh-office-outside.pdf").resolve())
        cases = [
            ("create_docx", {"path": outside}),
            ("create_xlsx", {"path": outside}),
            ("create_pptx", {"path": outside}),
            ("edit_docx", {"path": outside}),
            ("edit_docx", {"path": "a.docx", "output": outside}),
            ("edit_xlsx", {"path": "a.xlsx", "output": outside}),
            ("edit_pptx", {"path": "a.pptx", "output": outside}),
            ("export_pdf", {"source": outside, "path": "a.pdf"}),
            ("export_pdf", {"source": "a.md", "path": outside}),
            ("pdf_pages", {"action": "merge", "inputs": ["a.pdf", outside], "path": "out.pdf"}),
            ("pdf_pages", {"action": "extract", "path": outside, "output": "out.pdf"}),
            ("pdf_pages", {"action": "split", "path": "a.pdf", "output_dir": outside}),
        ]
        for name, args in cases:
            with self.subTest(name=name, args=args):
                self.assertTrue(approval._outside_target(name, args, ws), name)
        inside = [
            ("create_docx", {"path": "a.docx"}),
            ("edit_docx", {"path": "a.docx"}),
            ("export_pdf", {"source": "a.md", "path": "out/a.pdf"}),
            ("pdf_pages", {"action": "merge", "inputs": ["a.pdf", "b.pdf"], "path": "out.pdf"}),
            ("pdf_pages", {"action": "split", "path": "a.pdf", "output_dir": "parts"}),
        ]
        for name, args in inside:
            with self.subTest(name=name, inside=True):
                self.assertFalse(approval._outside_target(name, args, ws), name)
        verdict = approval.check("c1", "pdf_pages",
                                 {"action": "merge", "inputs": ["a.pdf", outside], "path": "out.pdf"},
                                 "full", "t4", ws)
        self.assertTrue(verdict["needs_confirm"])
        self.assertTrue(verdict.get("outside"))
        self.assertIn(outside, " ".join(verdict.get("outside_paths") or []))

    def test_read_tools_never_require_approval_and_write_inside_is_quota_only(self):
        with tempfile.TemporaryDirectory() as raw:
            read = approval.check("c1", "read_document", {"path": "a.docx"},
                                  "read", "t3", raw)
            self.assertFalse(read["needs_confirm"])
            self.assertEqual((read["kind"], read["risk"]), ("read", "low"))
            diff = approval.check("c1", "diff_document", {"path": "a", "other": "b"},
                                  "read", "t3", raw)
            self.assertFalse(diff["needs_confirm"])
            write = approval.check("c1", "create_docx", {"path": "a.docx"},
                                   "write", "t3", raw)
            self.assertFalse(write["needs_confirm"])
            self.assertEqual((write["kind"], write["risk"]), ("write", "mid"))


class OfficeCheckpointWiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()
        self.cp_dir = Path(self.tmp.name) / "_cp"
        for patch in (
                mock.patch.object(panelpaths, "DATA_DIR", Path(self.tmp.name) / "data"),
                mock.patch.object(checkpoints, "checkpoints_dir", return_value=self.cp_dir),
                mock.patch.object(ctl, "parse_conf", return_value={"sandbox": {"level": "off"}}),
                mock.patch.object(ctl, "web_cfg", return_value={}),
                mock.patch.object(ctl, "log", lambda *a, **k: None),
                mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
                mock.patch.object(ctl.approval, "check",
                                  return_value={"needs_confirm": False, "kind": "write",
                                                "risk": "mid", "kind_label": "写入",
                                                "risk_label": "中等风险", "risks": [],
                                                "reason": "", "ask_key": "write",
                                                "was_granted": False}),
                mock.patch.object(ctl, "tools_state",
                                  return_value={"level": "write", "workspace": str(self.ws)}),
                mock.patch("core.office_util.SNAPSHOT_HOOK", None),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_snapshot_targets_register_all_office_writers(self):
        for name in WRITE_NAMES:
            self.assertIn(name, checkpoints.SNAPSHOT_TARGETS, name)
        self.assertIn("path", checkpoints.SNAPSHOT_TARGETS["create_docx"])
        self.assertIn("output", checkpoints.SNAPSHOT_TARGETS["edit_docx"])
        self.assertIn("path", checkpoints.SNAPSHOT_TARGETS["export_pdf"])
        self.assertNotIn("inputs", checkpoints.SNAPSHOT_TARGETS["pdf_pages"])

    def test_ctl_injects_conv_and_office_snapshot_is_created_once(self):
        (self.ws / "a.docx").write_bytes(b"old-doc")
        captured = []

        def fake_run(name, args, level, workspace, web_ok=None, **kwargs):
            captured.append((name, dict(args)))
            return {"ok": True, "output": "ok"}

        with mock.patch.object(ctl.local_tools, "run", side_effect=fake_run):
            for name in WRITE_NAMES:
                r = ctl.exec_tool({"name": name, "args": {"path": "a.docx"},
                                   "level": "write", "workspace": str(self.ws), "conv": "c1"})
                self.assertTrue(r.get("ok"), r)
        self.assertEqual([n for n, _a in captured], list(WRITE_NAMES))
        for name, args in captured:
            self.assertEqual(args.get("_conv"), "c1", name)
        self.assertEqual(
            checkpoints.list_checkpoints(str(self.ws), "c1", limit=None), [],
            "ctl 不应再对这些工具做中心快照（handler 自己快照）")

    def test_create_docx_via_ctl_snapshots_existing_once(self):
        (self.ws / "a.docx").write_bytes(b"old-doc")
        args = {"path": "a.docx", "content": "第一版"}
        r1 = ctl.exec_tool({"name": "create_docx", "args": args, "level": "write",
                            "workspace": str(self.ws), "conv": "c1"})
        self.assertTrue(r1.get("ok"), r1)
        snaps = [s for s in checkpoints.list_checkpoints(str(self.ws), "c1", limit=None)
                 if s["tool"] == "create_docx"]
        self.assertEqual(len(snaps), 1, snaps)
        self.assertEqual([f["path"] for f in snaps[0]["files"]], ["a.docx"])
        r2 = ctl.exec_tool({"name": "create_docx", "args": {"path": "a.docx", "content": "第二版"},
                            "level": "write", "workspace": str(self.ws), "conv": "c1"})
        self.assertTrue(r2.get("ok"), r2)
        snaps = [s for s in checkpoints.list_checkpoints(str(self.ws), "c1", limit=None)
                 if s["tool"] == "create_docx"]
        self.assertEqual(len(snaps), 2, snaps)
        restored = checkpoints.undo(str(self.ws), "c1", snaps[-1]["id"])
        self.assertTrue(restored.get("ok"), restored)
        self.assertEqual((self.ws / "a.docx").read_bytes(), b"old-doc")

    def test_pdf_pages_split_snapshots_each_existing_target(self):
        source = self.ws / "one.pdf"
        source.write_bytes(office_pdf_write.text_to_pdf("\n".join(f"line-{i}" for i in range(120))))
        parts = self.ws / "parts"
        parts.mkdir()
        for name in ("one-p1-2.pdf", "one-p3.pdf"):
            (parts / name).write_bytes(source.read_bytes())
        r = ctl.exec_tool({"name": "pdf_pages",
                           "args": {"action": "split", "path": "one.pdf",
                                    "output_dir": "parts", "chunks": 2, "overwrite": True},
                           "level": "write", "workspace": str(self.ws), "conv": "c2"})
        self.assertTrue(r.get("ok"), r)
        snaps = [s for s in checkpoints.list_checkpoints(str(self.ws), "c2", limit=None)
                 if s["tool"] == "pdf_pages"]
        self.assertEqual(len(snaps), 2, snaps)
        self.assertEqual(sorted(f["path"] for s in snaps for f in s["files"]),
                         ["parts/one-p1-2.pdf", "parts/one-p3.pdf"])


if __name__ == "__main__":
    unittest.main()
