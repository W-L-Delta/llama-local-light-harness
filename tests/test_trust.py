# -*- coding: utf-8 -*-
"""信任策略与自动判定的单元测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from trust import TRUST_LEVELS, trust_judge, trust_policy  # noqa: E402


class TrustPolicyTest(unittest.TestCase):
    def test_default_standard(self):
        pol = trust_policy({}, "base")
        self.assertEqual(pol["level"], "standard")
        self.assertEqual(pol["ask"], "kind")
        # 标准档：每工具各自的每轮上限
        self.assertEqual(pol["limits"]["read"], 15)
        self.assertEqual(pol["limits"]["write"], 4)
        self.assertEqual(pol["limits"]["shell"], 2)
        self.assertFalse(pol["explicit"])

    def test_explicit_level(self):
        values = {"gpu": {"trust": "conservative"}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["ask"], "always")
        self.assertEqual(pol["limits"]["read"], 5)
        self.assertEqual(pol["limits"]["delete"], 0, "保守级：删除每次都问")
        self.assertEqual(pol["limits"]["shell"], 0, "保守级：执行命令每次都问")
        self.assertTrue(pol["explicit"])

    def test_custom_reads_per_tool_limits(self):
        values = {"gpu": {"trust": "custom", "trust_ask": "risk",
                          "limit_read": "40", "limit_shell": "0"}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["ask"], "risk")
        self.assertEqual(pol["limits"]["read"], 40)
        self.assertEqual(pol["limits"]["shell"], 0)
        self.assertEqual(pol["limits"]["write"], 4, "没写的工具回落标准值")

    def test_custom_clamps_limits(self):
        values = {"gpu": {"trust": "custom", "trust_ask": "kind",
                          "limit_read": "99999", "limit_write": "-1", "limit_edit": "-9"}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["limits"]["read"], 999, "上限夹到 999")
        self.assertEqual(pol["limits"]["write"], -1, "-1 = 不限，保留")
        self.assertEqual(pol["limits"]["edit"], -1, "比 -1 更小也夹到 -1")

    def test_custom_bad_ask_falls_back(self):
        values = {"gpu": {"trust": "custom", "trust_ask": "nope"}}
        pol = trust_policy(values, "base")
        self.assertEqual(pol["ask"], "kind")
        self.assertEqual(pol["limits"]["read"], 15)

    def test_unknown_level_falls_back(self):
        self.assertEqual(trust_policy({"gpu": {"trust": "wat"}}, "base")["level"], "standard")

    def test_levels_complete(self):
        self.assertEqual(set(TRUST_LEVELS), {"conservative", "standard", "lenient", "custom"})


class TrustJudgeTest(unittest.TestCase):
    def test_no_tools_conservative(self):
        r = trust_judge({"has_tools": False}, 5 * 1024**3, "Q4_K_M", "qwen", "Qwen-7B.gguf")
        self.assertEqual(r["level"], "conservative")
        self.assertFalse(r["lenient_ok"])
        self.assertTrue(any("工具调用" in x for x in r["reasons"]))

    def test_small_model_conservative(self):
        # 2 GiB Q4 ≈ 3.7B → <4B
        r = trust_judge({"has_tools": True}, 2 * 1024**3, "Q4_K_M", "qwen", "Qwen-4B.gguf")
        self.assertEqual(r["level"], "conservative")
        self.assertLess(r["params_b"], 4)

    def test_large_known_standard_and_lenient_ok(self):
        # 6 GiB Q4 ≈ 11B
        r = trust_judge({"has_tools": True}, 6 * 1024**3, "Q4_K_M", "qwen", "Qwen-14B.gguf")
        self.assertEqual(r["level"], "standard")
        self.assertTrue(r["lenient_ok"])
        self.assertGreaterEqual(r["params_b"], 10)

    def test_unknown_family_no_lenient(self):
        r = trust_judge({"has_tools": True}, 6 * 1024**3, "Q4_K_M", "other", "foo.gguf")
        self.assertEqual(r["level"], "standard")
        self.assertFalse(r["lenient_ok"])


if __name__ == "__main__":
    unittest.main()
