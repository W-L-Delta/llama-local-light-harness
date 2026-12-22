# -*- coding: utf-8 -*-
"""CSS 变量守卫：`var(--x)` 用到的每个变量都必须在 `:root` 里有定义。

背景（v0.2.4 发版前审计）：把写死的颜色换成变量时，替换了 `var()` 却没在 `:root`
补默认值——只要 theme.js 没注入（全新安装、点了「恢复默认（黑）」、/api/skins 拉不到），
输入框、进度条、主按钮就会因为变量未定义而失效。这条测试防止再犯。

同时检查 `:root` 里没有重复定义（脚本重复应用补丁会留下重复块）。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_css
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_css

FILES = {
    "web/assets/chat.css": ROOT / "web" / "assets" / "chat.css",
}
# 控制台样式拆成 ui.css + 覆盖样式（ui-console.css），按 ui.html 的 <link> 顺序合并；
# :root 默认值仍在 ui.css，但 var() 使用点要覆盖两份文件，否则拆出去的引用不受守卫。

ROOT_BLOCK = re.compile(r":root\s*\{(.*?)\n\s*\}", re.S)
VAR_USE = re.compile(r"var\((--[a-z0-9-]+)(\s*,)?")


def root_block(text: str) -> str:
    m = ROOT_BLOCK.search(text)
    return m.group(1) if m else ""


def defined(text: str) -> dict:
    """:root 里定义的变量 -> 出现次数（重复定义要能查出来）。"""
    out = {}
    for name in re.findall(r"(--[a-z0-9-]+)\s*:", root_block(text)):
        out[name] = out.get(name, 0) + 1
    return out


def used(text: str) -> dict:
    """文件中所有 var(--x) 引用 -> 是否带兜底值。"""
    out = {}
    for m in VAR_USE.finditer(text):
        out[m.group(1)] = out.get(m.group(1), False) or bool(m.group(2))
    return out


class CssVarGuardTest(unittest.TestCase):
    def test_every_used_var_is_defined_in_root(self):
        for label, path in FILES.items():
            text = path.read_text(encoding="utf-8")
            defs = defined(text)
            misses = sorted(n for n, has_fallback in used(text).items()
                            if n not in defs and not has_fallback)
            self.assertEqual(misses, [],
                             f"{label} 里这些变量被引用但 :root 没定义：{misses}\n"
                             "（theme.js 没注入时界面会失效；带兜底值的 var(--x, y) 不算）")
        console = console_css()
        defs = defined(console)
        misses = sorted(n for n, has_fallback in used(console).items()
                        if n not in defs and not has_fallback)
        self.assertEqual(misses, [],
                         f"panel/assets/ui*.css 里这些变量被引用但 :root 没定义：{misses}\n"
                         "（theme.js 没注入时界面会失效；带兜底值的 var(--x, y) 不算）")

    def test_no_duplicate_definitions(self):
        for label, path in FILES.items():
            defs = defined(path.read_text(encoding="utf-8"))
            dupes = sorted(n for n, c in defs.items() if c > 1)
            self.assertEqual(dupes, [], f"{label} 的 :root 里有重复定义：{dupes}")
        defs = defined(console_css())
        dupes = sorted(n for n, c in defs.items() if c > 1)
        self.assertEqual(dupes, [], f"panel/assets/ui*.css 的 :root 里有重复定义：{dupes}")

    def test_console_semantic_vars_present(self):
        """控制台这几个变量是浅色/深色主题都依赖的，必须显式有默认值。"""
        text = console_css()
        defs = defined(text)
        for name in ("--field", "--sunken", "--hover", "--line-strong", "--on-accent",
                     "--accent-strong", "--accent-border", "--accent-faint", "--stripe",
                     "--panel2", "--line2", "--dim2", "--green"):
            self.assertIn(name, defs, f"panel/assets/ui.css 的 :root 缺 {name}")


if __name__ == "__main__":
    unittest.main()
