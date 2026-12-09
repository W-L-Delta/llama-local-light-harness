# -*- coding: utf-8 -*-
"""仓库链接守卫：项目改过名，旧仓库地址不能残留在任何会被打包的文本里。

背景（2026-12-04）：仓库又改了一次名，现在是
``https://github.com/W-L-Delta/llama-local-light-harness``。
上一版守卫把「旧仓库名」当作裸字符串整段禁掉；这次不能照抄——旧名同时也是产品名
（systemd 单元的 Description、发行包文件名都还在用），裸字符串会误伤。所以这里只守
**仓库地址**这一种形态：``owner/slug``，出现在哪里都算残留。

两件事：

1. 全仓库文本文件不得出现由旧 slug 拼出来的地址；
2. README 与 Linux 安装脚本必须用当前规范地址。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = "https://github.com/W-L-Delta/llama-local-light-harness"

_OWNER = "W-L-Delta/"
# 拼接书写：这个文件自己不能命中「旧地址」检查
OLD_SLUGS = (
    _OWNER + "llama-local-" + "chat",
    _OWNER + "an_ui_" + "of_llama",
    _OWNER + "A_" + "light_harness_of_llama",
)

TEXT_EXTS = {".md", ".py", ".ps1", ".sh", ".cmd", ".cs", ".js", ".html", ".css",
             ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".txt"}
SKIP_DIRS = {".git", "dist", "vendor", "__pycache__", "data", "backups",
             "node_modules", "bin", "models"}
SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff2", ".gguf", ".zip", ".exe"}


def text_files():
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() in SKIP_SUFFIX:
            continue
        if path.suffix.lower() not in TEXT_EXTS:
            continue
        parts = set(path.relative_to(ROOT).parts[:-1])
        if parts & SKIP_DIRS:
            continue
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                continue
        except OSError:
            continue
        yield path


class RepoNameTest(unittest.TestCase):
    def test_no_stale_repo_links(self):
        bad = []
        for path in text_files():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for slug in OLD_SLUGS:
                if slug in text:
                    bad.append(f"{path.relative_to(ROOT)}（出现 {slug}…）")
        self.assertEqual(bad, [], "仓库里还有旧仓库地址，打包后链接会失效：\n  " + "\n  ".join(bad))

    def test_readme_uses_canonical_repo(self):
        for rel in ("README.md", "README.en.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn(CANONICAL, text, f"{rel} 里缺少当前仓库规范链接 {CANONICAL}")

    def test_linux_installer_uses_canonical_repo(self):
        # main（Windows 发布分支）不带 Linux 安装脚本；在 main 上跳过
        path = ROOT / "scripts" / "install-linux.sh"
        if not path.exists():
            self.skipTest("当前分支不含 Linux 安装脚本（main）")
        text = path.read_text(encoding="utf-8")
        self.assertIn(CANONICAL + ".git", text, "install-linux.sh 的 REPO 默认值不是当前仓库名")
        self.assertIn(CANONICAL.replace("github.com", "raw.githubusercontent.com"), text,
                      "install-linux.sh 注释里的 raw 下载地址不是当前仓库名")


if __name__ == "__main__":
    unittest.main()
