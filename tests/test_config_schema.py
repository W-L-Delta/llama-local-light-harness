# -*- coding: utf-8 -*-
"""模型卡 schemaVersion 与旧信任/限额的显式迁移。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import config_schema as cs  # noqa: E402


class ConfigSchemaCase(unittest.TestCase):
    def test_legacy_trust_and_limit_fields_migrate_to_new_card(self):
        values = {"gpu": {"trust": "lenient", "trust_ask": "risk", "max_rounds": "50"}}
        plan = cs.plan_card_migrations(values, ["base"])
        self.assertEqual(plan["gpu"]["trust"], "t3")
        self.assertEqual(plan["gpu"]["schema_version"], "2")
        self.assertEqual(plan["gpu"]["trust_ask"], "")
        self.assertEqual(cs.card_schema_version(values, "base"), 1)
        self.assertTrue(cs.card_schema_record(values, "base")["needsMigration"])

    def test_custom_legacy_limits_become_overrides(self):
        values = {"gpu": {"trust": "custom", "limit_read_file": "20",
                          "limit_run_command": "0", "limit_bad": "x"}}
        plan = cs.plan_card_migrations(values, ["base"])
        self.assertEqual(plan["gpu"]["trust_base"], "t2")
        self.assertEqual(json.loads(plan["gpu"]["trust_overrides"]),
                         {"read_file": 20, "run_command": 0})
        self.assertNotIn("limit_read_file", plan["gpu"])
        self.assertIn("limit_*→trust_overrides", " ".join(cs.migration_notes(values, ["base"])))

    def test_existing_overrides_are_not_rebuilt(self):
        values = {"gpu": {"trust": "custom", "trust_base": "t4",
                          "trust_overrides": '{"read_file":5}', "limit_read_file": "20"}}
        plan = cs.plan_card_migrations(values, ["base"])
        self.assertNotIn("trust_overrides", plan["gpu"])
        self.assertNotIn("trust_base", plan["gpu"])

    def test_migrate_applies_with_backup_and_idempotent(self):
        values = {"gpu": {"trust": "conservative"}}
        calls = []
        out = cs.migrate_cards(values, ["base"],
                               backup_fn=lambda: calls.append("backup"),
                               update_fn=lambda plan: calls.append(plan))
        self.assertTrue(out["changed"])
        self.assertEqual(calls[0], "backup")
        self.assertEqual(calls[1]["gpu"]["trust"], "t1")
        values["gpu"].update(calls[1]["gpu"])
        self.assertFalse(cs.migrate_cards(values, ["base"],
                                          update_fn=lambda plan: calls.append(plan))["changed"])
        self.assertEqual(cs.card_schema_version(values, "base"), 2)
        self.assertFalse(cs.card_schema_record(values, "base")["needsMigration"])

    def test_base_and_named_card_sections(self):
        values = {"gpu": {"trust": "standard"}, "qwen": {"trust": "custom", "trust_base": "lenient"}}
        plan = cs.plan_card_migrations(values, ["base", "qwen"])
        self.assertEqual(plan["gpu"]["trust"], "t2")
        self.assertEqual(plan["qwen"]["trust_base"], "t3")
        self.assertEqual(set(plan), {"gpu", "qwen"})

    def test_unknown_or_future_versions_fail_visibly(self):
        values = {"gpu": {"schema_version": "future"}}
        self.assertEqual(cs.card_schema_version(values, "base"), 1)
        values = {"gpu": {"schema_version": "9"}}
        self.assertEqual(cs.card_schema_version(values, "base"), 9)
        self.assertFalse(cs.card_schema_record(values, "base")["needsMigration"])
        self.assertFalse(cs.card_schema_record(values, "base")["compatible"])


if __name__ == "__main__":
    unittest.main()
