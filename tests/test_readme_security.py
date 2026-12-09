# -*- coding: utf-8 -*-
"""README 安全模型节（审计 S5/§2.1，W1-23）：中英必须覆盖同一组事实。

这些是产品对外的安全承诺；代码改了而文档没跟上（或反过来）都是缺陷。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZH = (ROOT / "README.md").read_text(encoding="utf-8")
EN = (ROOT / "README.en.md").read_text(encoding="utf-8")


def _section(text, heading):
    start = text.index(heading)
    rest = text[start:]
    nxt = re.search(r"\n## ", rest)
    return rest[: nxt.start()] if nxt else rest


class SecuritySectionTest(unittest.TestCase):
    def setUp(self):
        self.zh = _section(ZH, "### 安全模型（v0.3）")
        self.en = _section(EN, "### Security model (v0.3)")

    def test_both_readmes_have_the_section(self):
        self.assertGreater(len(self.zh), 300)
        self.assertGreater(len(self.en), 300)

    def test_bullets_are_one_to_one(self):
        self.assertEqual(self.zh.count("\n- **"), self.en.count("\n- **"))

    def test_same_facts_on_both_sides(self):
        pairs = [
            ("回环", "Loopback"), ("Origin", "Origin"), ("token", "token"),
            ("full", "full"), ("baseUpdatedAt", "baseUpdatedAt"),
            ("428", "428"), ("409", "409"), ("审计", "audit"),
            ("错误号", "error id"), ("凭据", "credentials"),
        ]
        for zh_word, en_word in pairs:
            self.assertIn(zh_word, self.zh, f"中文安全模型缺少 {zh_word}")
            self.assertIn(en_word, self.en, f"英文安全模型缺少 {en_word}")

    def test_no_images_in_security_sections(self):
        self.assertNotIn("![", self.zh)
        self.assertNotIn("![", self.en)


if __name__ == "__main__":
    unittest.main()
