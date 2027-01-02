# -*- coding: utf-8 -*-
"""工具关系元数据：重叠提示对称、引用有效，互斥组校验 fail-closed。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools_catalog as tc  # noqa: E402
from core import tool_relations as tr  # noqa: E402


class ToolRelationsCase(unittest.TestCase):
    def test_overlaps_are_symmetric_and_reference_existing_tools(self):
        names = {t["name"] for t in tc.TOOLS}
        for name, rows in tr.all_overlaps().items():
            self.assertIn(name, names)
            for row in rows:
                self.assertIn(row["with"], names)
                self.assertTrue(row["reason"])
                back = tr.overlaps_for(row["with"])
                self.assertTrue(any(x["with"] == name for x in back),
                                f"{name} ↔ {row['with']} 必须双向")

    def test_catalog_and_surface_records_include_relation_fields(self):
        row = next(x for x in tc.catalog("read") if x["name"] == "edit_file")
        self.assertTrue(any(x["with"] == "apply_patch" for x in row["overlaps"]))
        self.assertEqual(row["exclusive_group"], "")
        surf = next(x for x in tc.surface_records() if x["name"] == "edit_file")
        self.assertTrue(surf["overlaps"])
        self.assertIn("exclusive_group", surf)

    def test_validate_catches_unknown_overlap_and_bad_group(self):
        bad = [{"name": "a", "overlaps": [{"with": "ghost", "reason": "x"}]}]
        self.assertTrue(tr.validate_relations(bad))
        bad = [{"name": "a", "exclusive_group": "g"},
               {"name": "b", "exclusive_group": "g"}]
        self.assertEqual(tr.validate_relations(bad), [])
        bad = [{"name": "a", "exclusive_group": "g"}]
        self.assertTrue(tr.validate_relations(bad))


if __name__ == "__main__":
    unittest.main()
