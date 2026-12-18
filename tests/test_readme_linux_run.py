# -*- coding: utf-8 -*-
"""守卫：README 的 Linux 快速开始与 docs/INSTALL 的「装完」块必须走 systemd 个人单元（L-13）。

背景：安装器装的是 `tlh-server` 个人单元，旧 README 却让手工 `./scripts/start-llama.sh`
起服务 —— 照做就是「systemd 管着 + 手动又拉一份」。README 精简后详细步骤迁到
docs/INSTALL.md，中英 README 的 Linux 快速开始都要保留 systemd 入口。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZH = (ROOT / "README.md").read_text(encoding="utf-8")
EN = (ROOT / "README.en.md").read_text(encoding="utf-8")
INSTALL = (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")


def _linux_bash_block(text: str) -> str:
    start = re.search(r"^### Linux.*$", text, re.M)
    if not start:
        return ""
    rest = text[start.start():]
    m = re.search(r"```bash\n(.*?)```", rest, re.S)
    return m.group(1) if m else ""


def _block(text: str, marker: str) -> str:
    m = re.search(re.escape(marker) + r"\n\n```bash\n(.*?)```", text, re.S)
    return m.group(1) if m else ""


class ReadmeLinuxRunTest(unittest.TestCase):
    def test_chinese_readme_linux_block_uses_systemd(self):
        block = _linux_bash_block(ZH)
        self.assertTrue(block, "README.md 里找不到 Linux 的 bash 代码块")
        self.assertIn("systemctl --user start tlh-server", block)
        self.assertIn("open-panel.sh", block)
        self.assertNotIn("./scripts/start-llama.sh", block,
                         "Linux 快速开始不能再教用户手动起服务（会和 tlh-server 单元抢端口）")

    def test_english_readme_linux_block_uses_systemd(self):
        block = _linux_bash_block(EN)
        self.assertTrue(block, "README.en.md 里找不到 Linux 的 bash 代码块")
        self.assertIn("systemctl --user start tlh-server", block)
        self.assertIn("open-panel.sh", block)
        self.assertNotIn("./scripts/start-llama.sh", block,
                         "the Linux quick start must not start the service manually")

    def test_detailed_linux_guide_keeps_systemd_guidance(self):
        # 旧 README 的「装完：」详细步骤已迁到 docs/INSTALL.md；两处都要保留 systemd 语义。
        block = _block(INSTALL, "装完：")
        self.assertTrue(block, "docs/INSTALL.md 里找不到「装完：」代码块")
        self.assertIn("systemctl --user start tlh-server", block)
        self.assertIn("open-panel.sh", block)
        self.assertNotIn("./scripts/start-llama.sh", block)
        self.assertIn("只在没有 systemd", INSTALL)
        self.assertIn("systemctl --user", ZH)
        self.assertIn("systemctl --user", EN)


if __name__ == "__main__":
    unittest.main()
