# -*- coding: utf-8 -*-
"""发布打包器（审计 §4.3）：临时 git 仓库验证「剔除冗余 + 示例图片永远不进包 + 校验」。"""
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import release_pack  # noqa: E402
import release_build  # noqa: E402


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True,
                   capture_output=True, text=True)


class ReleasePackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="release-pack-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        _git(self.repo, "config", "user.email", "t@example.com")
        _git(self.repo, "config", "user.name", "t")
        (self.repo / "README.md").write_text("# TLH\n\nno images here\n", encoding="utf-8")
        (self.repo / "README.en.md").write_text("# TLH\n", encoding="utf-8")
        (self.repo / "docs" / "img").mkdir(parents=True)
        (self.repo / "docs" / "img" / "old.png").write_bytes(b"png")
        (self.repo / "panel").mkdir()
        (self.repo / "panel" / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.repo / "panel" / "__pycache__").mkdir()
        (self.repo / "panel" / "__pycache__" / "a.cpython-313.pyc").write_bytes(b"pyc")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "init")
        _git(self.repo, "tag", "v0.0-test")
        self._old_root = release_pack.ROOT
        release_pack.ROOT = self.repo
        self.addCleanup(lambda: setattr(release_pack, "ROOT", self._old_root))

    def test_pack_strips_redundant_files(self):
        info = release_pack.pack("v0.0-test", out_dir=self.tmp / "dist")
        with zipfile.ZipFile(info["path"]) as zf:
            names = zf.namelist()
        self.assertFalse([n for n in names if "docs/img/" in n], names)
        self.assertFalse([n for n in names if "__pycache__" in n], names)
        self.assertIn("llama-local/panel/a.py", names)
        self.assertTrue(info["sha256"])
        self.assertGreater(info["bytes"], 0)

    def test_readme_is_byte_identical(self):
        info = release_pack.pack("v0.0-test", out_dir=self.tmp / "dist")
        with zipfile.ZipFile(info["path"]) as zf:
            # 拿 tag 里的 blob 比，不拿工作区文件（Windows 上 autocrlf 会改换行）
            expected = subprocess.run(
                ["git", "-C", str(self.repo), "show", "v0.0-test:README.md"],
                check=True, capture_output=True).stdout
            self.assertEqual(zf.read("llama-local/README.md"), expected)

    def test_pack_strips_example_images_from_readme_docs_but_keeps_runtime_icons(self):
        """仓库 README 以后可以放截图；发布包必须是永远的纯文字版（体积考虑）。"""
        (self.repo / "README.md").write_text(
            "# TLH\n\nIntro text.\n\n![界面示例](docs/img/old.png)\n\n"
            "![inline](docs/pic.png)\n\n<img src=\"screenshots/demo.png\" alt=\"demo\">\n\n"
            "[打开截图](docs/pic.png)\n\nTail text.\n", encoding="utf-8")
        (self.repo / "docs" / "guide.md").write_text(
            "# Guide\n\n![指导图](docs/pic.png)\n", encoding="utf-8")
        (self.repo / "docs" / "pic.png").write_bytes(b"png")
        (self.repo / "screenshots").mkdir()
        (self.repo / "screenshots" / "demo.png").write_bytes(b"png")
        (self.repo / "web" / "assets").mkdir(parents=True)
        (self.repo / "web" / "assets" / "app.png").write_bytes(b"runtime-icon")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "img")
        _git(self.repo, "tag", "v0.0-img")

        info = release_pack.pack("v0.0-img", out_dir=self.tmp / "dist")
        with zipfile.ZipFile(info["path"]) as zf:
            names = zf.namelist()
            readme = zf.read("llama-local/README.md").decode("utf-8")
            guide = zf.read("llama-local/docs/guide.md").decode("utf-8")
        for name in names:
            if name.startswith("llama-local/docs/") or "/screenshots/" in name:
                self.assertFalse(name.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")), name)
        self.assertNotIn("llama-local/docs/img/old.png", names)
        self.assertNotIn("llama-local/screenshots/demo.png", names)
        self.assertNotIn("![", readme)
        self.assertNotIn("<img", readme.lower())
        self.assertIn("Intro text.", readme)
        self.assertIn("Tail text.", readme)
        self.assertNotIn("![", guide)
        # 运行期图标属于功能资源，不是示例图片，不能误删
        self.assertIn("llama-local/web/assets/app.png", names)

    def test_pack_appends_prebuilt_artifacts_without_overwriting_source(self):
        info = release_pack.pack(
            "v0.0-test", out_dir=self.tmp / "dist",
            extra_files={"chat-app/tlh.exe": b"exe", "chat-app/lib/WebView2Loader.dll": b"dll"},
        )
        with zipfile.ZipFile(info["path"]) as zf:
            names = zf.namelist()
            self.assertEqual(zf.read("llama-local/chat-app/tlh.exe"), b"exe")
            self.assertEqual(zf.read("llama-local/chat-app/lib/WebView2Loader.dll"), b"dll")
            self.assertIn("llama-local/panel/a.py", names)
        self.assertEqual(sorted(info["extra"]), ["llama-local/chat-app/lib/WebView2Loader.dll",
                                                 "llama-local/chat-app/tlh.exe"])
        with self.assertRaises(SystemExit):
            release_pack.pack("v0.0-test", out_dir=self.tmp / "dist",
                              extra_files={"panel/a.py": b"evil"})

    def test_strip_markdown_images_handles_inline_html_link_and_reference(self):
        raw = ("A\n![alt one](docs/a.png \"title\")\n<img src=\"docs/b.png\" alt=\"x\">\n"
               "![ref one][pic]\n[pic]: docs/c.png\n[open](docs/d.png)\nB\n")
        out = release_pack.strip_markdown_images(raw)
        self.assertNotIn("![", out)
        self.assertNotIn("<img", out.lower())
        self.assertNotIn("docs/", out)
        self.assertIn("alt one", out)
        self.assertIn("ref one", out)
        self.assertIn("open", out)
        self.assertIn("A", out)
        self.assertIn("B", out)


class ReleaseAssetNamesTest(unittest.TestCase):
    def test_tlh_hybrid_asset_names_share_one_release_tag(self):
        # 一个 Release tag v0.3.0 挂三个资产；linux tag 只是源码出处（沿用 v0.2.5 惯例）。
        self.assertEqual(
            release_build.asset_names("v0.3.0", "v0.3.0-linux"),
            ("TLH-v0.3.0-win.zip", "TLH-v0.3.0-win-src.zip", "TLH-v0.3.0-linux.zip"),
        )
        with self.assertRaises(ValueError):
            release_build.asset_names("v0.3.0-win", "v0.3.0-linux")
        with self.assertRaises(ValueError):
            release_build.asset_names("v0.3.0", "v0.3.0")


if __name__ == "__main__":
    unittest.main()
