// MiniJson.cs —— 外壳用的极简 JSON 解析器（只用 BCL，C# 5 兼容）
//
// 背景（审计 W4-27）：Program.StrField 以前用 IndexOf("\"key\"") 扫字符串，
// 只要消息正文里出现 "theme" / "open-chat" 这类字面量就会被误判。这里换成
// 真正的递归下降解析：只支持 JSON 的子集，但足够覆盖 WebView2 的 postMessage。
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

internal static class MiniJson
{
    /// <summary>解析顶层对象；失败返回 null（调用方当作「没有字段」处理）。</summary>
    public static Dictionary<string, object> ParseObject(string text)
    {
        if (string.IsNullOrEmpty(text)) return null;
        int pos = 0;
        try
        {
            object value = ParseValue(text, ref pos);
            SkipWs(text, ref pos);
            if (pos != text.Length) return null;      // 尾部还有垃圾：不猜
            return value as Dictionary<string, object>;
        }
        catch (Exception)
        {
            return null;
        }
    }

    /// <summary>取字符串字段；缺失/类型不符/解析失败统一返回空串。</summary>
    public static string Str(Dictionary<string, object> obj, string key)
    {
        if (obj == null) return "";
        object value;
        if (!obj.TryGetValue(key, out value) || value == null) return "";
        string s = value as string;
        return s == null ? "" : s;
    }

    /// <summary>取布尔字段；缺失/类型不符/解析失败返回 fallback。</summary>
    public static bool Bool(Dictionary<string, object> obj, string key, bool fallback = false)
    {
        if (obj == null) return fallback;
        object value;
        if (!obj.TryGetValue(key, out value) || !(value is bool)) return fallback;
        return (bool)value;
    }

    /// <summary>把字符串编码成 JSON 字符串字面量（给页面回传文件选择结果用）。</summary>
    public static string Quote(string value)
    {
        StringBuilder sb = new StringBuilder("\"");
        if (value != null)
        {
            foreach (char c in value)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < ' ') sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
        }
        sb.Append('"');
        return sb.ToString();
    }

    private static object ParseValue(string s, ref int i)
    {
        SkipWs(s, ref i);
        if (i >= s.Length) throw new FormatException("eof");
        char c = s[i];
        if (c == '{') return ParseObj(s, ref i);
        if (c == '[') return ParseArr(s, ref i);
        if (c == '"') return ParseStr(s, ref i);
        if (c == 't') { Expect(s, ref i, "true"); return true; }
        if (c == 'f') { Expect(s, ref i, "false"); return false; }
        if (c == 'n') { Expect(s, ref i, "null"); return null; }
        return ParseNum(s, ref i);
    }

    private static Dictionary<string, object> ParseObj(string s, ref int i)
    {
        Dictionary<string, object> obj = new Dictionary<string, object>(StringComparer.Ordinal);
        i++;                                     // {
        SkipWs(s, ref i);
        if (i < s.Length && s[i] == '}') { i++; return obj; }
        while (true)
        {
            SkipWs(s, ref i);
            if (i >= s.Length || s[i] != '"') throw new FormatException("key");
            string key = ParseStr(s, ref i);
            SkipWs(s, ref i);
            if (i >= s.Length || s[i] != ':') throw new FormatException("colon");
            i++;
            obj[key] = ParseValue(s, ref i);
            SkipWs(s, ref i);
            if (i >= s.Length) throw new FormatException("eof");
            if (s[i] == ',') { i++; continue; }
            if (s[i] == '}') { i++; return obj; }
            throw new FormatException("sep");
        }
    }

    private static List<object> ParseArr(string s, ref int i)
    {
        List<object> list = new List<object>();
        i++;                                     // [
        SkipWs(s, ref i);
        if (i < s.Length && s[i] == ']') { i++; return list; }
        while (true)
        {
            list.Add(ParseValue(s, ref i));
            SkipWs(s, ref i);
            if (i >= s.Length) throw new FormatException("eof");
            if (s[i] == ',') { i++; continue; }
            if (s[i] == ']') { i++; return list; }
            throw new FormatException("sep");
        }
    }

    private static string ParseStr(string s, ref int i)
    {
        StringBuilder sb = new StringBuilder();
        i++;                                     // "
        while (i < s.Length)
        {
            char c = s[i++];
            if (c == '"') return sb.ToString();
            if (c != '\\') { sb.Append(c); continue; }
            if (i >= s.Length) break;
            char e = s[i++];
            switch (e)
            {
                case '"': sb.Append('"'); break;
                case '\\': sb.Append('\\'); break;
                case '/': sb.Append('/'); break;
                case 'b': sb.Append('\b'); break;
                case 'f': sb.Append('\f'); break;
                case 'n': sb.Append('\n'); break;
                case 'r': sb.Append('\r'); break;
                case 't': sb.Append('\t'); break;
                case 'u':
                    if (i + 4 > s.Length) throw new FormatException("u");
                    int code = int.Parse(s.Substring(i, 4), NumberStyles.HexNumber,
                                         CultureInfo.InvariantCulture);
                    sb.Append((char)code);
                    i += 4;
                    break;
                default: throw new FormatException("escape");
            }
        }
        throw new FormatException("unterminated string");
    }

    private static object ParseNum(string s, ref int i)
    {
        int start = i;
        while (i < s.Length && ("+-0123456789.eE".IndexOf(s[i]) >= 0)) i++;
        string text = s.Substring(start, i - start);
        double value;
        if (!double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out value))
            throw new FormatException("number");
        return value;
    }

    private static void Expect(string s, ref int i, string literal)
    {
        if (i + literal.Length > s.Length ||
            string.CompareOrdinal(s, i, literal, 0, literal.Length) != 0)
            throw new FormatException(literal);
        i += literal.Length;
    }

    private static void SkipWs(string s, ref int i)
    {
        while (i < s.Length)
        {
            char c = s[i];
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n') i++;
            else break;
        }
    }
}
