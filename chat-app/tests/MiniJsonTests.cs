// MiniJsonTests.cs —— 手写断言，由 build.ps1 -Test 编译成控制台程序运行。
// 不引测试框架：外壳只依赖 .NET Framework + WebView2，CI 里也不装 NuGet 测试包。
using System;
using System.Collections.Generic;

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

        if (failed == 0)
        {
            Console.WriteLine("MiniJson: all checks passed");
            return 0;
        }
        Console.WriteLine("MiniJson: " + failed + " check(s) failed");
        return 1;
    }
}
