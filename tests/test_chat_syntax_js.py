# -*- coding: utf-8 -*-
"""聊天代码块语法高亮（web/assets/chat/syntax.js）的接线与配色守卫。

高亮器本身的 12 条断言在 `tests/js/syntax.test.cjs`（node + vm，不碰 DOM）；
这里负责把它接进 unittest，并锁住「代码块底色不跟随主题色」这条约定。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    from _chat_assets import loaded_urls
except ImportError:  # pragma: no cover - 从 repo 根直跑 tests.<module> 时走这里
    from tests._chat_assets import loaded_urls
SCRIPT = ROOT / "tests" / "js" / "syntax.test.cjs"
SYNTAX = ROOT / "web" / "assets" / "chat" / "syntax.js"
CORE = ROOT / "web" / "assets" / "chat" / "core.js"
MARKDOWN = ROOT / "web" / "assets" / "chat" / "markdown.js"
CSS = ROOT / "web" / "assets" / "chat.css"
CHAT = ROOT / "web" / "chat.html"


class ChatSyntaxJsTest(unittest.TestCase):
    def test_module_and_script_exist(self):
        self.assertTrue(SYNTAX.exists(), "web/assets/chat/syntax.js 不见了")
        self.assertTrue(SCRIPT.exists(), "tests/js/syntax.test.cjs 不见了")

    def test_syntax_checks(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过代码高亮测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0,
                         f"代码高亮测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)

    def test_chat_loads_syntax_before_core(self):
        urls = loaded_urls()
        self.assertIn('/assets/chat/syntax.js', urls)
        self.assertLess(urls.index('/assets/chat/syntax.js'), urls.index('/assets/chat/core.js'))

    def test_markdown_uses_the_highlighter(self):
        markdown = MARKDOWN.read_text(encoding="utf-8")
        self.assertIn("window.Syntax.render", markdown)
        self.assertIn("codeIndent", markdown)  # 高亮器不可用时仍退回纯文本 + 缩进点

    def test_code_block_background_is_fixed(self):
        css = CSS.read_text(encoding="utf-8")
        # 约定：代码块底色不能由主题色改，否则关键词颜色会被背景吃掉
        self.assertIn(".bub pre{background:#1e1e1e", css)
        self.assertNotIn(".bub pre{background:var(--sunken)", css)
        self.assertIn(".bub pre code{background:none;padding:0;color:#d4d4d4}", css)

    def test_token_colors_are_vscode_dark_plus(self):
        css = CSS.read_text(encoding="utf-8")
        for rule in (".tok-kw{color:#569cd6}", ".tok-control{color:#c586c0}",
                     ".tok-str{color:#ce9178}", ".tok-com{color:#6a9955}",
                     ".tok-num,.tok-hex{color:#b5cea8}", ".tok-fn{color:#dcdcaa}",
                     ".tok-type{color:#4ec9b0}", ".tok-var,.tok-key,.tok-attr,.tok-prop{color:#9cdcfe}"):
            self.assertIn(rule, css, rule)

    def test_copy_button_follows_the_theme(self):
        """按钮已经移到代码块**外面**（自己的 `.code-head` 一行），所以要走主题变量，
        不再用「深色底 + 浅灰字」去凑 #1e1e1e 的代码块（2026-12-13 实测反馈）。"""
        css = CSS.read_text(encoding="utf-8")
        self.assertIn(".code-head{display:flex;justify-content:flex-end", css)
        self.assertIn("color:var(--dim);background:var(--field)", css)
        self.assertIn(".code-copy:hover{color:var(--accent);border-color:var(--accent)}", css)
        self.assertNotIn("background:rgba(30,30,30,.92)", css)


if __name__ == "__main__":
    unittest.main()
