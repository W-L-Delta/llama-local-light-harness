# -*- coding: utf-8 -*-
"""单文件行数守卫：源码尽量不超过 600 行，保持模块化可维护。

2026-12-23 全量审计：当时有 21 个源码/测试/脚本文件超过 600 行；本轮拆分后
（见 `docs/ARCHITECTURE.md` 的模块化清单）除纯页面标记 `panel/ui.html` 外全部
降到 600 行以内。这里把「尽量」固化为自动守卫：以后新增长文件时测试会红，
提醒拆分或显式登记例外，而不是让单个文件悄悄长成上千行。

统计口径：`str.splitlines()` 的行数（LF/CRLF 一样，文件末尾换行不算额外一行）。
只扫仓库里的源码/测试/样式/标记，不扫文档、fixtures、vendor、构建产物与运行时数据。
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_LINES = 600

# 纯标记/数据文件不适合按「代码」拆：拆了反而要加构建步骤或引入模板拼接。
# 每个例外都必须写清为什么，新增例外请在评审里说明。
EXEMPT = {
    "panel/ui.html": "控制台单页标记（无内联脚本/样式）；没有构建步骤，拆 HTML 需要模板拼接",
}

SCAN_SPECS = (
    ("panel", {".py", ".js", ".css", ".html"}),
    ("web", {".js", ".css"}),
    ("scripts", {".py", ".mjs", ".ps1", ".sh"}),
    ("shell", {".py", ".sh"}),
    ("chat-app", {".cs", ".ps1"}),
    ("tests", {".py", ".cjs", ".mjs"}),
)

SKIP_PARTS = {"__pycache__", "vendor", "fixtures", "node_modules", ".git", "lib",
              "bin", "dist", "logs", "models", "data", "backups"}


def _skip(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    return any(part in SKIP_PARTS for part in rel.parts)


def iter_sources():
    seen = set()
    for folder, suffixes in SCAN_SPECS:
        base = ROOT / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in suffixes or _skip(path):
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel not in seen:
                seen.add(rel)
                yield rel, path


class ModuleSizeCase(unittest.TestCase):
    def test_source_files_stay_under_600_lines(self):
        oversized = []
        for rel, path in iter_sources():
            if rel in EXEMPT:
                continue
            n = len(path.read_text(encoding="utf-8-sig", errors="replace").splitlines())
            if n > MAX_LINES:
                oversized.append(f"{rel}: {n} 行（上限 {MAX_LINES}）")
        self.assertEqual(
            oversized, [],
            "这些源码文件超过 600 行，请按职责拆分或登记 EXEMPT 理由：\n  "
            + "\n  ".join(oversized),
        )

    def test_exemptions_are_real_and_documented(self):
        for rel, reason in EXEMPT.items():
            self.assertTrue((ROOT / rel).is_file(), f"例外文件不存在：{rel}")
            self.assertGreaterEqual(len(reason.strip()), 8, f"例外缺少理由：{rel}")
            n = len((ROOT / rel).read_text(encoding="utf-8-sig").splitlines())
            self.assertGreater(n, MAX_LINES, f"{rel} 已不超限，请从 EXEMPT 移除")

    def test_split_modules_are_not_dead_weight(self):
        """本轮拆分出的关键模块必须真的在页面上被加载（防止拆完没接线）。"""
        main = (ROOT / "web" / "assets" / "chat" / "main.js").read_text(encoding="utf-8")
        for name in ("markdown.js", "render-meta.js", "settings-markup.js",
                     "context-view.js", "context-panel.js", "i18n-context.js",
                     "agent-events-v2.js"):
            self.assertIn(f'./{name}', main, f"main.js 没有加载 {name}")
        ui = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        # 控制台仍是 classic script 顺序加载；新增模块必须出现在 ui.html。
        self.assertRegex(ui, r'<script[^>]+src="/ui-assets/ui/[^"]+\.js"')
        self.assertIn("ui.css", ui)


if __name__ == "__main__":
    unittest.main()
