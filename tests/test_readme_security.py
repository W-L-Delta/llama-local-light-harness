# -*- coding: utf-8 -*-
"""安全模型节（审计 S5/§2.1，W1-23）：README 精简后详细内容在 docs/USAGE.md。

这些是产品对外的安全承诺；代码改了而文档没跟上（或反过来）都是缺陷。
中英 README 都必须指向 docs/USAGE.md，详细安全模型不能丢失。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README_ZH = (ROOT / "README.md").read_text(encoding="utf-8")
README_EN = (ROOT / "README.en.md").read_text(encoding="utf-8")
USAGE = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")


def _section(text, heading):
    start = text.index(heading)
    rest = text[start:]
    nxt = re.search(r"\n## ", rest)
    return rest[: nxt.start()] if nxt else rest


class SecuritySectionTest(unittest.TestCase):
    def setUp(self):
        self.zh = _section(USAGE, "### 安全模型（v0.3）")

    def test_both_readmes_point_to_usage_docs(self):
        self.assertIn("docs/USAGE.md", README_ZH)
        self.assertIn("docs/USAGE.md", README_EN)

    def test_security_section_is_present(self):
        self.assertGreater(len(self.zh), 300)

    def test_same_facts_present(self):
        pairs = [
            ("回环", "回环"), ("Origin", "Origin"), ("token", "token"),
            ("full", "full"), ("baseUpdatedAt", "baseUpdatedAt"),
            ("428", "428"), ("409", "409"), ("审计", "审计"),
            ("错误号", "错误号"), ("凭据", "凭据"),
        ]
        for needle, label in pairs:
            self.assertIn(needle, self.zh, f"安全模型缺少 {label}")

    def test_no_images_in_security_section(self):
        self.assertNotIn("![", self.zh)


class ReadmeContextDocsTest(unittest.TestCase):
    """README 的工具计数/上下文说明：能力工具 23 + 1 个 meta 工具，不能只写旧口径。"""

    def test_readmes_show_capability_plus_meta_tools_and_context_panel(self):
        self.assertIn("23 个能力工具", README_ZH)
        self.assertIn("`recall_context`", README_ZH)
        self.assertIn("上下文", README_ZH)
        self.assertIn("23 capability tools", README_EN)
        self.assertIn("`recall_context`", README_EN)
        self.assertIn("Context panel", README_EN)


if __name__ == "__main__":
    unittest.main()
