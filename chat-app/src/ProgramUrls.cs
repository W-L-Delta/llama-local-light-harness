// ProgramUrls.cs —— 面板地址与自动登录地址（纯逻辑，MiniJsonTests 直接测）
//
// 面板设了 [panel] token 时，浏览器要先访问 /?token=...&next=... 换到登录 cookie；
// ChatUrl / ConsoleUrl 仍是基础地址，API 拼接与探活都不走这里。

using System;

namespace LlamaChat
{
    internal static partial class Program
    {
        // 面板登录后的 next 只认这几个站内路径；与面板侧 safe_next 精确一致。
        private static bool IsLoginNextPath(string path)
        {
            return path == "/" || path == "/chat" || path == "/chat.html" || path == "/index.html";
        }

        // 面板只监听回环 8090 的 http；WebView2 导航白名单与自动登录共用这一判定。
        internal static bool IsPanelHttpUri(Uri u)
        {
            if (u == null || u.Scheme != Uri.UriSchemeHttp || u.Port != 8090) return false;
            string host = u.Host.ToLowerInvariant();
            return host == "127.0.0.1" || host == "localhost" || host == "::1";
        }

        /// <summary>
        /// 把面板页 URL 转成自动登录地址：http://127.0.0.1:8090/?token=...&next=...
        /// token 为空、targetUrl 为空/解析失败/不是面板 URL 时原样返回；next 只取
        /// target 的 AbsolutePath（丢弃 query/fragment）精确命中白名单才用，否则回落 "/"。
        /// </summary>
        internal static string LoginUrlFor(string targetUrl, string token)
        {
            if (string.IsNullOrEmpty(targetUrl) || string.IsNullOrEmpty(token)) return targetUrl;
            Uri target;
            if (!Uri.TryCreate(targetUrl, UriKind.Absolute, out target)) return targetUrl;
            if (!IsPanelHttpUri(target)) return targetUrl;
            string path = target.AbsolutePath;
            string next = IsLoginNextPath(path) ? path : "/";
            return "http://127.0.0.1:8090/?token=" + Uri.EscapeDataString(token)
                + "&next=" + Uri.EscapeDataString(next);
        }
    }
}
