# -*- coding: utf-8 -*-
"""发布打包器（审计 §4.3）：用临时 git 仓库验证「剔除冗余 + README 逐字节 + 校验」。"""
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import release_pack  # noqa: E402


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

    def test_verify_flags_image_reference(self):
        (self.repo / "README.md").write_text("# TLH\n\n![shot](docs/img/old.png)\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "img")
        _git(self.repo, "tag", "v0.0-img")
        with self.assertRaises(SystemExit) as ctx:
            release_pack.pack("v0.0-img", out_dir=self.tmp / "dist")
        self.assertIn("图片引用", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
