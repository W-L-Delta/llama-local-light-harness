# -*- coding: utf-8 -*-
"""2026-12-23 审计后续：Windows C# 外壳两条低优先加固的静态守卫。

覆盖：
* `Program.OpenExternal`：先做绝对 URI 解析，只放行 http/https/mailto；其它 scheme
  （file:/data:/javascript:/自定义协议）记一条不含完整 URL 的 shell 日志后拒绝；
  空/解析失败直接忽略；合法链接仍走原来的 `Process.Start(UseShellExecute=true)`。
* 8090 被非 TLH 程序占用（`PanelProbeResult.Foreign`，或把 `/api/ping` 回成 404/5xx 而被
  归为 Down 的占用者）或 `EnsurePanelAsync` 失败时，不把外站页面载入带原生消息桥的
  WebView：聊天页启动看 `!panelReady`；内嵌/浮出控制台只有 `/api/ping` 确认是 TLH 面板
  （Ok / 旧版 401）才导航，Foreign/Down（含慢启动）先保持空白并用 B-15 的
  `RetryConsoleNavigateAsync` 探活等待；看门狗恢复导航与导航失败重试仍保留。
* L1 自动登录：`ChatUrl`/`ConsoleUrl` 仍是基础常量（API 拼接/探活不变），WebView2 全部导航
  改用 `ChatNavUrl`/`ConsoleNavUrl`；`OpenExternal` 在 scheme 白名单前把面板链接转成
  `LoginUrlFor` 生成的 `/?token=...&next=...`，非面板链接/无 token 原样。

实现形状变了但语义不变时，请同步更新这里的结构断言（按花括号配平切块，不逐字匹配整段源码）。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "chat-app" / "src"
BOM = b"\xef\xbb\xbf"


def _read(name):
    raw = (SRC / name).read_bytes()
    assert raw.startswith(BOM), name + " 缺 UTF-8 BOM（csc 中文会乱码）"
    return raw.decode("utf-8-sig")


def _blank(buf, start, end):
    for k in range(start, end):
        if buf[k] not in "\r\n":
            buf[k] = " "


def _mask_cs(src, keep_strings=False):
    """等长掩码：注释（keep_strings=False 时连字符串/字符字面量）替换为空格，保留换行与下标。

    只用于按花括号/关键字做结构断言，避免注释或字符串里的字样被误当成代码。
    """
    out = list(src)
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            _blank(out, i, j)
            i = j
        elif c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            _blank(out, i, j)
            i = j
        elif c == "@" and i + 1 < n and src[i + 1] == '"':
            j = i + 2
            while j < n:
                if src[j] == '"':
                    if j + 1 < n and src[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            if not keep_strings:
                _blank(out, i, j)
            i = j
        elif c == '"':
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == '"':
                    j += 1
                    break
                j += 1
            if not keep_strings:
                _blank(out, i, j)
            i = j
        elif c == "'":
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "'":
                    j += 1
                    break
                j += 1
            if not keep_strings:
                _blank(out, i, j)
            i = j
        else:
            i += 1
    return "".join(out)


def _match_brace(masked, open_pos):
    """masked[open_pos] 是 `{`，返回配平的 `}` 下标。"""
    depth = 0
    for i in range(open_pos, len(masked)):
        ch = masked[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    raise AssertionError("花括号不匹配 @%d" % open_pos)


def _method_pair(src, signature):
    """按签名定位方法，按屏蔽后的花括号配平切出方法体；返回 (去注释文本, 全屏蔽文本)，下标一一对应。"""
    stripped = _mask_cs(src, keep_strings=True)
    masked = _mask_cs(src, keep_strings=False)
    start = masked.index(signature)
    open_pos = masked.index("{", start)
    end = _match_brace(masked, open_pos)
    return stripped[start:end + 1], masked[start:end + 1]


def _if_block(masked, match):
    """match 以 `{` 结尾；返回 (if 块体, 块结束 `}` 的下标)。"""
    open_pos = match.end() - 1
    end = _match_brace(masked, open_pos)
    return masked[open_pos + 1:end], end


class CSharpSourceBomTest(unittest.TestCase):
    def test_changed_sources_keep_utf8_bom(self):
        for name in ("Program.cs", "MainForm.cs", "ConsoleForm.cs"):
            raw = (SRC / name).read_bytes()
            self.assertTrue(raw.startswith(BOM), name + " 缺 UTF-8 BOM")
            raw.decode("utf-8")


class OpenExternalGuardTest(unittest.TestCase):
    """NewWindowRequested 交给系统打开前，必须先解析 URI 并过 scheme 白名单。"""

    @classmethod
    def setUpClass(cls):
        src = _read("Program.cs")
        cls.method, _ = _method_pair(src, "internal static void OpenExternal(string url)")
        cls.text = _mask_cs(cls.method, keep_strings=True)   # 去注释、保留字符串
        cls.masked = _mask_cs(cls.method, keep_strings=False)

    def _guard_match(self):
        m = re.search(r"if\s*\((?P<cond>[^(){};]*\bscheme\b[^(){};]*)\)\s*\{", self.text)
        self.assertIsNotNone(m, "找不到 OpenExternal 的 scheme 判定 if")
        return m

    def test_parses_absolute_uri_and_ignores_empty_or_unparsable(self):
        self.assertIsNotNone(
            re.search(r"Uri\.TryCreate\(\s*url\s*,\s*UriKind\.Absolute\s*,\s*out\s+\w+\s*\)", self.text),
            "OpenExternal 必须先用 Uri.TryCreate(url, UriKind.Absolute, out ...) 解析")
        self.assertRegex(self.text, r"if\s*\(\s*string\.IsNullOr(?:Empty|WhiteSpace)\(\s*url\s*\)\s*\)\s*return\s*;")
        self.assertRegex(self.text, r"if\s*\(\s*!\s*Uri\.TryCreate\([^)]*\)\s*\)\s*return\s*;",
                         "解析失败必须直接忽略，不能继续 Process.Start")
        self.assertLess(self.text.index("Uri.TryCreate"), self.text.index("Process.Start"))

    def test_scheme_whitelist_is_http_https_mailto(self):
        cond = self._guard_match().group("cond")
        for scheme in ("http", "https", "mailto"):
            self.assertRegex(
                cond, r'(?:!=\s*"%s"|Uri\.UriScheme%s\b)' % (scheme, scheme.capitalize()),
                "scheme 白名单缺少 " + scheme)
        self.assertIn("!=", cond, "scheme 判定应是「不在白名单才拒绝」，不能反过来只拦已知坏协议")

    def test_rejects_other_schemes_with_one_safe_log_then_returns(self):
        m = self._guard_match()
        reject, reject_end = _if_block(self.masked, m)
        raw_reject = self.text[m.end():reject_end]
        self.assertNotIn("Process.Start", reject, "被拒协议不得落到 Process.Start")
        self.assertRegex(raw_reject, r"return\s*;\s*$", "拒绝分支必须在 Process.Start 之前 return")
        log = re.search(r"(?:Program\.)?LogShell\s*\((?P<arg>[^;]*)\)\s*;", raw_reject)
        self.assertIsNotNone(log, "拒绝分支必须写一条 Program.LogShell 日志")
        arg = log.group("arg")
        self.assertRegex(arg, r"[Ss]cheme", "日志应能看出被拒的协议")
        self.assertNotRegex(arg, r"\b(?:url|uri)\b", "日志不能带完整 URL（可能含 query/token）")
        self.assertIn("Substring", raw_reject, "自定义协议名应先截断，避免异常长 scheme 撑大日志")
        self.assertIn("60", raw_reject, "同一协议重复拒绝应节流，避免日志被刷爆")

    def test_allowed_url_still_uses_shell_open(self):
        self.assertEqual(self.masked.count("Process.Start"), 1)
        self.assertGreater(self.masked.index("Process.Start"), self._guard_match().end(),
                           "Process.Start 只能在 scheme 白名单之后")
        self.assertRegex(self.text,
                         r"Process\.Start\(new ProcessStartInfo\(url\)\s*\{\s*UseShellExecute\s*=\s*true\s*\}\s*\)",
                         "合法 http/https/mailto 仍按原方式交给系统打开")


class MainFormForeignPanelTest(unittest.TestCase):
    """聊天页启动、内嵌控制台在面板未就绪/Foreign 时不盲导航；恢复路径仍在。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read("MainForm.cs")
        cls.boot, cls.boot_masked = _method_pair(
            cls.src, "private async System.Threading.Tasks.Task BootAsync()")

    def _not_ready_if(self):
        return re.search(r"\bif\s*\(\s*!\s*panelReady\s*\)\s*\{", self.boot_masked)

    def test_not_ready_branch_does_not_navigate_and_arms_watchdog_recovery(self):
        m = self._not_ready_if()
        self.assertIsNotNone(m, "BootAsync 必须判断 EnsurePanelAsync 的结果")
        self.assertIn("bool panelReady = await Program.EnsurePanelAsync();", self.boot_masked[:m.start()])
        body, _ = _if_block(self.boot_masked, m)
        self.assertNotIn("Navigate", body, "面板未就绪（含 8090 被非 TLH 程序占用）时不得导航")
        self.assertIn("ShowPanelProblem(Program.LastPanelError)", body, "B-16 的可见提示不能丢")
        self.assertRegex(body, r"\bpanelDown\s*=\s*true\s*;",
                         "未就绪要记下面板不可用，看门狗探活成功时才会走恢复导航")
        self.assertRegex(body, r"\bchatLoaded\s*=\s*false\s*;",
                         "聊天页未加载过，看门狗恢复时才会重新 Navigate")
        self.assertIn("Program.LogShell", _method_pair(self.src, "private void StartPanelWatchdog()")[1])

    def test_chat_navigate_only_in_ready_else_branch(self):
        m = self._not_ready_if()
        _, end = _if_block(self.boot_masked, m)
        em = re.match(r"\s*else\s*\{", self.boot_masked[end + 1:])
        self.assertIsNotNone(em, "就绪分支应是 if (!panelReady) 的 else")
        else_open = end + 1 + em.end() - 1
        else_end = _match_brace(self.boot_masked, else_open)
        else_body = self.boot_masked[else_open + 1:else_end]
        self.assertRegex(else_body, r"chatView\.CoreWebView2\.Navigate\(Program\.ChatNavUrl\)",
                         "面板就绪时仍按原样导航聊天页")
        outside = self.boot_masked[:m.start()] + self.boot_masked[else_end + 1:]
        self.assertNotRegex(outside, r"Navigate\s*\(\s*Program\.ChatNavUrl\s*\)",
                            "BootAsync 里不能留一个无条件 Navigate(ChatUrl)")

    def test_watchdog_still_navigates_when_panel_recovers(self):
        _, wd = _method_pair(self.src, "private void StartPanelWatchdog()")
        self.assertEqual(wd.count("Navigate(Program.ChatNavUrl)"), 1)
        pm = re.search(r"\bif\s*\(\s*panelDown\s*\)\s*\{", wd)
        self.assertIsNotNone(pm, "看门狗恢复分支（if (panelDown)）不能丢")
        body, _ = _if_block(wd, pm)
        self.assertIn("panelDown = false;", body)
        self.assertRegex(body, r"!\s*chatLoaded", "恢复导航仍以聊天页未加载为条件")
        self.assertRegex(body, r"chatView\.CoreWebView2\.Navigate\(Program\.ChatNavUrl\)",
                         "面板恢复后必须自动重新导航聊天页")
        okm = re.search(r"\bif\s*\(\s*ok\s*\)\s*\{", wd)
        self.assertIsNotNone(okm)
        ok_end = _match_brace(wd, okm.end() - 1)
        self.assertLess(okm.start(), pm.start())
        self.assertLess(pm.start(), ok_end, "恢复导航必须在 /api/ping 成功分支内")

    def test_embedded_console_goes_through_guarded_loader(self):
        _, ensure = _method_pair(self.src, "private void EnsureConsoleLoaded()")
        self.assertNotIn("Navigate", ensure, "内嵌控制台入口不能直接 Navigate(ConsoleUrl)")
        self.assertIn("consoleLoading = true", ensure)
        self.assertIn("LoadConsoleAsync(seq)", ensure)

    def test_embedded_console_waits_until_panel_confirmed(self):
        _, load = _method_pair(self.src, "private async System.Threading.Tasks.Task LoadConsoleAsync(int seq)")
        pm = re.search(
            r"Program\.PanelProbeResult\s+probe\s*=\s*Program\.ProbePanel\(Program\.PingUrl\)\s*;", load)
        self.assertIsNotNone(pm, "LoadConsoleAsync 必须先 ProbePanel 确认面板身份")
        self.assertIn("Program.PanelProbeResult.Foreign", load, "Foreign 应保留可诊断的日志提示")
        self.assertNotIn("Navigate", load[:pm.start()], "探测之前不能 Navigate(ConsoleUrl)")
        gm = re.search(
            r"\bif\s*\(\s*probe\s*!=\s*Program\.PanelProbeResult\.Ok\s*&&\s*"
            r"probe\s*!=\s*Program\.PanelProbeResult\.Unauthorized\s*\)\s*\{", load)
        self.assertIsNotNone(gm, "只有 Ok/Unauthorized（确认是 TLH 面板）才允许导航；Foreign/Down 必须先等")
        unconfirmed, guard_end = _if_block(load, gm)
        self.assertIn("RetryConsoleNavigateAsync", unconfirmed, "未确认期间应经 B-15 探活 helper 等面板可用")
        self.assertRegex(unconfirmed, r"\bwhile\s*\(", "未确认时要持续等待，而不是等一轮就放弃")
        navs = [mm.start() for mm in re.finditer(r"\.Navigate\s*\(\s*Program\.ConsoleNavUrl\s*\)", unconfirmed)]
        self.assertEqual(len(navs), 1)
        self.assertLess(unconfirmed.index("RetryConsoleNavigateAsync("), navs[0],
                        "未确认分支里的 Navigate 只能在 RetryConsoleNavigateAsync 的导航回调里（先 Ping 认出 TLH 面板）")
        self.assertRegex(unconfirmed, r"\breturn\s*;", "Foreign/Down 等待后不得落到直接导航")
        tail = load[guard_end + 1:]
        self.assertRegex(tail, r"consoleView\.CoreWebView2\.Navigate\(Program\.ConsoleNavUrl\)",
                         "确认是 TLH 面板（Ok/Unauthorized）后仍按原样立即导航")


class ConsoleFormForeignPanelTest(unittest.TestCase):
    """浮出控制台：未确认是 TLH 面板（Foreign/Down）时不导航外站，等面板可用后再走既有重试。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _read("ConsoleForm.cs")
        cls.boot, cls.boot_masked = _method_pair(
            cls.src, "private async System.Threading.Tasks.Task BootAsync()")
        cls.wait, cls.wait_masked = _method_pair(
            cls.src, "private async System.Threading.Tasks.Task WaitForPanelAsync()")

    def _unconfirmed_if(self):
        return re.search(
            r"\bif\s*\(\s*probe\s*!=\s*Program\.PanelProbeResult\.Ok\s*&&\s*"
            r"probe\s*!=\s*Program\.PanelProbeResult\.Unauthorized\s*\)\s*\{", self.boot_masked)

    def test_unconfirmed_panel_branch_does_not_navigate(self):
        pm = re.search(
            r"Program\.PanelProbeResult\s+probe\s*=\s*Program\.ProbePanel\(Program\.PingUrl\)\s*;",
            self.boot_masked)
        self.assertIsNotNone(pm, "ConsoleForm.BootAsync 必须先 ProbePanel 确认面板身份")
        self.assertIn("Program.PanelProbeResult.Foreign", self.boot_masked, "Foreign 应保留日志提示")
        fm = self._unconfirmed_if()
        self.assertIsNotNone(fm, "未确认是 TLH 面板（Foreign/Down）时不得直接导航")
        self.assertGreater(fm.start(), pm.start())
        body, _ = _if_block(self.boot_masked, fm)
        self.assertNotIn("Navigate", body, "Foreign/Down 分支不得 Navigate 外站")
        self.assertIn("WaitForPanelAsync", body, "应保持空白并等待面板可用")
        self.assertIn("LogShell", self.boot_masked[:fm.start()], "Foreign 时应记一条日志")

    def test_direct_navigate_is_after_guard_and_retry_is_gated(self):
        fm = self._unconfirmed_if()
        _, guard_end = _if_block(self.boot_masked, fm)
        navs = [mm.start() for mm in
                re.finditer(r"\.Navigate\s*\(\s*Program\.ConsoleNavUrl\s*\)", self.boot_masked)]
        self.assertEqual(len(navs), 2,
                         "BootAsync 只应有两处 ConsoleUrl 导航：B-15 重试回调 + 确认面板后的直接导航")
        retry_pos, direct_pos = navs
        handler = self.boot_masked.index("view.CoreWebView2.NavigationCompleted")
        self.assertGreater(retry_pos, handler)
        self.assertLess(retry_pos, fm.start())
        self.assertGreater(retry_pos, self.boot_masked.index("Program.RetryConsoleNavigateAsync(", handler),
                           "导航后的失败重试仍必须经 RetryConsoleNavigateAsync 的 /api/ping 门禁")
        self.assertGreater(direct_pos, guard_end, "直接导航只能在未确认/等待分支之后")
        self.assertNotIn("Navigate", self.boot_masked[guard_end + 1:navs[-1]])

    def test_wait_helper_uses_existing_retry_loop(self):
        self.assertRegex(self.wait_masked, r"\bwhile\s*\(", "窗口存活期间应持续等待面板可用")
        self.assertIn("Program.RetryConsoleNavigateAsync", self.wait_masked)
        self.assertLess(self.wait_masked.index("Program.RetryConsoleNavigateAsync"),
                        self.wait_masked.index(".Navigate(Program.ConsoleNavUrl)"),
                        "等待 helper 的导航必须在 RetryConsoleNavigateAsync 回调里（先 Ping 认出 TLH 面板）")


class AutoLoginNavigationTest(unittest.TestCase):
    """L1 自动登录：基础 URL 常量不变，WebView2 导航与外部链接走带 token 的登录地址。"""

    @classmethod
    def setUpClass(cls):
        cls.program = _read("Program.cs")
        cls.main = _read("MainForm.cs")
        cls.console = _read("ConsoleForm.cs")
        cls.urls = _read("ProgramUrls.cs")
        cls.window = _read("WindowMemory.cs")
        cls.tests = (ROOT / "chat-app" / "tests" / "MiniJsonTests.cs").read_text(encoding="utf-8-sig")

    def test_base_url_constants_stay_for_api_and_probes(self):
        self.assertIn('internal const string ChatUrl = "http://127.0.0.1:8090/chat";', self.program)
        self.assertIn('internal const string ConsoleUrl = "http://127.0.0.1:8090";', self.program)
        self.assertIn('internal const string PingUrl = "http://127.0.0.1:8090/api/ping";', self.program)
        self.assertIn('Program.ConsoleUrl + "/api/exit"', self.window,
                      "API 拼接必须继续用 ConsoleUrl 基础常量，不能改成登录地址")

    def test_login_url_helper_is_pure_and_test_build_compiles_it(self):
        self.assertIn("internal static string LoginUrlFor(string targetUrl, string token)", self.urls)
        self.assertIn("http://127.0.0.1:8090/?token=", self.urls)
        self.assertIn("Uri.EscapeDataString(token)", self.urls)
        self.assertIn("Uri.EscapeDataString(next)", self.urls)
        for dep in ("System.Windows.Forms", "Microsoft.Web.WebView2", "ConfToken("):
            self.assertNotIn(dep, self.urls,
                             "ProgramUrls.cs 必须是纯逻辑（build.ps1 -Test 单独编译，不引 WinForms/WebView2/配置）")
        build = (ROOT / "chat-app" / "build.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("src\\ProgramUrls.cs", build)
        self.assertIn("Program.LoginUrlFor", self.tests, "MiniJsonTests 要覆盖 LoginUrlFor 纯函数")

    def test_nav_urls_read_token_and_pass_through_login_helper(self):
        self.assertIn("LoginUrlFor(ChatUrl, ConfToken())", self.program)
        self.assertIn("LoginUrlFor(ConsoleUrl, ConfToken())", self.program)

    def test_every_webview_navigation_uses_login_url(self):
        self.assertNotRegex(_mask_cs(self.main),
                            r"\.Navigate\s*\(\s*Program\.(?:Chat|Console)Url\s*\)",
                            "MainForm 仍有 Navigate 基础 URL：会绕过自动登录")
        self.assertNotRegex(_mask_cs(self.console),
                            r"\.Navigate\s*\(\s*Program\.(?:Chat|Console)Url\s*\)",
                            "ConsoleForm 仍有 Navigate 基础 URL：会绕过自动登录")
        self.assertEqual(len(re.findall(r"\.Navigate\s*\(\s*Program\.ChatNavUrl\s*\)", _mask_cs(self.main))), 2)
        self.assertEqual(len(re.findall(r"\.Navigate\s*\(\s*Program\.ConsoleNavUrl\s*\)", _mask_cs(self.main))), 3)
        self.assertEqual(len(re.findall(r"\.Navigate\s*\(\s*Program\.ConsoleNavUrl\s*\)", _mask_cs(self.console))), 3)
        self.assertIn('Navigate("about:blank")', self.main, "浮出时内嵌控制台清空页面的行为不变")

    def test_open_external_converts_panel_links_before_scheme_guard(self):
        method, _ = _method_pair(self.program, "internal static void OpenExternal(string url)")
        self.assertIn("ConfToken()", method)
        self.assertIn("LoginUrlFor(url, token)", method)
        self.assertLess(method.index("LoginUrlFor(url, token)"), method.index("Uri.TryCreate"),
                        "外链要先换成自动登录地址，再走既有 URI 解析与 scheme 白名单")
        self.assertLess(method.index("LoginUrlFor(url, token)"), method.index("Process.Start"))
        self.assertRegex(method,
                         r'if\s*\(\s*scheme\s*!=\s*"http"\s*&&\s*scheme\s*!=\s*"https"\s*&&\s*scheme\s*!=\s*"mailto"\s*\)',
                         "非法 scheme 的白名单拦截不能丢")


if __name__ == "__main__":
    unittest.main()
