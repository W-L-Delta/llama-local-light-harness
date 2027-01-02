# -*- coding: utf-8 -*-
"""2027-01-01 批次接线测试：12 个新工具的目录/权限/标签/并发/审批/快照/配置。"""
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import tools  # noqa: E402
import tools_catalog  # noqa: E402
import tools_catalog_new  # noqa: E402
import tools_extra2  # noqa: E402
import tools_extra2_net  # noqa: E402
import tools_extra2_util  # noqa: E402
import tools_git  # noqa: E402
import tools_search  # noqa: E402
from core import approval, checkpoints, panelpaths, panelsess_cfg, tool_surface  # noqa: E402

NEW_TOOLS = {
    "copy_file": ("write", True, "write"),
    "archive": ("write", True, "write"),
    "http_local": ("full", True, "http"),
    "screenshot": ("write", True, "write"),
    "capture_window": ("full", True, "capture"),
    "capture_desktop": ("full", True, "capture"),
    "clipboard": ("write", True, "clipboard"),
    "git_inspect": ("read", False, "read"),
    "git_commit": ("write", True, "git"),
    "git_branch": ("write", True, "git"),
    "git_clone": ("full", True, "git"),
    "search_text": ("read", False, "read"),
}

DESIGN_TAGS = {
    "copy_file": {"standard": 2, "office": 1, "code": 2},
    "archive": {"standard": 3, "office": 3, "code": 2},
    "http_local": {"standard": 3, "office": 3, "code": 3},
    "screenshot": {"standard": 2, "office": 3, "code": 3},
    "capture_window": {"standard": 3, "code": 3},
    "capture_desktop": {"standard": 3},
    "clipboard": {"standard": 2},
    "git_inspect": {"code": 2},
    "git_commit": {"code": 3},
    "git_branch": {"code": 3},
    "git_clone": {"code": 3},
    "search_text": {"standard": 2, "office": 2, "code": 2},
}

OFFICE_STUBS = [
    {"name": "read_document", "level": "read", "tags": {"standard": 2, "office": 1}},
    {"name": "create_docx", "level": "write", "tags": {"office": 2}},
    {"name": "create_xlsx", "level": "write", "tags": {"office": 2}},
    {"name": "create_pptx", "level": "write", "tags": {"office": 3}},
    {"name": "export_pdf", "level": "write", "tags": {"office": 3}},
    {"name": "edit_docx", "level": "write", "tags": {"office": 3}},
    {"name": "edit_xlsx", "level": "write", "tags": {"office": 2}},
    {"name": "edit_pptx", "level": "write", "tags": {"office": 3}},
    {"name": "pdf_pages", "level": "write", "tags": {"office": 3}},
    {"name": "diff_document", "level": "read", "tags": {"office": 3}},
]


def _surface_names(records, mode, tier, permission="full"):
    surface = tool_surface.resolve_tool_surface(
        {"source": "tlh", "mode": mode, "tier": tier, "trust": "t2",
         "permission": permission}, permission, records)
    regular = tuple(n for n in surface.tool_names if n not in surface.meta_names)
    return regular, surface


class CatalogMetadataTest(unittest.TestCase):
    def test_twelve_new_tools_are_in_catalog_and_old_names_are_not(self):
        by = {t["name"]: t for t in tools.TOOLS}
        self.assertEqual(len(tools.TOOLS), 55)   # 54 个能力工具 + recall_context
        self.assertEqual(len(tools.BY_NAME), 55)
        for name, (level, need_approval, kind) in NEW_TOOLS.items():
            entry = by[name]
            self.assertEqual(entry["level"], level, name)
            self.assertEqual(entry["approval"], need_approval, name)
            self.assertEqual(tools.TOOL_KIND[name], kind, name)
            self.assertEqual(entry["name"], name)
            self.assertTrue(entry["desc"], name)
            self.assertTrue(tools_catalog.DESC_EN.get(name), name)
            self.assertEqual(tools_catalog.TOOL_TAGS[name], DESIGN_TAGS[name], name)
        for legacy in ("grep", "search_codebase"):
            self.assertNotIn(legacy, by)
            self.assertNotIn(legacy, tools.BY_NAME)
            self.assertNotIn(legacy, tools.TOOL_KIND)
            self.assertNotIn(legacy, tools_catalog.TOOL_TAGS)
            self.assertEqual(tools.canonical_tool_name(legacy), "search_text")
            self.assertEqual(tools.canonical_tool_name("search_text"), "search_text")
            self.assertNotIn(legacy, {t["name"] for t in tools.catalog("full")})
            self.assertNotIn(legacy, tools.tier_tool_names("tier3"))
        self.assertEqual(tools.tier_tool_names("custom", ["grep", "search_codebase", "search_text"]),
                         ("search_text",))

    def test_schemas_match_handler_aliases_and_defaults(self):
        props = {t["name"]: t["params"]["properties"] for t in tools.TOOLS}
        required = {t["name"]: t["params"].get("required", []) for t in tools.TOOLS}

        copy = props["copy_file"]
        self.assertTrue({"path", "source", "destination", "dest", "dest_path", "overwrite"} <= set(copy))
        self.assertIs(copy["overwrite"]["default"], False)
        self.assertEqual(required["copy_file"], ["path", "destination"])

        archive = props["archive"]
        self.assertEqual(archive["action"]["enum"], ["create", "list", "extract"])
        self.assertEqual(archive["action"]["default"], "list")
        self.assertIn("array", archive["sources"]["type"])
        self.assertTrue({"path", "archive", "destination", "dest", "to", "sources",
                         "source", "files", "overwrite"} <= set(archive))

        http_local = props["http_local"]
        self.assertEqual(http_local["method"]["default"], "GET")
        self.assertEqual(http_local["method"]["enum"],
                         ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"])
        self.assertEqual((http_local["timeout"]["default"], http_local["timeout"]["minimum"],
                          http_local["timeout"]["maximum"]), (10, 0.1, 30))
        self.assertEqual(required["http_local"], ["url"])

        shot = props["screenshot"]
        self.assertEqual((shot["width"]["default"], shot["height"]["default"],
                          shot["timeout"]["default"]), (1280, 800, 30))
        self.assertEqual((shot["width"]["minimum"], shot["width"]["maximum"]), (64, 4096))
        self.assertTrue({"url", "path", "source", "output", "dest_path", "destination",
                         "out", "region", "clip", "overwrite"} <= set(shot))

        self.assertTrue({"hwnd", "handle", "title", "window", "output", "dest_path",
                         "destination", "out", "overwrite"} <= set(props["capture_window"]))
        self.assertIs(props["capture_desktop"]["all_screens"]["default"], True)
        self.assertIs(props["capture_desktop"]["overwrite"]["default"], False)
        self.assertEqual(props["clipboard"]["action"]["default"], "read")
        self.assertEqual(props["clipboard"]["action"]["enum"], ["read", "write"])
        self.assertTrue({"text", "content"} <= set(props["clipboard"]))

        inspect = props["git_inspect"]
        self.assertEqual(inspect["action"]["default"], "status")
        self.assertEqual(inspect["limit"]["default"], 20)
        self.assertEqual((inspect["limit"]["minimum"], inspect["limit"]["maximum"]), (1, 100))
        self.assertTrue({"cwd", "staged", "rev", "patch", "paths", "files"} <= set(inspect))
        self.assertEqual(props["git_commit"]["message"]["type"], "string")
        self.assertIs(props["git_commit"]["all"]["default"], False)
        self.assertEqual(props["git_commit"]["cwd"]["default"], ".")
        self.assertEqual(props["git_branch"]["action"]["default"], "list")
        self.assertTrue({"name", "branch", "cwd"} <= set(props["git_branch"]))
        self.assertEqual(props["git_clone"]["depth"]["default"], 1)
        self.assertEqual((props["git_clone"]["depth"]["minimum"],
                          props["git_clone"]["depth"]["maximum"]), (1, 10))
        self.assertEqual(required["git_clone"], ["url", "dest"])

        search = props["search_text"]
        self.assertEqual(search["path"]["default"], ".")
        self.assertEqual(search["context"]["default"], 1)
        self.assertEqual(search["max_results"]["default"], 30)
        self.assertIs(search["regex"]["default"], False)
        self.assertTrue({"query", "pattern", "include", "case_sensitive"} <= set(search))

    def test_handlers_are_wired_and_legacy_aliases_still_execute(self):
        self.assertIs(tools.HANDLERS["search_text"], tools_search._tool_search_text)
        self.assertIs(tools.HANDLERS["copy_file"], tools_extra2._tool_copy_file)
        self.assertIs(tools.HANDLERS["git_inspect"], tools_git._tool_git_inspect)
        for name in NEW_TOOLS:
            self.assertIn(name, tools.HANDLERS)
        with tempfile.TemporaryDirectory() as raw:
            ws = Path(raw)
            (ws / "a.py").write_text("alpha beta\n", encoding="utf-8")
            out = tools.run("search_text", {"query": "alpha beta"}, "read", raw)
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["tool"], "search_text")
            # 旧名走隐藏 handler：仍可执行、输出旧指纹，权限按 search_text 判定。
            old = tools.run("grep", {"pattern": "alpha"}, "read", raw)
            self.assertTrue(old["ok"], old)
            self.assertEqual(old["tool"], "grep")
            self.assertIn("a.py:1:", old["output"])
            old2 = tools.run("search_codebase", {"query": "alpha beta"}, "read", raw)
            self.assertTrue(old2["ok"], old2)
            self.assertEqual(old2["tool"], "search_codebase")
            denied = tools.run("grep", {"pattern": "alpha"}, "off", raw)
            self.assertFalse(denied["ok"])
            self.assertIn("权限不足", denied["error"])
            self.assertIn("read", denied["error"])


class SurfaceCountTest(unittest.TestCase):
    def test_actual_mode_tier_counts_with_54_capability_tools(self):
        records = tools_catalog.surface_records()
        actual = {}
        for mode in ("standard", "office", "code"):
            counts = []
            for tier in ("tier1", "tier2", "tier3"):
                regular, surface = _surface_names(records, mode, tier)
                counts.append(len(regular))
                self.assertEqual(surface.meta_names, ("recall_context",))
                self.assertEqual(surface.tool_names[-1], "recall_context")
            actual[mode] = tuple(counts)
        # Office / PDF 10 个工具已接入并按设计打标签，五维用途包达到目标计数。
        self.assertEqual(actual, {
            "standard": (8, 20, 33),
            "office": (6, 17, 29),
            "code": (8, 17, 37),
        })

    def test_office_tools_match_design_stubs_and_targets(self):
        by = {t["name"]: t for t in tools.TOOLS}
        for stub in OFFICE_STUBS:
            entry = by[stub["name"]]
            self.assertEqual(entry["level"], stub["level"], stub["name"])
            self.assertEqual(tools_catalog.TOOL_TAGS[stub["name"]], stub["tags"], stub["name"])
        records = list(tools_catalog.surface_records())
        actual = {}
        for mode in ("standard", "office", "code"):
            actual[mode] = tuple(
                len(_surface_names(records, mode, tier)[0])
                for tier in ("tier1", "tier2", "tier3"))
        self.assertEqual(actual, {
            "standard": (8, 20, 33),
            "office": (6, 17, 29),
            "code": (8, 17, 37),
        })

    def test_tags_cover_all_capability_tools_and_modes(self):
        names = {t["name"] for t in tools.TOOLS}
        meta = set(tools_catalog.META_TOOLS)
        self.assertEqual(names - meta, set(tools_catalog.TOOL_TAGS))
        for name, tags in tools_catalog.TOOL_TAGS.items():
            self.assertTrue(tags, name)
            for mode, tier in tags.items():
                self.assertIn(mode, tool_surface.BUILTIN_MODES, name)
                self.assertIn(tier, (1, 2, 3), name)

    def test_parallel_attrs_only_read_safe_tools(self):
        from core import tool_parallel as tp
        self.assertEqual(set(tools_catalog_new.NEW_TOOL_PARALLEL), set(NEW_TOOLS))
        self.assertEqual(tools_catalog_new.NEW_TOOL_PARALLEL["search_text"], "parallel-read")
        self.assertEqual(tools_catalog_new.NEW_TOOL_PARALLEL["git_inspect"], "parallel-read")
        self.assertEqual(tools_catalog_new.NEW_TOOL_PARALLEL["clipboard"], "serial")
        for name in ("search_text", "git_inspect"):
            self.assertEqual(tp.catalog_parallel_attr(name), "parallel-read", name)
        for name in ("copy_file", "archive", "http_local", "screenshot", "capture_window",
                     "capture_desktop", "clipboard", "git_commit", "git_branch", "git_clone"):
            self.assertEqual(tp.catalog_parallel_attr(name), "serial", name)
        for name in ("read_document", "diff_document"):
            self.assertEqual(tp.catalog_parallel_attr(name), "parallel-read", name)
        for name in ("create_docx", "create_xlsx", "create_pptx", "edit_docx", "edit_xlsx",
                     "edit_pptx", "export_pdf", "pdf_pages"):
            self.assertEqual(tp.catalog_parallel_attr(name), "serial", name)
        by_name = {t["name"]: t for t in tools.catalog("full")}
        self.assertEqual(by_name["search_text"]["parallel"], "parallel-read")
        self.assertEqual(by_name["git_inspect"]["parallel"], "parallel-read")
        self.assertEqual(by_name["http_local"]["parallel"], "serial")


class ApprovalBatchTest(unittest.TestCase):
    def test_kinds_and_risks_follow_design(self):
        self.assertEqual(approval._kind("http_local"), "http")
        self.assertEqual(approval._risk("http_local", {}, ""), "extreme")
        self.assertEqual(approval._kind("capture_desktop"), "capture")
        self.assertEqual(approval._risk("capture_desktop", {}, ""), "extreme")
        self.assertEqual(approval._risk("capture_window", {}, ""), "high")
        self.assertEqual(approval._risk("git_commit", {}, ""), "high")
        self.assertEqual(approval._risk("clipboard", {}, ""), "high")
        self.assertEqual(approval._risk("archive", {}, ""), "mid")
        self.assertEqual(approval._risk("copy_file", {}, ""), "mid")
        self.assertEqual(approval._risk("screenshot", {}, ""), "mid")
        self.assertEqual(approval._risk("git_inspect", {}, ""), "low")
        self.assertEqual(approval._risk("git_branch", {}, ""), "mid")
        self.assertEqual(approval._risk("git_clone", {}, ""), "mid")
        self.assertEqual(approval._RISK_LABEL["extreme"], "极高危")

    def test_outside_scan_covers_new_path_arguments(self):
        ws = str(Path(tempfile.gettempdir()) / "tlh-approval-ws")
        outside = str(Path(tempfile.gettempdir()).parent / "tlh-outside.bin")
        cases = [
            ("copy_file", {"source": outside, "destination": "a.bin"}),
            ("copy_file", {"source": "a.bin", "destination": outside}),
            ("copy_file", {"path": outside, "dest": "a.bin"}),
            ("archive", {"action": "create", "path": "a.zip", "sources": ["docs", outside]}),
            ("archive", {"action": "extract", "path": "a.zip", "destination": outside}),
            ("git_clone", {"url": "https://example.com/a.git", "dest": outside}),
            ("git_inspect", {"cwd": outside}),
            ("git_commit", {"cwd": outside, "message": "x"}),
            ("git_branch", {"cwd": outside, "action": "list"}),
            ("screenshot", {"path": "a.svg", "output": outside}),
            ("capture_window", {"hwnd": 1, "output": outside}),
            ("capture_desktop", {"output": outside}),
        ]
        for name, args in cases:
            with self.subTest(name=name, args=args):
                self.assertTrue(approval._outside_target(name, args, ws), name)
        inside_cases = [
            ("copy_file", {"source": "a.bin", "destination": "b.bin"}),
            ("archive", {"action": "create", "path": "a.zip", "sources": ["docs", "README.md"]}),
            ("git_clone", {"url": "https://example.com/a.git", "dest": "clone"}),
            ("git_inspect", {"cwd": "sub"}),
            ("screenshot", {"path": "a.svg", "output": "screenshots/a.png"}),
        ]
        for name, args in inside_cases:
            with self.subTest(name=name, inside=True):
                self.assertFalse(approval._outside_target(name, args, ws), name)

    def test_outside_copy_file_asks_every_time_even_with_grant(self):
        with tempfile.TemporaryDirectory() as raw:
            ws = Path(raw)
            outside = str((Path(raw).parent / (ws.name + "-out.bin")).resolve())
            verdict = approval.check("c1", "copy_file",
                                     {"source": "a.bin", "destination": outside},
                                     "full", "t4", raw)
            self.assertTrue(verdict["needs_confirm"])
            self.assertTrue(verdict.get("outside"))
            self.assertIn(outside, " ".join(verdict.get("outside_paths") or []))
            inside = approval.check("c1", "copy_file",
                                    {"source": "a.bin", "destination": "b.bin"},
                                    "write", "t4", raw)
            self.assertFalse(inside["needs_confirm"])
            self.assertEqual(inside["kind"], "write")


class CheckpointHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "ws"
        self.ws.mkdir()
        self.cp_dir = Path(self.tmp.name) / "_cp"
        self.addCleanup(tools_extra2_util.set_overwrite_hook, None)
        self.note_patch = mock.patch.object(panelpaths, "DATA_DIR", Path(self.tmp.name) / "data")
        self.note_patch.start()
        self.addCleanup(self.note_patch.stop)
        self.cp_patch = mock.patch.object(checkpoints, "checkpoints_dir", return_value=self.cp_dir)
        self.cp_patch.start()
        self.addCleanup(self.cp_patch.stop)

    def test_snapshot_paths_multiple_files_and_undo(self):
        (self.ws / "a.txt").write_text("old-a", encoding="utf-8")
        (self.ws / "sub").mkdir()
        (self.ws / "sub" / "b.txt").write_text("old-b", encoding="utf-8")
        res = checkpoints.snapshot_paths(
            "archive", str(self.ws), [self.ws / "a.txt", str(self.ws / "sub" / "b.txt")],
            {"_conv": "c1"}, conv="c1")
        self.assertTrue(res and res.get("ok"), res)
        self.assertEqual(sorted(res["files"]), ["a.txt", "sub/b.txt"])
        (self.ws / "a.txt").write_text("new-a", encoding="utf-8")
        (self.ws / "sub" / "b.txt").write_text("new-b", encoding="utf-8")
        restored = checkpoints.undo(str(self.ws), "c1", res["id"])
        self.assertTrue(restored.get("ok"), restored)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "old-a")
        self.assertEqual((self.ws / "sub" / "b.txt").read_text(encoding="utf-8"), "old-b")

    def test_snapshot_paths_skips_outside_and_missing(self):
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        self.assertIsNone(checkpoints.snapshot_paths(
            "copy_file", str(self.ws), [outside, self.ws / "missing.txt"],
            {"_conv": "c1"}, conv="c1"))
        self.assertIsNone(checkpoints.snapshot_paths(
            "copy_file", str(self.ws), [self.ws / "missing.txt"], {"_conv": "c1"}, conv=""))

    def _patch_ctl(self):
        patches = [
            mock.patch.object(ctl, "parse_conf", return_value={"sandbox": {"level": "off"}}),
            mock.patch.object(ctl, "web_cfg", return_value={}),
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl.local_tools, "set_web_config", lambda *a, **k: None),
            mock.patch.object(ctl.approval, "check",
                              return_value={"needs_confirm": False, "kind": "write", "risk": "mid"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_ctl_copy_file_overwrite_snapshots_and_clears_hook(self):
        self._patch_ctl()
        (self.ws / "src.bin").write_bytes(b"new bytes")
        (self.ws / "dst.bin").write_bytes(b"old bytes")
        with mock.patch.object(ctl, "tools_state",
                               return_value={"level": "write", "workspace": str(self.ws)}):
            r = ctl.exec_tool({"name": "copy_file",
                               "args": {"path": "src.bin", "destination": "dst.bin", "overwrite": True},
                               "level": "write", "workspace": str(self.ws), "conv": "c1"})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual((self.ws / "dst.bin").read_bytes(), b"new bytes")
        snaps = [s for s in checkpoints.list_checkpoints(str(self.ws), "c1", limit=None)
                 if s["tool"] == "copy_file"]
        self.assertEqual(len(snaps), 1, snaps)
        self.assertEqual([f["path"] for f in snaps[0]["files"]], ["dst.bin"])
        self.assertIsNone(tools_extra2_util._OVERWRITE_HOOK, "执行后必须清理覆盖快照 hook")
        restored = checkpoints.undo(str(self.ws), "c1", snaps[0]["id"])
        self.assertTrue(restored.get("ok"), restored)
        self.assertEqual((self.ws / "dst.bin").read_bytes(), b"old bytes")

    def test_ctl_archive_extract_overwrite_snapshots_each_target(self):
        self._patch_ctl()
        archive = self.ws / "bundle.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("a.txt", "new-a")
            zf.writestr("b.txt", "new-b")
        target = self.ws / "out"
        target.mkdir()
        (target / "a.txt").write_text("old-a", encoding="utf-8")
        (target / "b.txt").write_text("old-b", encoding="utf-8")
        with mock.patch.object(ctl, "tools_state",
                               return_value={"level": "write", "workspace": str(self.ws)}):
            r = ctl.exec_tool({"name": "archive",
                               "args": {"action": "extract", "path": "bundle.zip",
                                        "destination": "out", "overwrite": True},
                               "level": "write", "workspace": str(self.ws), "conv": "c2"})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual((target / "a.txt").read_text(encoding="utf-8"), "new-a")
        snaps = [s for s in checkpoints.list_checkpoints(str(self.ws), "c2", limit=None)
                 if s["tool"] == "archive"]
        self.assertEqual(len(snaps), 1, snaps)
        self.assertEqual(sorted(f["path"] for f in snaps[0]["files"]),
                         ["out/a.txt", "out/b.txt"])
        self.assertIsNone(tools_extra2_util._OVERWRITE_HOOK)
        restored = checkpoints.undo(str(self.ws), "c2", snaps[0]["id"])
        self.assertTrue(restored.get("ok"), restored)
        self.assertEqual((target / "a.txt").read_text(encoding="utf-8"), "old-a")
        self.assertEqual((target / "b.txt").read_text(encoding="utf-8"), "old-b")


class HttpLocalPortsStateTest(unittest.TestCase):
    def tearDown(self):
        tools_extra2_net.set_allowed_ports(None)

    def test_tools_state_exposes_ports_and_sets_handler_whitelist(self):
        with tempfile.TemporaryDirectory() as raw:
            values = {"tools": {"level": "read", "workspace": raw,
                                "http_local_allowed_ports": "18080, 18081"}}
            with mock.patch.object(panelsess_cfg, "parse_conf", return_value=values):
                st = panelsess_cfg.tools_state()
            self.assertEqual(st["http_local_allowed_ports"], [18080, 18081])
            self.assertEqual(tools_extra2_net._INJECTED_PORTS, (18080, 18081))

    def test_default_empty_keeps_http_local_closed(self):
        with tempfile.TemporaryDirectory() as raw:
            values = {"tools": {"level": "read", "workspace": raw}}
            with mock.patch.object(panelsess_cfg, "parse_conf", return_value=values):
                st = panelsess_cfg.tools_state()
            self.assertEqual(st["http_local_allowed_ports"], [])
            self.assertEqual(tools_extra2_net._INJECTED_PORTS, ())
            out = tools_extra2._tool_http_local(
                {"url": "http://127.0.0.1:8080/health"}, str(Path(raw)), "full")
            self.assertFalse(out["ok"])
            self.assertIn("默认关闭", out["error"])


class TrustCountsBatchTest(unittest.TestCase):
    def test_new_tools_have_design_trust_counts(self):
        import trust
        expected = {
            "copy_file": (0, 2, 15, 40), "clipboard": (0, 1, 10, 30),
            "archive": (0, 1, 12, 30), "http_local": (0, 0, 5, 30),
            "screenshot": (0, 2, 15, 40), "capture_window": (0, 1, 8, 30),
            "capture_desktop": (0, 0, 2, 20), "git_inspect": (2, 5, 15, 40),
            "git_commit": (0, 1, 12, 40), "git_branch": (0, 1, 12, 40),
            "git_clone": (0, 0, 5, 30), "search_text": (2, 6, 20, 50),
        }
        for name, counts in expected.items():
            self.assertEqual(trust.TOOL_TRUST_COUNTS[name], counts, name)
            self.assertIn(name, trust.TOOL_LIMITS["t1"])
            self.assertIn(name, trust.TOOL_LIMITS["t4"])


if __name__ == "__main__":
    unittest.main()
