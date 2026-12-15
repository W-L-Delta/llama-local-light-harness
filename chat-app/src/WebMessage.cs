// WebMessage.cs —— WebView2 消息字段解析（B-14）
//
// 外壳以前在聊天页用字符串 IndexOf 嗅探（open-console/lang/theme 等）并手写 JSON 扫描，
// 消息正文里只要出现这些字样就会误触发切页/改语言/改主题（审计 W4-27 只落地了控制台侧）。
// 这里把「type 字段 / 顶层字符串字段」统一成纯函数：MainForm/ConsoleForm 都走它，
// 并能在 MiniJsonTests 里直接测「值里含 open-console 但 type 不同」的场景。
using System;

namespace LlamaChat
{
    internal static class WebMessage
    {
        /// <summary>消息类型（JSON 的 type 字段）；解析失败/缺失返回空串。</summary>
        public static string Kind(string raw)
        {
            return MiniJson.Str(MiniJson.ParseObject(raw), "type");
        }

        /// <summary>顶层字符串字段；缺失/类型不符/解析失败返回空串。</summary>
        public static string Field(string raw, string key)
        {
            return MiniJson.Str(MiniJson.ParseObject(raw), key);
        }
    }
}
