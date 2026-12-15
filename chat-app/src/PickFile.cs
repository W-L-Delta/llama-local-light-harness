// PickFile.cs —— W9 原生文件选择框（WebView2 外壳内的 WinForms 对话框）
//
// 页面在 WebView2 里通过 window.chrome.webview.postMessage 发来
//     {"type":"pick-file","id":"...","kind":"model","startDir":"...","title":"..."}
// 这里在 UI 线程弹 OpenFileDialog，并把结果 PostWebMessageAsJson 回给页面：
//     {"type":"pick-file-result","id":"...","ok":true,"path":"..."}
// 取消返回 ok:false + canceled:true（不是错误）。没有外壳时页面会改调面板的
// POST /api/pick-file（PowerShell / zenity / kdialog 实现）。

using System;
using System.Collections.Generic;
using System.IO;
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
                && kind != "mmproj" && kind != "server")
            {
                Reply(sender, id, false, false, "", "未知文件类型：" + kind);
                return true;
            }
            if (busy)
            {
                Reply(sender, id, false, false, "", "另一个文件选择框已经打开");
                return true;
            }
            busy = true;
            try
            {
                if (title.Length == 0) title = "选择文件";
                string path = "";
                bool canceled = false;
                using (OpenFileDialog dlg = new OpenFileDialog())
                {
                    dlg.Title = title;
                    dlg.Filter = kind == "server"
                        ? "可执行文件 (*.exe)|*.exe|所有文件 (*.*)|*.*"
                        : "GGUF 文件 (*.gguf)|*.gguf|所有文件 (*.*)|*.*";
                    dlg.CheckFileExists = true;
                    dlg.Multiselect = false;
                    dlg.RestoreDirectory = true;
                    string init = StartDirectory(start);
                    if (init.Length > 0) dlg.InitialDirectory = init;
                    if (dlg.ShowDialog(owner) == DialogResult.OK) path = dlg.FileName;
                    else canceled = true;
                }
                if (canceled) Reply(sender, id, false, true, "", "");
                else Reply(sender, id, path.Length > 0, false, path, path.Length > 0 ? "" : "文件选择框没有返回路径");
            }
            catch (Exception ex)
            {
                Reply(sender, id, false, false, "", ex.Message);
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
                                  string path, string error)
        {
            string json = "{\"type\":\"pick-file-result\",\"id\":" + MiniJson.Quote(id)
                + ",\"ok\":" + (ok ? "true" : "false")
                + ",\"canceled\":" + (canceled ? "true" : "false")
                + ",\"path\":" + MiniJson.Quote(path ?? "")
                + ",\"error\":" + MiniJson.Quote(error ?? "") + "}";
            try { sender.PostWebMessageAsJson(json); } catch { }
        }
    }
}
