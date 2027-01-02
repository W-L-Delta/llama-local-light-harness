# -*- coding: utf-8 -*-
"""内置工具运行时元数据：完整性、关键特殊值、目录暴露与 env_info 探测能力。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
from core import tool_metadata  # noqa: E402

CATALOG_FIELDS = (
    "timeout_ms", "output_limit", "dependencies", "dependency_probes",
    "vision_gate", "snapshot", "mutating",
)


class CatalogMetadataTest(unittest.TestCase):
    def setUp(self):
        self.catalog = {row["name"]: row for row in tools.catalog("full")}

    def test_every_builtin_tool_has_complete_runtime_metadata(self):
        names = {t["name"] for t in tools.TOOLS}
        self.assertEqual(set(self.catalog), names)
        for name, row in self.catalog.items():
            with self.subTest(tool=name):
                for key in CATALOG_FIELDS:
                    self.assertIn(key, row)
                self.assertIsInstance(row["timeout_ms"], int)
                self.assertGreater(row["timeout_ms"], 0)
                self.assertIsInstance(row["output_limit"], int)
                self.assertGreater(row["output_limit"], 0)
                for key in ("dependencies", "dependency_probes"):
                    self.assertIsInstance(row[key], list)
                    self.assertTrue(all(isinstance(item, str) and item for item in row[key]))
                for key in ("vision_gate", "snapshot", "mutating"):
                    self.assertIsInstance(row[key], bool)

    def test_metadata_matches_helper(self):
        for name, row in self.catalog.items():
            meta = tool_metadata.metadata_for(name)
            for key in CATALOG_FIELDS:
                self.assertEqual(row[key], meta[key], f"{name}.{key}")

    def test_existing_level_approval_kind_parallel_fields_still_present(self):
        for row in self.catalog.values():
            for key in ("name", "source", "tags", "parallel", "exclusive_group",
                        "overlaps", "kind", "level", "approval", "parameters",
                        "meta", "enabled"):
                self.assertIn(key, row)
        self.assertEqual(self.catalog["write_file"]["level"], "write")
        self.assertTrue(self.catalog["write_file"]["approval"])
        self.assertEqual(self.catalog["read_file"]["kind"], "read")
        self.assertEqual(self.catalog["write_file"]["parallel"], "serial")
        self.assertEqual(self.catalog["search_text"]["parallel"], "parallel-read")
        self.assertTrue(any(item["with"] == "apply_patch"
                            for item in self.catalog["edit_file"]["overlaps"]))

    def test_timeout_and_output_limit_have_code_based_values(self):
        self.assertEqual(self.catalog["get_time"]["timeout_ms"], 1000)
        self.assertEqual(self.catalog["run_command"]["timeout_ms"], 65000)
        self.assertEqual(self.catalog["run_tests"]["timeout_ms"], 610000)
        self.assertEqual(self.catalog["watch"]["timeout_ms"], 35000)
        self.assertEqual(self.catalog["ask_user"]["timeout_ms"], 300000)
        self.assertEqual(self.catalog["read_file"]["output_limit"], 12000)
        self.assertEqual(self.catalog["search_text"]["output_limit"], 9000)
        self.assertEqual(self.catalog["read_output"]["output_limit"], 6500)
        self.assertEqual(self.catalog["recall_context"]["output_limit"], 8000)

    def test_vision_gate_only_view_image(self):
        gated = sorted(name for name, row in self.catalog.items() if row["vision_gate"])
        self.assertEqual(gated, ["view_image"])

    def test_snapshot_covers_checkpointed_file_writers_only(self):
        covered = {name for name, row in self.catalog.items() if row["snapshot"]}
        self.assertEqual(covered, {
            "write_file", "edit_file", "apply_patch", "delete_file", "move_file",
            "download_file", "copy_file", "archive", "screenshot", "capture_window",
            "capture_desktop", "create_docx", "create_xlsx", "create_pptx",
            "edit_docx", "edit_xlsx", "edit_pptx", "export_pdf", "pdf_pages",
        })
        for name in ("list_dir", "read_file", "undo", "template", "run_command",
                     "git_commit", "http_request", "clipboard", "schedule"):
            self.assertFalse(self.catalog[name]["snapshot"], name)

    def test_mutating_flags_match_read_only_contract(self):
        for name in ("list_dir", "read_file", "glob", "web_search", "web_fetch",
                     "read_output", "list_jobs", "view_image", "system_info",
                     "get_time", "ask_user", "list_checkpoints", "diff_view",
                     "env_info", "watch", "notify", "git_inspect", "search_text",
                     "read_document", "diff_document", "recall_context"):
            self.assertFalse(self.catalog[name]["mutating"], name)
        for name in ("write_file", "edit_file", "apply_patch", "delete_file",
                     "move_file", "todo_write", "run_command", "run_python",
                     "run_in_background", "clipboard", "schedule", "git_commit",
                     "git_branch", "git_clone", "http_request", "http_local"):
            self.assertTrue(self.catalog[name]["mutating"], name)

    def test_dependencies_reflect_external_requirements(self):
        self.assertEqual(self.catalog["list_dir"]["dependencies"], [])
        self.assertEqual(self.catalog["read_document"]["dependencies"], [])
        self.assertEqual(self.catalog["run_command"]["dependencies"], ["shell"])
        self.assertEqual(self.catalog["run_python"]["dependencies"], ["python"])
        self.assertEqual(self.catalog["run_tests"]["dependencies"], [])
        self.assertIn("git", self.catalog["git_inspect"]["dependencies"])
        self.assertIn("git", self.catalog["git_commit"]["dependencies"])
        self.assertIn("PIL", self.catalog["screenshot"]["dependencies"])
        self.assertIn("Edge/Chromium", self.catalog["screenshot"]["dependencies"])
        self.assertEqual(self.catalog["export_pdf"]["dependencies"], ["Edge/Chromium"])
        self.assertEqual(self.catalog["env_info"]["dependencies"], [])

    def test_env_info_dependency_probes_cover_new_detection(self):
        probes = set(self.catalog["env_info"]["dependency_probes"])
        for token in ("python", "git", "Chrome", "Edge", "Firefox", "pandoc",
                      "libreoffice", "soffice", "pdftoppm", "pdftotext", "docx",
                      "openpyxl", "pptx", "PIL", "desktop-session", "screenshot",
                      "capture_window", "capture_desktop", "clipboard", "export_pdf"):
            self.assertIn(token, probes)
        for name, row in self.catalog.items():
            if name != "env_info":
                self.assertEqual(row["dependency_probes"], [], name)

    def test_env_info_descriptions_mention_new_probes_without_overclaiming(self):
        row = self.catalog["env_info"]
        for text in (row["desc"], row["desc_en"]):
            for token in ("Chrome/Edge/Firefox", "pandoc/libreoffice/soffice/pdftoppm/pdftotext",
                          "docx/openpyxl/pptx", "Pillow"):
                self.assertIn(token, text)
        for token in ("截图/剪贴板后端", "就绪状态", "不启动浏览器", "不安装", "不联网",
                      "PATH", "60 秒"):
            self.assertIn(token, row["desc"])
        for token in ("screenshot/clipboard backends", "readiness", "does not launch browsers",
                      "install anything", "use the network", "PATH", "Cached 60s"):
            self.assertIn(token, row["desc_en"])

    def test_read_level_catalog_also_carries_metadata(self):
        rows = {row["name"]: row for row in tools.catalog("read")}
        for name in ("read_file", "write_file", "run_command", "recall_context"):
            self.assertIn("timeout_ms", rows[name])
            self.assertIn("vision_gate", rows[name])

    def test_copy_file_observes_every_destination_alias(self):
        for key in ("destination", "dest", "dest_path"):
            fields = dict(tool_metadata.effect_paths("copy_file", {"path": "src.txt", key: "dst.txt"}))
            self.assertEqual(fields[key], "dst.txt", key)


if __name__ == "__main__":
    unittest.main()
