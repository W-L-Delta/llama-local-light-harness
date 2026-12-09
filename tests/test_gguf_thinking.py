# -*- coding: utf-8 -*-
"""思考模式能力探测（W2-02）：按 chat template 判定，不按模型名写死。

四种真实模板：
* Qwen4：`reasoning_effort not in ('xhigh','high','low','off')` → 四档
* Qwen3.5：只有 `enable_thinking` → off/on
* 两者都有 → 只走 reasoning_effort（不混发，W2-06）
* 都没有 → 不支持（UI 置灰）
"""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.gguf import gguf_meta, thinking_capability  # noqa: E402


class CapabilityTest(unittest.TestCase):
    def test_qwen4_four_levels(self):
        tpl = ("{% if reasoning_effort is defined and reasoning_effort not in "
               "('xhigh','high','low','off') %}...{% endif %}")
        cap = thinking_capability(tpl)
        self.assertEqual(cap["thinking_kwarg"], "reasoning_effort")
        self.assertEqual(cap["thinking_levels"], ["xhigh", "high", "low", "off"])
        self.assertTrue(cap["thinking_auto"])

    def test_custom_effort_set_from_template(self):
        cap = thinking_capability("{% if reasoning_effort in ('low','medium','high') %}x{% endif %}")
        self.assertEqual(cap["thinking_levels"], ["low", "medium", "high"])

    def test_boolean_template(self):
        cap = thinking_capability("{% if enable_thinking %}...{% endif %}")
        self.assertEqual(cap["thinking_kwarg"], "enable_thinking")
        self.assertEqual(cap["thinking_levels"], ["off", "on"])

    def test_both_variables_use_effort_only(self):
        cap = thinking_capability(
            "{% if reasoning_effort %}e{% endif %}{% if enable_thinking %}t{% endif %}")
        self.assertEqual(cap["thinking_kwarg"], "reasoning_effort")
        self.assertNotIn("enable_thinking", cap["thinking_kwarg"])

    def test_unsupported_template(self):
        for tpl in ("", "{% for m in messages %}{{ m.content }}{% endfor %}", None):
            cap = thinking_capability(tpl)
            self.assertEqual(cap["thinking_kwarg"], "")
            self.assertEqual(cap["thinking_levels"], [])
            self.assertFalse(cap["thinking_auto"])

    def test_defaults_on_missing_meta(self):
        meta = gguf_meta("")
        self.assertEqual(meta["thinking_levels"], [])
        self.assertEqual(meta["thinking_kwarg"], "")


class RealModelTest(unittest.TestCase):
    MODEL = Path(os.environ.get("TLH_TEST_GGUF")
                 or r"C:\Temp\Qwen4-35B-A3B\Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf")

    @unittest.skipUnless(MODEL.exists(), "没有 Qwen4 GGUF（可设 TLH_TEST_GGUF）")
    def test_qwen4_gguf_reports_effort(self):
        meta = gguf_meta(str(self.MODEL))
        self.assertEqual(meta["thinking_kwarg"], "reasoning_effort", meta["thinking_levels"])
        self.assertIn("off", meta["thinking_levels"])
        self.assertIn("high", meta["thinking_levels"])


if __name__ == "__main__":
    unittest.main()
