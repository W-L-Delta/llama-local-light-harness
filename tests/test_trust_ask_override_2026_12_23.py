# -*- coding: utf-8 -*-
"""询问策略独立于信任等级（控制台把「询问」下拉放到自定义档外面）。

- trust_policy：任何等级都优先读卡上的 trust_ask 覆盖；等级只决定限额。
- set_trust：支持只改 ask（不动等级/限额）、预设档带 ask 覆盖、切预设档不带 ask 时
  回到该档默认（不沿用旧覆盖值）；custom 默认 kind 的旧行为不变。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
from trust import trust_policy  # noqa: E402


class TrustPolicyAskOverrideTest(unittest.TestCase):
    def test_standard_override_keeps_standard_limits(self):
        pol = trust_policy({"gpu": {"trust": "standard", "trust_ask": "risk"}}, "base")
        self.assertEqual(pol["level"], "standard")
        self.assertEqual(pol["ask"], "risk")
        self.assertEqual(pol["limits"]["read_file"], 15, "覆盖 ask 不应改标准档限额")
        self.assertEqual(pol["limits"]["run_command"], 2)

    def test_conservative_override_keeps_conservative_limits(self):
        pol = trust_policy({"gpu": {"trust": "conservative", "trust_ask": "never"}}, "base")
        self.assertEqual(pol["ask"], "never")
        self.assertEqual(pol["limits"]["delete_file"], 0)
        self.assertEqual(pol["limits"]["run_command"], 0)
        self.assertEqual(pol["limits"]["read_file"], 5)

    def test_preset_default_still_used_without_override(self):
        self.assertEqual(trust_policy({"gpu": {"trust": "conservative"}}, "base")["ask"], "always")
        self.assertEqual(trust_policy({"gpu": {"trust": "standard"}}, "base")["ask"], "kind")
        self.assertEqual(trust_policy({"gpu": {"trust": "lenient"}}, "base")["ask"], "risk")

    def test_invalid_override_falls_back_to_preset_default(self):
        self.assertEqual(
            trust_policy({"gpu": {"trust": "conservative", "trust_ask": "nope"}}, "base")["ask"],
            "always")

    def test_custom_reads_override_and_per_tool_limits(self):
        pol = trust_policy({"gpu": {"trust": "custom", "trust_ask": "risk",
                                   "limit_read_file": "40"}}, "base")
        self.assertEqual(pol["ask"], "risk")
        self.assertEqual(pol["limits"]["read_file"], 40)

    def test_custom_bad_ask_falls_back_kind(self):
        self.assertEqual(
            trust_policy({"gpu": {"trust": "custom", "trust_ask": "nope"}}, "base")["ask"], "kind")


class SetTrustAskTest(unittest.TestCase):
    def _base_store(self, trust="standard", ask=None):
        gpu = {"trust": trust}
        if ask is not None:
            gpu["trust_ask"] = ask
        return {"models": {"active": "base"}, "model": {"model": "m.gguf"}, "gpu": gpu}

    def _call(self, payload, store):
        def update_conf(upd):
            for sec, vals in upd.items():
                store.setdefault(sec, {}).update(vals)

        with mock.patch.object(ctl, "parse_conf", side_effect=lambda: store), \
             mock.patch.object(ctl, "all_roles", return_value={"base": {}}), \
             mock.patch.object(ctl, "backup_conf"), \
             mock.patch.object(ctl, "update_conf", side_effect=update_conf) as upd, \
             mock.patch.object(ctl, "log"):
            res = ctl.set_trust(payload)
        return res, upd

    def test_ask_only_update_does_not_change_level_or_limits(self):
        store = self._base_store("standard", "kind")
        res, upd = self._call({"model": "base", "ask": "risk"}, store)
        self.assertEqual(upd.call_args[0][0], {"gpu": {"trust_ask": "risk"}})
        self.assertEqual(store["gpu"]["trust"], "standard")
        self.assertEqual(res["ask"], "risk")
        self.assertEqual(res["level"], "standard")
        self.assertEqual(res["limits"]["read_file"], 15)

    def test_preset_with_explicit_ask_saves_override(self):
        store = self._base_store("standard")
        res, upd = self._call({"model": "base", "trust": "conservative", "ask": "risk"}, store)
        self.assertEqual(upd.call_args[0][0],
                         {"gpu": {"trust": "conservative", "trust_ask": "risk"}})
        self.assertEqual(res["ask"], "risk")
        self.assertEqual(res["limits"]["read_file"], 5, "保守档限额")
        self.assertEqual(store["gpu"]["trust_ask"], "risk")

    def test_preset_without_ask_resets_to_preset_default(self):
        store = self._base_store("standard", "risk")
        res, upd = self._call({"model": "base", "trust": "conservative"}, store)
        self.assertEqual(upd.call_args[0][0],
                         {"gpu": {"trust": "conservative", "trust_ask": "always"}})
        self.assertEqual(res["ask"], "always", "切保守档不沿用旧的只问高危覆盖")
        res, _ = self._call({"model": "base", "trust": "lenient"}, store)
        self.assertEqual(res["ask"], "risk")
        self.assertEqual(store["gpu"]["trust_ask"], "risk")

    def test_custom_default_ask_and_limits_unchanged(self):
        store = self._base_store("standard")
        res, upd = self._call({"model": "base", "trust": "custom",
                              "limits": {"read_file": 40, "run_command": 0}}, store)
        update = upd.call_args[0][0]["gpu"]
        self.assertEqual(update["trust"], "custom")
        self.assertEqual(update["trust_ask"], "kind")
        self.assertEqual(update["limit_read_file"], "40")
        self.assertEqual(update["limit_run_command"], "0")
        self.assertEqual(update["limit_write_file"], "4", "未指定的工具回落标准限额")
        self.assertEqual(res["ask"], "kind")
        self.assertEqual(res["limits"]["read_file"], 40)

    def test_custom_with_explicit_ask_still_saved(self):
        store = self._base_store("standard")
        res, _ = self._call({"model": "base", "trust": "custom", "ask": "never"}, store)
        self.assertEqual(res["ask"], "never")
        self.assertEqual(store["gpu"]["trust_ask"], "never")

    def test_invalid_ask_rejected_without_writes(self):
        for payload in ({"model": "base", "ask": "sometimes"},
                        {"model": "base", "trust": "standard", "ask": "bogus"},
                        {"model": "base", "trust": "custom", "ask": "bogus"}):
            store = self._base_store("standard")
            with self.assertRaises(ValueError):
                self._call(payload, store)
            self.assertEqual(store["gpu"], {"trust": "standard"}, payload)

    def test_empty_payload_still_rejected(self):
        with self.assertRaises(ValueError):
            self._call({"model": "base"}, self._base_store("standard"))


if __name__ == "__main__":
    unittest.main()
