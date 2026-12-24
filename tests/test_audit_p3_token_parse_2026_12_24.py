# -*- coding: utf-8 -*-
"""审计 P3-1 / P3-7 / P3-8 回归测试（2026-12-24）。

P3-1：``LoadConsoleAsync`` 的 ``recovered`` 分支不得提前置 ``consoleLoaded`` / 清 ``consoleLoading``，
      导航成功/失败一律交回 ``NavigationCompleted`` 收敛；否则失败且控制台不可见时会跳过重试。
P3-7：三处读取 ``[panel] token``（``panel/config.py::parse_conf``、``shell/tlh_shell.py::read_panel_token``、
      ``chat-app/src/Program.cs::ConfToken``）语义一致：普通键支持「空白 + #/;」行内注释
      （面板 ``_inline_comment_at`` 的顺序：先找空白后的标记，没有再看值首），不剥引号，
      同名键 / 重复 ``[panel]`` 段取最后一次，坏段头不切换段、不把 ``[panel`` 当段头。
      面板侧行为由 ``docs/CONFIG.md`` 的普通键约定与 ``test_config.py`` 钉住；C# 本机不能跑，
      这里做最小静态守卫（本地 csc 编译 + 行为矩阵另行验证，CI csharp job 复验）。
P3-8：``SingleInstance`` 必须接住 abandoned mutex 的 ``AbandonedMutexException`` 并把 ``held``
      保存下来，退出时 ``Release`` 才能生效；用 ``new Mutex(false, ...)`` + ``WaitOne(0)`` 抢占，
      不能再用 ``new Mutex(true, ...)`` 只看 ``created``（.NET Framework 的构造器在 abandoned 时
      不抛 AME 且 ``created=false``，会把可用的锁误判成「已有实例」）。
"""
import importlib.util
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "shell" / "tlh_shell.py"
SHELL_SRC = ROOT / "chat-app" / "src"
PANEL = ROOT / "panel"

# (配置文本, 期望 token)：panel 与 shell 必须同值。行内注释规则来自 panel/config.py 的
# _inline_comment_at（docs/CONFIG.md「普通键支持 空白 + #/; 行内注释」）。
TOKEN_CASES = (
    ("[panel]\ntoken = abc\n", "abc"),
    ("[panel]\ntoken = abc  # 说明\n", "abc"),
    ("[panel]\ntoken = abc\t; 说明\n", "abc"),
    ("[panel]\ntoken = abc # 带 ; 的注释\n", "abc"),
    ("[panel]\ntoken = abc#def\n", "abc#def"),
    ("[panel]\ntoken = abc;def\n", "abc;def"),
    ("[panel]\ntoken =    # 待填\n", ""),
    ("[panel]\ntoken = ; 待填\n", ""),
    ("[panel]\ntoken =#待填\n", ""),
    ("[panel]\ntoken =;待填\n", ""),
    # 值首的 #/; 与后面「空白 + 标记」同时出现：panel 先按空白后的标记截断（不要改成先判值首）。
    ("[panel]\ntoken =#foo #bar\n", "#foo"),
    ("[panel]\ntoken =;foo ;bar\n", ";foo"),
    ("[panel]\ntoken = #foo #bar\n", ""),
    ('[panel]\ntoken = "abc def" ; note\n', '"abc def"'),
    ("[panel]\ntoken = a+b/c=d\n", "a+b/c=d"),
    ("[panel]\ntoken = abc\u00a0# nbsp\n", "abc"),
    ("[panel]\ntoken = abc\u3000# ideographic\n", "abc"),
    ("[panel]\ntoken = abc\u00a0;c\n", "abc"),
    ("[panel]\ntoken = #foo\n", ""),
    ("[panel]\ntoken = abc # c ; d\n", "abc"),
)

# 重复键 / 重复段：panel 用 dict 覆盖，最后一次生效；shell 与 C# 必须一致。
DUPLICATE_CASES = (
    ("[panel]\ntoken = abc\n[panel]\ntoken = later\n", "later"),
    ("[panel]\ntoken = first\ntoken = second\n", "second"),
    ("[panel]\ntoken = one\n[other]\ntoken = other\n[panel]\ntoken = two\n", "two"),
    ("[panel]\ntoken = keep\n[other]\ntoken = other\n", "keep"),
    # 后面的 [panel] 段没有再写 token：保留前面已读到的值（不是清空）。
    ("[panel]\ntoken = abc\n[panel]\nport = 1\n", "abc"),
    # 被注释掉的 [panel] 不是段头，token = y 仍在 panel 段内 → 覆盖成 y。
    ("[panel]\ntoken = x\n; [panel]\ntoken = y\n", "y"),
)

# 坏段头 / 非 panel 段 / 注释行：与 panel 的 HEADER_RE 与 parse_conf 行为一致。
IGNORED_CASES = (
    ("", ""),
    ("[panel]\n# token = nope\n; token = nope\n", ""),
    ("[panel]\n# token = nope\n; token = nope\ntoken = real\n", "real"),
    ("[server]\ntoken = abc\n", ""),
    ("token = abc\n", ""),
    ("[panel]\ntoken =\n", ""),
    ("[panel]\ntoken =   \n", ""),
    ("[panel]\ntoken =\nabc\n", ""),
    ("[panel\nfoo = 1\ntoken = weirdheader\n", ""),
    ("[panel] # tail\ntoken = after-invalid-header\n", ""),
    ("[panel]\ntoken = abc\n# token = fake\n", "abc"),
    ("[panel]\ntoken = p\n[other]\ntoken = o\n", "p"),
    # 坏段头 `[panel` 不切换 section：后面的 token = two 仍属于 panel。
    ("[panel]\ntoken = one\n[panel\ntoken = two\n", "two"),
)

CSHARP_BOM_FILES = ("MainForm.cs", "SingleInstance.cs", "Program.cs")


def _load_shell():
    """Windows 上也能导入：fcntl 只在函数内部用，给个空模块即可（同 test_gtk_shell）。"""
    sys.modules.setdefault("fcntl", types.ModuleType("fcntl"))
    spec = importlib.util.spec_from_file_location("tlh_shell_p3_token", SHELL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_panel_config():
    panel = str(PANEL)
    if panel not in sys.path:
        sys.path.insert(0, panel)
    spec = importlib.util.spec_from_file_location("_tlh_panel_config_p3", PANEL / "config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _brace_block(text, open_index):
    """返回 ``text[open_index]`` 处 ``{`` 到匹配 ``}`` 之间的内容（C# 源码没有含花括号的字符串）。"""
    if text[open_index] != "{":
        raise AssertionError("open_index 不是 {：%r" % text[open_index:open_index + 20])
    depth = 0
    for i in range(open_index, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[open_index + 1:i]
    raise AssertionError("花括号不匹配")


def _method_body(text, signature):
    """按方法签名找到方法体（第一次 ``{`` 到匹配 ``}``）。"""
    start = text.index(signature)
    open_index = text.index("{", start + len(signature))
    return _brace_block(text, open_index)


def _csharp(name):
    return (SHELL_SRC / name).read_text(encoding="utf-8-sig")


def _strip_csharp_comments(text):
    """静态守卫只看代码：剥掉 // 与 /* */ 注释，保留字符串/字符字面量（注释里出现符号不算数）。"""
    out = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == '"':
            out.append(ch)
            i += 1
            while i < n:
                out.append(text[i])
                if text[i] == "\\" and i + 1 < n:
                    out.append(text[i + 1])
                    i += 2
                    continue
                if text[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if ch == "'":
            out.append(ch)
            i += 1
            while i < n:
                out.append(text[i])
                if text[i] == "\\" and i + 1 < n:
                    out.append(text[i + 1])
                    i += 2
                    continue
                if text[i] == "'":
                    i += 1
                    break
                i += 1
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _csharp_code(name):
    return _strip_csharp_comments(_csharp(name))


class TokenParseConsistencyTest(unittest.TestCase):
    """P3-7：panel/config.py 与 shell/tlh_shell.py 的 token 解析逐项同值。"""

    @classmethod
    def setUpClass(cls):
        cls.shell = _load_shell()
        cls.config = _load_panel_config()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="p3-token-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "scripts").mkdir()
        self.conf = self.root / "scripts" / "llama.conf.ini"

    def _write(self, text, bom=False):
        data = text.encode("utf-8")
        if bom:
            data = b"\xef\xbb\xbf" + data
        self.conf.write_bytes(data)
        return self.conf

    def _both(self, text, bom=False):
        path = self._write(text, bom=bom)
        panel_value = self.config.parse_conf(path).get("panel", {}).get("token", "")
        shell_value = self.shell.read_panel_token(str(self.root))
        return panel_value, shell_value

    def _assert_both(self, cases):
        for text, want in cases:
            with self.subTest(text=text):
                panel_value, shell_value = self._both(text)
                self.assertEqual(panel_value, want, "panel/config.py 基准值不符")
                self.assertEqual(shell_value, want, "shell 必须与 panel/config.py 同值")
                self.assertEqual(shell_value, panel_value, "shell 与 panel 解析结果不一致")

    def test_inline_comments_and_quotes_match_panel(self):
        self._assert_both(TOKEN_CASES)

    def test_duplicate_keys_and_sections_last_wins(self):
        self._assert_both(DUPLICATE_CASES)

    def test_comment_lines_bad_headers_and_other_sections_match_panel(self):
        self._assert_both(IGNORED_CASES)

    def test_bom_crlf_and_case_insensitive_section_key(self):
        panel_value, shell_value = self._both("[PANEL]\r\nToken = s3cret  # note\r\n", bom=True)
        self.assertEqual((panel_value, shell_value), ("s3cret", "s3cret"))

    def test_missing_file_is_empty_string(self):
        self.assertEqual(self.shell.read_panel_token(str(self.root / "absent")), "")
        self.assertEqual(self.config.parse_conf(self.root / "absent"), {})


class ConsoleRetryStateMachineGuardTest(unittest.TestCase):
    """P3-1：LoadConsoleAsync 只发起导航，状态由 NavigationCompleted 统一收敛。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _csharp_code("MainForm.cs")
        cls.load = _method_body(
            cls.src, "private async System.Threading.Tasks.Task LoadConsoleAsync(int seq)")

    def _recovered_block(self):
        match = re.search(r"if\s*\(\s*recovered\s*\)\s*\{", self.load)
        self.assertIsNotNone(match, "LoadConsoleAsync 的 recovered 分支不能丢")
        return _brace_block(self.load, self.load.index("{", match.start()))

    def test_recovered_branch_does_not_touch_flags(self):
        block = self._recovered_block()
        self.assertNotIn("consoleLoaded", block,
                         "P3-1：导航刚发起就置 consoleLoaded=true 会让失败/不可见时不再重试")
        self.assertNotIn("consoleLoading", block,
                         "P3-1：提前清 consoleLoading 会让 NavigationCompleted 的失败分支直接 return")
        self.assertRegex(block, r"\breturn\s*;", "recovered 分支应直接交回 NavigationCompleted")

    def test_load_never_marks_loaded_before_success(self):
        self.assertNotIn("consoleLoaded = true", self.load,
                         "LoadConsoleAsync 里不得把 consoleLoaded 置真（B-15/P3-1）")
        ensure = _method_body(self.src, "private void EnsureConsoleLoaded()")
        self.assertIn("consoleLoading = true;", ensure)
        self.assertNotIn("consoleLoaded = true", ensure)
        self.assertIn("LoadConsoleAsync(seq)", ensure)

    def test_navigation_completed_converges_and_retries_failure(self):
        start = self.src.index("consoleView.CoreWebView2.NavigationCompleted")
        handler = _brace_block(self.src, self.src.index("{", start))
        self.assertIn("if (consoleLoading) { consoleLoaded = true; consoleLoading = false; }", handler,
                      "成功时由 NavigationCompleted 把 loading 收敛为 loaded")
        self.assertIn("consoleLoaded = false;", handler)
        self.assertIn("Program.RetryConsoleNavigateAsync", handler, "失败仍走 20×1.5s 探活重试")
        self.assertIn("consoleLoaded = recovered;", handler)
        self.assertIn("consoleLoading = false;", handler)


class SingleInstanceMutexGuardTest(unittest.TestCase):
    """P3-8：abandoned mutex 的所有权必须落进 held，退出时 Release 才能释放。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _csharp_code("SingleInstance.cs")
        cls.try_acquire = _method_body(cls.src, "public static bool TryAcquire()")
        cls.acquire = _method_body(cls.src, "private static bool Acquire(string name)")
        cls.release = _method_body(cls.src, "public static void Release()")

    def test_acquire_uses_wait_one_instead_of_initially_owned_ctor(self):
        self.assertNotIn("new Mutex(true,", self.acquire,
                         ".NET Framework 构造器在 abandoned 时不抛 AME 且 created=false，不能只看 created")
        self.assertIn("new Mutex(false, name, out created)", self.acquire)
        self.assertIn("m.WaitOne(0)", self.acquire)

    def test_abandoned_exception_branch_records_ownership(self):
        match = re.search(r"catch\s*\(\s*AbandonedMutexException\s*\)\s*\{", self.acquire)
        self.assertIsNotNone(match, "必须显式接住 WaitOne 的 AbandonedMutexException")
        catch_block = _brace_block(self.acquire, self.acquire.index("{", match.start()))
        self.assertTrue("owned = true" in catch_block or "held = m" in catch_block,
                        "AME 分支必须记录本线程已持有 mutex（否则 held 为空、Release 无效）")
        self.assertIn("owned = true;", catch_block)
        self.assertIn("held = m;", self.acquire, "拿到所有权后必须保存 Mutex 句柄供 Release 使用")
        self.assertLess(match.start(), self.acquire.index("held = m;"))

    def test_release_releases_and_disposes_saved_mutex(self):
        self.assertIn("Mutex m = held;", self.release)
        self.assertIn("held = null;", self.release)
        self.assertIn("ReleaseMutex()", self.release)
        self.assertIn("Dispose()", self.release)

    def test_global_to_local_fallback_and_fail_open_preserved(self):
        self.assertIn("UnauthorizedAccessException", self.try_acquire)
        self.assertIn("Acquire(LocalMutexName)", self.try_acquire)
        self.assertIn("return true;", self.try_acquire, "命名 Mutex 建不了时不能把操作者挡在外面")


class CSharpConfTokenGuardTest(unittest.TestCase):
    """P3-7：C# ConfToken 对齐 panel/shell（静态守卫；本机 csc 编译与 CI csharp job 复验）。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _csharp_code("Program.cs")
        cls.body = _method_body(cls.src, "internal static string ConfToken()")

    def test_strips_inline_comments_like_panel(self):
        self.assertIn("char.IsWhiteSpace", self.body,
                      "C# 必须识别「空白 + #/;」行内注释（旧实现只做 Trim，不剥注释）")
        self.assertIn("'#'", self.body)
        self.assertIn("';'", self.body)
        self.assertIn("Substring(eq + 1)", self.body)
        self.assertNotIn("return line.Substring(eq + 1).Trim();", self.body,
                         "不得恢复旧的无注释解析")

    def test_returns_last_token_and_strips_value(self):
        self.assertIn('string token = "";', self.body)
        self.assertIn("token = value.Trim();", self.body, "行内注释截断后要 trim 再保存")
        self.assertIn("return token;", self.body, "循环里不能提前 return（重复键/段取最后一次）")
        self.assertNotRegex(self.body, r"return\s+line\.Substring")

    def test_bad_section_header_does_not_switch_section(self):
        self.assertIn("IndexOf(']')", self.body,
                      "段头必须整行是 [section]（对齐 panel 的 HEADER_RE，坏行不切换段）")


class CSharpEncodingGuardTest(unittest.TestCase):
    """改过的 C# 源文件保留仓库既有约定：UTF-8 BOM + LF。"""

    def test_modified_csharp_sources_keep_bom_and_lf(self):
        for name in CSHARP_BOM_FILES:
            raw = (SHELL_SRC / name).read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "%s 缺少 UTF-8 BOM" % name)
            self.assertNotIn(b"\r\n", raw, "%s 应为 LF 换行" % name)


if __name__ == "__main__":
    unittest.main()
