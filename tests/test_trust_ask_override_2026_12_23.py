# -*- coding: utf-8 -*-
"""旧 trust_ask 只保留兼容，不再参与策略或写入。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from trust import trust_policy  # noqa: E402


class LegacyAskIgnoredTest(unittest.TestCase):
    def test_policy_ignores_old_ask(self):
        values = {"gpu": {"trust": "t3", "trust_ask": "never"}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["level"], "t3")
        self.assertEqual(pol["ask"], "quota")
        self.assertEqual(pol["limits"]["run_command"], 8)

    def test_ask_only_update_is_rejected(self):
        with mock.patch.object(ctl, "parse_conf", return_value={}), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]), \
             mock.patch.object(ctl, "update_conf") as upd:
            with self.assertRaises(ValueError):
                ctl.set_trust({"model": "base", "ask": "risk"})
        upd.assert_not_called()

    def test_set_trust_no_longer_writes_ask(self):
        with mock.patch.object(ctl, "parse_conf", return_value={"gpu": {}}), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]), \
             mock.patch.object(ctl, "backup_conf"), \
             mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "log"):
            ctl.set_trust({"model": "base", "trust": "t4", "tools_level": "read"})
        self.assertEqual(upd.call_args[0][0], {"gpu": {"trust": "t4", "tools_level": "read"}})

    def test_custom_update_writes_base_and_overrides(self):
        with mock.patch.object(ctl, "parse_conf", return_value={"gpu": {}}), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]), \
             mock.patch.object(ctl, "backup_conf"), \
             mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "log"):
            ctl.set_trust({"model": "base", "trust": "custom", "trust_base": "t3",
                           "limits": {"read_file": 40, "write_file": 15}})
        self.assertEqual(upd.call_args[0][0], {
            "gpu": {"trust": "custom", "trust_base": "t3",
                    "trust_overrides": '{"read_file":40}'},
        })


if __name__ == "__main__":
    unittest.main()
