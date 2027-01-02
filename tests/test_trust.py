# -*- coding: utf-8 -*-
"""信任策略与自动判定的单元测试（设计 §6：T1–T4 + 自定义）。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from trust import (TRUST_LEVELS, apply_trust_update, recommend_from_params,
                   trust_judge, trust_policy)  # noqa: E402


class TrustPolicyTest(unittest.TestCase):
    def test_default_t2(self):
        pol = trust_policy({}, "base")
        self.assertEqual(pol["level"], "t2")
        self.assertEqual(pol["limits"]["read_file"], 8)
        self.assertEqual(pol["limits"]["write_file"], 2)
        self.assertEqual(pol["limits"]["run_command"], 0)
        self.assertEqual(pol["limits"]["ask_user"], 2)
        self.assertEqual(pol["limits"]["recall_context"], 12)
        self.assertFalse(pol["explicit"])

    def test_explicit_t3(self):
        pol = trust_policy({"gpu": {"trust": "t3"}}, "base")
        self.assertEqual(pol["level"], "t3")
        self.assertEqual(pol["limits"]["read_file"], 25)
        self.assertEqual(pol["limits"]["write_file"], 15)
        self.assertEqual(pol["limits"]["run_command"], 8)
        self.assertEqual(pol["limits"]["capture_desktop"], 2)
        self.assertTrue(pol["explicit"])

    def test_legacy_aliases(self):
        for old, new in (("conservative", "t1"), ("standard", "t2"), ("lenient", "t3")):
            self.assertEqual(trust_policy({"gpu": {"trust": old}}, "base")["level"], new)

    def test_suggestion_used_when_missing(self):
        self.assertEqual(trust_policy({}, "base", suggested="t4")["level"], "t4")
        self.assertEqual(trust_policy({}, "base", suggested="wat")["level"], "t2")

    def test_custom_reads_overrides_against_base(self):
        values = {"gpu": {"trust": "custom", "trust_base": "t3",
                          "trust_overrides": '{"read_file":40,"run_command":0}'}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["level"], "custom")
        self.assertEqual(pol["base"], "t3")
        self.assertEqual(pol["limits"]["read_file"], 40)
        self.assertEqual(pol["limits"]["run_command"], 0)
        self.assertEqual(pol["limits"]["write_file"], 15, "未覆盖的项目沿用基准")
        self.assertEqual(pol["overrides"], {"read_file": 40, "run_command": 0})

    def test_custom_legacy_limits_fallback(self):
        values = {"gpu": {"trust": "custom", "limit_read_file": "40",
                          "limit_run_command": "0"}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["base"], "t2")
        self.assertEqual(pol["limits"]["read_file"], 40)
        self.assertEqual(pol["limits"]["run_command"], 0)
        self.assertEqual(pol["limits"]["write_file"], 2, "没写的工具回落 T2 基准")

    def test_custom_clamps_counts(self):
        values = {"gpu": {"trust": "custom", "trust_base": "t2",
                          "trust_overrides": '{"read_file":99999,"write_file":-1}'}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["limits"]["read_file"], 999)
        self.assertEqual(pol["limits"]["write_file"], 0, "负数夹到 0，不提供不限")

    def test_unknown_level_falls_back(self):
        self.assertEqual(trust_policy({"gpu": {"trust": "wat"}}, "base")["level"], "t2")

    def test_levels_complete(self):
        self.assertEqual(set(TRUST_LEVELS), {"t1", "t2", "t3", "t4", "custom"})


class TrustApplyTest(unittest.TestCase):
    def test_custom_update_writes_base_and_overrides(self):
        values = {"gpu": {}}
        update = {}
        ok = apply_trust_update({"trust": "custom", "trust_base": "t3",
                                 "limits": {"read_file": 40, "write_file": 15}},
                                values, "base", update)
        self.assertTrue(ok)
        self.assertEqual(update["trust"], "custom")
        self.assertEqual(update["trust_base"], "t3")
        self.assertEqual(update["trust_overrides"], '{"read_file":40}')

    def test_max_rounds_per_card(self):
        update = {}
        ok = apply_trust_update({"max_rounds": 777}, {}, "base", update)
        self.assertTrue(ok)
        self.assertEqual(update["max_rounds"], "777")
        for bad in (0, 1000, "abc", True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                apply_trust_update({"max_rounds": bad}, {}, "base", {})

    def test_legacy_trust_limits_payload_is_accepted_as_overrides(self):
        update = {}
        apply_trust_update({"trust": "custom", "trust_base": "t2",
                            "trust_limits": {"read_file": 20, "write_file": 2}},
                           {}, "base", update)
        self.assertEqual(update["trust_overrides"], '{"read_file":20}')

    def test_invalid_trust_rejected_without_update(self):
        update = {}
        with self.assertRaises(ValueError):
            apply_trust_update({"trust": "conservative?"}, {}, "base", update)
        self.assertEqual(update, {})


class TrustJudgeTest(unittest.TestCase):
    def _judge(self, params_b, quant="Q4_K_M", has_tools=True):
        from core.recommend import quant_bpp
        size = int(params_b * quant_bpp(quant) * 1e9)
        return trust_judge({"has_tools": has_tools}, size, quant, "qwen", "M.gguf")

    def test_bands(self):
        cases = ((8, "t1", 12), (9, "t2", 24), (30, "t3", 50),
                 (150, "t3", 50), (200, "t4", 100))
        for params, level, rounds in cases:
            with self.subTest(params=params):
                r = self._judge(params)
                self.assertEqual(r["level"], level)
                self.assertEqual(r["max_rounds"], rounds)

    def test_quant_decides_band(self):
        # 30B Q2 → E≈16.5 → T2/24；150B Q3 → E≈120 → T3/50；400B Q2 → E≈220 → T4/100
        cases = ((30, "Q2_K", "t2", 24), (150, "Q3_K_M", "t3", 50),
                 (400, "Q2_K", "t4", 100))
        for params, quant, level, rounds in cases:
            with self.subTest(params=params, quant=quant):
                r = self._judge(params, quant)
                self.assertEqual(r["level"], level)
                self.assertEqual(r["max_rounds"], rounds)

    def test_no_tools_cautious(self):
        r = self._judge(7, has_tools=False)
        self.assertEqual(r["level"], "t1")
        self.assertEqual(r["max_rounds"], 12)
        self.assertTrue(any("工具调用" in x for x in r["reasons"]))

    def test_quant_factors(self):
        for quant, factor in (("Q2_K", 0.55), ("Q3_K_M", 0.80), ("Q4_K_M", 1.0),
                              ("Q5_K_M", 1.03), ("Q6_K", 1.06), ("Q8_0", 1.10),
                              ("F16", 1.10)):
            with self.subTest(quant=quant):
                rec = recommend_from_params(20, quant)
                self.assertAlmostEqual(rec["e_score"], 20 * factor, places=1)

    def test_missing_params_fallback(self):
        with mock.patch("trust.quant_bpp", return_value=0.58):
            r = trust_judge({"has_tools": True}, 0, "", "", "")
        self.assertEqual(r["level"], "t2")
        self.assertEqual(r["max_rounds"], 24)


if __name__ == "__main__":
    unittest.main()
