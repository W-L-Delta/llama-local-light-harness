// PickFile.cs —— W9 原生文件选择框（WebView2 外壳内的 WinForms 对话框）
//
// 页面在 WebView2 里通过 window.chrome.webview.postMessage 发来
//     {"type":"pick-file","id":"...","kind":"lora","startDir":"...","title":"...","multi":true}
// 这里在 UI 线程弹 OpenFileDialog，并把结果 PostWebMessageAsJson 回给页面：
//     {"type":"pick-file-result","id":"...","ok":true,"path":"...","paths":["..."]}
// kind=lora/skill 支持 multi（bool 或 "true"/"1" 字符串）；其余 kind 保持单选。
// 取消返回 ok:false + canceled:true（不是错误）。没有外壳时页面会改调面板的
// POST /api/pick-file（PowerShell / zenity / kdialog 实现）。

using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace LlamaChat
{
    internal static class PickFile
    {
        private static bool busy;

        internal static bool Handle(string raw, IWin32Window owner, CoreWebView2 sender)
        {
            Dictionary<string, object> msg = MiniJson.ParseObject(raw);
            if (msg == null || MiniJson.Str(msg, "type") != "pick-file") return false;
            if (sender == null) return true;

            string id = MiniJson.Str(msg, "id");
            string kind = MiniJson.Str(msg, "kind");
            string title = MiniJson.Str(msg, "title");
            string start = MiniJson.Str(msg, "startDir");
            if (kind != "model" && kind != "mtp" && kind != "engram"
                && kind != "mmproj" && kind != "server" && kind != "lora" && kind != "skill")
            {
                Reply(sender, id, false, false, "", new string[0], "未知文件类型：" + kind);
                return true;
            }
            if (busy)
            {
                Reply(sender, id, false, false, "", new string[0], "另一个文件选择框已经打开");
                return true;
            }
            bool multi = false;
            if (kind == "lora" || kind == "skill")
            {
                multi = MiniJson.Bool(msg, "multi");
                if (!multi)
                {
                    string flag = MiniJson.Str(msg, "multi").Trim().ToLowerInvariant();
                    multi = flag == "true" || flag == "1";
                }
            }
            busy = true;
            try
            {
                if (title.Length == 0) title = "选择文件";
                string[] paths = new string[0];
                bool canceled = false;
                using (OpenFileDialog dlg = new OpenFileDialog())
                {
                    dlg.Title = title;
                    if (kind == "server")
                        dlg.Filter = "可执行文件 (*.exe)|*.exe|所有文件 (*.*)|*.*";
                    else if (kind == "skill")
                        dlg.Filter = "Markdown 文件 (*.md)|*.md|所有文件 (*.*)|*.*";
                    else
                        dlg.Filter = "GGUF 文件 (*.gguf)|*.gguf|所有文件 (*.*)|*.*";
                    dlg.CheckFileExists = true;
                    if (multi) dlg.Multiselect = true;
                    else dlg.Multiselect = false;
                    dlg.RestoreDirectory = true;
                    string init = StartDirectory(start);
                    if (init.Length > 0) dlg.InitialDirectory = init;
                    if (dlg.ShowDialog(owner) == DialogResult.OK)
                    {
                        if (multi) paths = dlg.FileNames;
                        else if (!string.IsNullOrEmpty(dlg.FileName)) paths = new string[] { dlg.FileName };
                    }
                    else canceled = true;
                }
                string path = paths.Length > 0 ? paths[0] : "";
                if (canceled) Reply(sender, id, false, true, "", new string[0], "");
                else if (paths.Length > 0) Reply(sender, id, true, false, path, paths, "");
                else Reply(sender, id, false, false, "", new string[0], "文件选择框没有返回路径");
            }
            catch (Exception ex)
            {
                Reply(sender, id, false, false, "", new string[0], ex.Message);
            }
            finally
            {
                busy = false;
            }
            return true;
        }

        private static string StartDirectory(string start)
        {
            try
            {
                string text = (start ?? "").Trim().Trim('"');
                if (text.Length == 0) return "";
                if (File.Exists(text))
                {
                    string dir = Path.GetDirectoryName(text);
                    return dir == null ? "" : dir;
                }
                if (Directory.Exists(text)) return text;
            }
            catch { }
            return "";
        }

        private static void Reply(CoreWebView2 sender, string id, bool ok, bool canceled,
                                  string path, string[] paths, string error)
        {
            StringBuilder list = new StringBuilder("[");
            if (paths != null)
            {
                for (int i = 0; i < paths.Length; i++)
                {
                    if (i > 0) list.Append(',');
                    list.Append(MiniJson.Quote(paths[i] ?? ""));
                }
            }
            list.Append(']');
            string json = "{\"type\":\"pick-file-result\",\"id\":" + MiniJson.Quote(id)
                + ",\"ok\":" + (ok ? "true" : "false")
                + ",\"canceled\":" + (canceled ? "true" : "false")
                + ",\"path\":" + MiniJson.Quote(path ?? "")
                + ",\"paths\":" + list.ToString()
                + ",\"error\":" + MiniJson.Quote(error ?? "") + "}";
            try { sender.PostWebMessageAsJson(json); } catch { }
        }
    }
}
