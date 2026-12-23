// MiniJsonTests.cs —— 手写断言，由 build.ps1 -Test 编译成控制台程序运行。
// 不引测试框架：外壳只依赖 .NET Framework + WebView2，CI 里也不装 NuGet 测试包。
using System;
using System.Collections.Generic;
using LlamaChat;

internal static class MiniJsonTests
{
    private static int failed;

    private static void Check(string name, bool ok)
    {
        if (ok) return;
        failed++;
        Console.WriteLine("FAIL " + name);
    }

    private static void Eq(string name, string actual, string expected)
    {
        if (string.Equals(actual, expected, StringComparison.Ordinal)) return;
        failed++;
        Console.WriteLine("FAIL " + name + ": got [" + actual + "] want [" + expected + "]");
    }

    private static int Main()
    {
        Dictionary<string, object> m;

        m = MiniJson.ParseObject("{\"type\":\"theme\",\"caption\":\"#0b0f14\"}");
        Eq("theme.type", MiniJson.Str(m, "type"), "theme");
        Eq("theme.caption", MiniJson.Str(m, "caption"), "#0b0f14");

        // 核心回归：正文里出现 "theme"/"open-chat" 不能改变类型判断（旧的 IndexOf 会误判）
        m = MiniJson.ParseObject("{\"type\":\"notice\",\"text\":\"this text mentions \\\"theme\\\" and \\\"open-chat\\\"\"}");
        Eq("embedded.type", MiniJson.Str(m, "type"), "notice");
        Check("embedded.text", MiniJson.Str(m, "text").IndexOf("theme", StringComparison.Ordinal) > 0);

        m = MiniJson.ParseObject("{\"caption\":\"theme\"}");
        Eq("no-type", MiniJson.Str(m, "type"), "");

        m = MiniJson.ParseObject("{\"text\":\"a\\nb\\u4e2d\\t\\\"q\\\"\"}");
        Eq("escapes", MiniJson.Str(m, "text"), "a\nb中\t\"q\"");

        m = MiniJson.ParseObject("{\"n\":-1.5e3,\"b\":true,\"z\":null,\"arr\":[1,{\"k\":\"v\"}]}");
        Check("numbers", m != null && m.ContainsKey("n") && m.ContainsKey("arr"));
        Eq("string-missing", MiniJson.Str(m, "nope"), "");
        Eq("null-value", MiniJson.Str(m, "z"), "");

        Check("trailing-junk", MiniJson.ParseObject("{\"a\":1} x") == null);
        Check("broken", MiniJson.ParseObject("{\"a\":") == null);
        Check("empty", MiniJson.ParseObject("") == null);
        Eq("null-obj", MiniJson.Str(null, "type"), "");
        Check("top-level-array", MiniJson.ParseObject("[1,2]") == null);

        // W9：文件选择结果要作为 JSON 回传给页面，引号/反斜杠/换行/中文都要能往返
        Eq("quote", MiniJson.Quote("a\"b\\c\n中"), "\"a\\\"b\\\\c\\n中\"");
        m = MiniJson.ParseObject("{\"v\":" + MiniJson.Quote("x\"y\n中") + "}");
        Eq("quote-roundtrip", MiniJson.Str(m, "v"), "x\"y\n中");
        Eq("quote-null", MiniJson.Quote(null), "\"\"");

        // B-16：/api/ping 只认 {"ok": true}；别的服务占 8090 返回 200 不能当面板活着
        Check("bool.ok-true", MiniJson.Bool(MiniJson.ParseObject("{\"ok\": true}"), "ok"));
        Check("bool.ok-false", !MiniJson.Bool(MiniJson.ParseObject("{\"ok\": false}"), "ok"));
        Check("bool.ok-number", !MiniJson.Bool(MiniJson.ParseObject("{\"ok\": 1}"), "ok"));
        Check("bool.ok-string", !MiniJson.Bool(MiniJson.ParseObject("{\"ok\": \"true\"}"), "ok"));
        Check("bool.ok-missing", !MiniJson.Bool(MiniJson.ParseObject("{\"other\": 1}"), "ok"));
        Check("bool.ok-html", !MiniJson.Bool(MiniJson.ParseObject("<html>ok</html>"), "ok"));
        Check("bool.null-default", MiniJson.Bool(null, "ok", true));

        // B-14：外壳消息按 JSON type 分发；正文里出现 open-console/lang/theme 字样不能误触发
        Eq("msg.open-console", WebMessage.Kind("{\"type\":\"open-console\"}"), "open-console");
        Eq("msg.open-console-in-value",
           WebMessage.Kind("{\"type\":\"notice\",\"text\":\"please click open-console now\"}"), "notice");
        Eq("msg.open-console-quoted",
           WebMessage.Kind("{\"type\":\"notice\",\"text\":\"\\\"open-console\\\"\"}"), "notice");
        Eq("msg.lang-in-value",
           WebMessage.Kind("{\"type\":\"chat\",\"text\":\"lang and theme are just words\"}"), "chat");
        Eq("msg.open-chat-in-value",
           WebMessage.Kind("{\"type\":\"notice\",\"text\":\"open-chat\"}"), "notice");
        Eq("msg.open-chat", WebMessage.Kind("{\"type\":\"open-chat\"}"), "open-chat");
        Eq("msg.theme", WebMessage.Kind("{\"type\":\"theme\",\"caption\":\"#0b0f14\"}"), "theme");
        Eq("msg.theme-accent",
           WebMessage.Field("{\"type\":\"theme\",\"caption\":\"#0b0f14\",\"accent\":\"#4d6aff\"}", "accent"),
           "#4d6aff");
        Eq("msg.theme-missing-field", WebMessage.Field("{\"type\":\"theme\"}", "accent"), "");
        Eq("msg.not-json", WebMessage.Kind("open-console"), "");
        Eq("msg.type-number", WebMessage.Kind("{\"type\":123}"), "");
        Eq("msg.lang-value", WebMessage.Field("{\"type\":\"lang\",\"value\":\"en\"}", "value"), "en");

        // B-16：FindPythonw 的候选顺序（注入假文件系统，不依赖本机装没装 Python）
        // 1) PATH 里的 pythonw 优先；py/pyw 只在最后兜底
        var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            @"C:\Tools\pythonw.exe", @"C:\Windows\pyw.exe",
            @"C:\Users\u\AppData\Local\Microsoft\WindowsApps\pythonw.exe" };
        PythonCommand py = PythonFinder.Find(
            @"C:\missing;C:\Tools", @"C:\Users\u\AppData\Local", @"C:\Program Files", @"C:\Windows",
            path => files.Contains(path), root => new string[0]);
        Check("py.path-pythonw",
              py != null && py.Exe == @"C:\Tools\pythonw.exe" && py.Prefix.Length == 0);

        // 2) PATH 没有时找 Microsoft Store 的 WindowsApps 别名
        files = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            @"C:\Users\u\AppData\Local\Microsoft\WindowsApps\python.exe" };
        py = PythonFinder.Find(
            @"C:\missing", @"C:\Users\u\AppData\Local", @"C:\Program Files", @"C:\Windows",
            path => files.Contains(path), root => new string[0]);
        Check("py.store-alias",
              py != null && py.Exe == @"C:\Users\u\AppData\Local\Microsoft\WindowsApps\python.exe");

        // 3) 当前账户安装目录按版本号倒序（Python312 优先于 Python39）
        files = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            @"C:\Users\u\AppData\Local\Programs\Python\Python39\pythonw.exe",
            @"C:\Users\u\AppData\Local\Programs\Python\Python312\pythonw.exe" };
        string[] pyDirs = new string[] {
            @"C:\Users\u\AppData\Local\Programs\Python\Python39",
            @"C:\Users\u\AppData\Local\Programs\Python\Python312" };
        bool askedLocal = false;
        py = PythonFinder.Find(
            @"C:\missing", @"C:\Users\u\AppData\Local", @"C:\Program Files", @"C:\Windows",
            path => files.Contains(path),
            root => {
                if (root.EndsWith(@"\Programs\Python", StringComparison.OrdinalIgnoreCase)) { askedLocal = true; return pyDirs; }
                return new string[0];
            });
        Check("py.local-version-order",
              askedLocal && py != null && py.Exe == @"C:\Users\u\AppData\Local\Programs\Python\Python312\pythonw.exe");

        // 4) 既有当前账户安装优先于 Store 别名（保持老机器上的选择不变）
        files = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
            @"C:\Users\u\AppData\Local\Programs\Python\Python312\pythonw.exe",
            @"C:\Users\u\AppData\Local\Microsoft\WindowsApps\pythonw.exe" };
        pyDirs = new string[] { @"C:\Users\u\AppData\Local\Programs\Python\Python312" };
        py = PythonFinder.Find(
            @"C:\missing", @"C:\Users\u\AppData\Local", @"C:\Program Files", @"C:\Windows",
            path => files.Contains(path),
            root => root.EndsWith(@"\Programs\Python", StringComparison.OrdinalIgnoreCase) ? pyDirs : new string[0]);
        Check("py.local-before-store",
              py != null && py.Exe == @"C:\Users\u\AppData\Local\Programs\Python\Python312\pythonw.exe");

        // 5) 只有 pyw.exe 时用 `-3` 启动（支持 Store/自定义目录的 py -3）
        files = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { @"C:\Windows\pyw.exe" };
        py = PythonFinder.Find(
            @"C:\missing", @"C:\Users\u\AppData\Local", @"C:\Program Files", @"C:\Windows",
            path => files.Contains(path), root => new string[0]);
        Check("py.launcher-py3",
              py != null && py.Exe == @"C:\Windows\pyw.exe"
              && py.Prefix.Length == 1 && py.Prefix[0] == "-3");

        // 6) 只有 PATH 里 python.exe（没有 pythonw/Store/启动器）时也能兜底
        files = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { @"C:\Py\python.exe" };
        py = PythonFinder.Find(
            @"C:\Py", @"C:\Users\u\AppData\Local", @"C:\Program Files", @"C:\Windows",
            path => files.Contains(path), root => new string[0]);
        Check("py.path-python-fallback", py != null && py.Exe == @"C:\Py\python.exe");

        // 7) 一个都没有 → null（EnsurePanelAsync 据此提示「找不到 Python」）
        py = PythonFinder.Find(
            @"C:\missing", @"C:\Users\u\AppData\Local", @"C:\Program Files", @"C:\Windows",
            path => false, root => new string[0]);
        Check("py.none", py == null);

        // 面板 URL 判定（IsPanelUrl 与自动登录共用）：只认回环 8090 的 http
        Check("panel.http-ipv4", Program.IsPanelHttpUri(new Uri("http://127.0.0.1:8090/chat")));
        Check("panel.http-localhost", Program.IsPanelHttpUri(new Uri("http://localhost:8090")));
        Check("panel.reject-https", !Program.IsPanelHttpUri(new Uri("https://127.0.0.1:8090/chat")));
        Check("panel.reject-port", !Program.IsPanelHttpUri(new Uri("http://127.0.0.1:8091/chat")));
        Check("panel.reject-host", !Program.IsPanelHttpUri(new Uri("http://example.com:8090/chat")));
        Check("panel.null", !Program.IsPanelHttpUri(null));

        // L1 自动登录：面板页 URL → /?token=...&next=...（纯函数，不读配置）
        // token 为空或目标不是面板 URL 时原样返回；token 与 next 都必须 URL 编码。
        Eq("login.no-token-chat", Program.LoginUrlFor("http://127.0.0.1:8090/chat", ""),
           "http://127.0.0.1:8090/chat");
        Eq("login.no-token-root", Program.LoginUrlFor("http://127.0.0.1:8090", ""), "http://127.0.0.1:8090");
        Eq("login.no-token-null", Program.LoginUrlFor(null, ""), null);
        Eq("login.plain-chat", Program.LoginUrlFor("http://127.0.0.1:8090/chat", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2Fchat");
        Eq("login.plain-root", Program.LoginUrlFor("http://127.0.0.1:8090", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2F");
        Eq("login.root-slash", Program.LoginUrlFor("http://127.0.0.1:8090/", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2F");
        Eq("login.localhost", Program.LoginUrlFor("http://localhost:8090/chat", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2Fchat");
        Eq("login.chat-html", Program.LoginUrlFor("http://127.0.0.1:8090/chat.html", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2Fchat.html");
        Eq("login.index-html", Program.LoginUrlFor("http://127.0.0.1:8090/index.html", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2Findex.html");
        Eq("login.encode-token", Program.LoginUrlFor("http://127.0.0.1:8090/chat", "a+b/c=%& x"),
           "http://127.0.0.1:8090/?token=a%2Bb%2Fc%3D%25%26%20x&next=%2Fchat");
        string loginQuery = Program.LoginUrlFor("http://127.0.0.1:8090/chat?x=1&next=/evil", "secret");
        Eq("login.drop-query", loginQuery, "http://127.0.0.1:8090/?token=secret&next=%2Fchat");
        Check("login.single-question-mark", loginQuery.Split('?').Length == 2);
        // next 只认白名单路径：尾斜杠/未知路径回落 "/"（与面板 safe_next 精确一致），不接受任意外部目标
        Eq("login.trailing-slash", Program.LoginUrlFor("http://127.0.0.1:8090/chat/", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2F");
        Eq("login.unknown-path", Program.LoginUrlFor("http://127.0.0.1:8090/other?x=1", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2F");
        Eq("login.double-slash-path", Program.LoginUrlFor("http://127.0.0.1:8090//evil.example/chat", "secret"),
           "http://127.0.0.1:8090/?token=secret&next=%2F");
        Eq("login.not-panel-host", Program.LoginUrlFor("http://example.com:8090/chat", "secret"),
           "http://example.com:8090/chat");
        Eq("login.not-panel-port", Program.LoginUrlFor("http://127.0.0.1:18090/chat", "secret"),
           "http://127.0.0.1:18090/chat");
        Eq("login.https", Program.LoginUrlFor("https://127.0.0.1:8090/chat", "secret"),
           "https://127.0.0.1:8090/chat");
        Eq("login.about-blank", Program.LoginUrlFor("about:blank", "secret"), "about:blank");
        Eq("login.bad-scheme", Program.LoginUrlFor("javascript:alert(1)", "secret"), "javascript:alert(1)");
        Eq("login.not-a-url", Program.LoginUrlFor("not a url", "secret"), "not a url");
        Eq("login.no-token-not-panel", Program.LoginUrlFor("https://example.com/x", ""), "https://example.com/x");

        if (failed == 0)
        {
            Console.WriteLine("MiniJson: all checks passed");
            return 0;
        }
        Console.WriteLine("MiniJson: " + failed + " check(s) failed");
        return 1;
    }
}
