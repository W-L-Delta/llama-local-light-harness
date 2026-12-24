# -*- coding: utf-8 -*-
"""v0.3.1 发布文档守卫：版本一致、致谢、双语截图、公开文本不使用身份化措辞。"""
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_build  # noqa: E402

README_ZH = (ROOT / "README.md").read_text(encoding="utf-8")
README_EN = (ROOT / "README.en.md").read_text(encoding="utf-8")
ACK = (ROOT / "ACKNOWLEDGEMENTS.md").read_text(encoding="utf-8")
INSTALL = (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")
NOTES = (ROOT / "docs" / "release-notes-v0.3.1.md").read_text(encoding="utf-8")
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
_TERM = "\u7528\u6237"  # 公开仓库文本禁止的身份化词；用转义避免本测试本身命中
_TEXT_SUFFIXES = {".md", ".py", ".js", ".cjs", ".mjs", ".css", ".html", ".cs", ".ps1", ".sh",
                  ".ini", ".toml", ".json", ".yml", ".yaml", ".txt"}


def _tracked_text_files():
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             cwd=str(ROOT), capture_output=True, check=True)
        names = out.stdout.decode("utf-8", "replace").split("\0")
    except Exception:  # noqa: BLE001 - 无 git 时退回目录扫描
        names = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if p.is_file()]
    for name in names:
        if not name or Path(name).suffix.lower() not in _TEXT_SUFFIXES:
            continue
        path = ROOT / name
        if path.is_file():
            yield name, path


class ReleaseCopyTest(unittest.TestCase):
    def test_version_is_consistent(self):
        self.assertIn('version = "0.3.1"', PYPROJECT)
        self.assertIn("当前版本：v0.3.1", README_ZH)
        self.assertIn("Current version: v0.3.1", README_EN)
        for text in (README_ZH, README_EN, INSTALL, NOTES):
            self.assertIn("TLH-v0.3.1-win.zip", text)
            self.assertIn("TLH-v0.3.1-linux.zip", text)
        self.assertIn("`v0.3.1`", NOTES)
        self.assertIn("`v0.3.1-linux`", NOTES)
        self.assertEqual(release_build.DEFAULT_RELEASE_TAG, "v0.3.1")
        self.assertEqual(release_build.DEFAULT_LINUX_TAG, "v0.3.1-linux")
        self.assertNotIn("v0.3.0", README_ZH)
        self.assertNotIn("v0.3.0", README_EN)
        self.assertNotIn("v0.4", NOTES)

    def test_acknowledgements_are_linked_and_complete(self):
        for needle in ("Strata", "llama.cpp", "DeepSeek Harness", "dsh-live-compact", "KaTeX"):
            self.assertIn(needle, ACK)
            self.assertIn(needle, README_ZH)
            self.assertIn(needle, README_EN)
        self.assertIn("ACKNOWLEDGEMENTS.md", README_ZH)
        self.assertIn("ACKNOWLEDGEMENTS.md", README_EN)
        for needle in ("借鉴", "未复制", "MIT"):
            self.assertIn(needle, ACK)

    def test_readme_screenshots_are_bilingual_and_exist(self):
        zh_links = re.findall(r"!\[[^\]]*\]\((docs/screenshots/zh/[^)]+)\)", README_ZH)
        en_links = re.findall(r"!\[[^\]]*\]\((docs/screenshots/en/[^)]+)\)", README_EN)
        self.assertGreaterEqual(len(zh_links), 5, zh_links)
        self.assertGreaterEqual(len(en_links), 5, en_links)
        for rel in zh_links + en_links:
            path = ROOT / rel
            self.assertTrue(path.is_file(), "截图缺失：" + rel)
            self.assertGreater(path.stat().st_size, 10000, "截图过小：" + rel)
            self.assertLess(path.stat().st_size, 900000, "截图过大：" + rel)
        for base in ("chat.png", "console.png", "context.png", "settings.png", "welcome.png"):
            self.assertTrue((ROOT / "docs" / "screenshots" / "zh" / base).is_file(), base)
            self.assertTrue((ROOT / "docs" / "screenshots" / "en" / base).is_file(), base)

    def test_public_text_has_no_identity_word_or_developer_dialogue(self):
        hits = []
        for name, path in _tracked_text_files():
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            if _TERM in text:
                lines = [str(i) for i, line in enumerate(text.splitlines(), 1) if _TERM in line]
                hits.append("%s: 行 %s" % (name, ",".join(lines[:5])))
        self.assertEqual(hits, [], "公开文本仍含身份化措辞：\n" + "\n".join(hits[:30]))

    def test_release_notes_links_resolve(self):
        for rel in re.findall(r"\]\(([^)#]+\.md)\)", NOTES):
            self.assertTrue((ROOT / "docs" / rel).is_file(), "发布说明链接失效：" + rel)


if __name__ == "__main__":
    unittest.main()
