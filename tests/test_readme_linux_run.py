# -*- coding: utf-8 -*-
"""守卫：README 的「装完」块必须走 systemd 个人单元（L-13）。

背景：安装器装的是 `tlh-server` 个人单元，README 却让手工
`./scripts/start-llama.sh` 起服务 —— 照做就是「systemd 管着 + 手动又拉一份」，
正是 L-02 的 activating / 抢端口现场。中英两份都要守住。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZH = (ROOT / "README.md").read_text(encoding="utf-8")
EN = (ROOT / "README.en.md").read_text(encoding="utf-8")


def _block(text: str, marker: str) -> str:
    m = re.search(re.escape(marker) + r"\n\n```bash\n(.*?)```", text, re.S)
    return m.group(1) if m else ""


class ReadmeLinuxRunTest(unittest.TestCase):
    def test_chinese_block_uses_systemd(self):
        block = _block(ZH, "装完：")
        self.assertTrue(block, "README.md 里找不到「装完：」代码块")
        self.assertIn("systemctl --user start tlh-server", block)
        self.assertIn("open-panel.sh", block)
        self.assertNotIn("./scripts/start-llama.sh", block,
                         "装完块不能再教用户手动起服务（会和 tlh-server 单元抢端口）")

    def test_english_block_uses_systemd(self):
        block = _block(EN, "After installing:")
        self.assertTrue(block, "README.en.md 里找不到 After installing 代码块")
        self.assertIn("systemctl --user start tlh-server", block)
        self.assertIn("open-panel.sh", block)
        self.assertNotIn("./scripts/start-llama.sh", block,
                         "the after-install block must not start the service manually")

    def test_daily_entry_points_mention_systemd(self):
        # 「日常只用 …」那两行也要把脚本降级为排障入口
        self.assertIn("systemctl --user", ZH)
        self.assertIn("systemctl --user", EN)
        self.assertIn("只在没有 systemd", ZH)
        self.assertIn("only for sessions without systemd", EN)


if __name__ == "__main__":
    unittest.main()
