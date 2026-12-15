// WindowMemory.cs —— 窗口尺寸/位置的持久化（主窗口和控制台各存一份）；关窗询问与面板 POST 小工具

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Net;
using System.Windows.Forms;

namespace LlamaChat
{
    internal static class WindowMemory
    {
        private static string FileFor(string name)
        {
            return Path.Combine(Program.StateDir, name + ".txt");
        }

        // B-20/§4.1：原 defaultMaximized 参数两个调用点都传 false、分支永不触达，已删除
        // （首次运行 = 没有记录，保留窗体构造时的默认尺寸/位置）。
        public static void Restore(Form f, string name)
        {
            bool applied = false;
            try
            {
                string file = FileFor(name);
                if (File.Exists(file))
                {
                    string[] p = File.ReadAllText(file).Split(',');
                    int w, h, x, y, state = 0;
                    if (p.Length >= 4 && int.TryParse(p[0], out w) && int.TryParse(p[1], out h)
                        && int.TryParse(p[2], out x) && int.TryParse(p[3], out y))
                    {
                        if (p.Length > 4) int.TryParse(p[4], out state);
                        if (w > 0 && h > 0)
                        {
                            // 夹进工作区：以前只夹了尺寸、没夹位置，窗口可能一开就有一截在屏幕外，
                            // 标题栏被切成半截（README 的「浮出控制台」截图就是这么来的）。
                            Rectangle wa = Screen.FromPoint(new Point(x, y)).WorkingArea;
                            int nw = Math.Min(w, wa.Width);
                            int nh = Math.Min(h, wa.Height);
                            int nx = Math.Min(Math.Max(x, wa.Left), wa.Right - nw);
                            int ny = Math.Min(Math.Max(y, wa.Top), wa.Bottom - nh);
                            var rect = new Rectangle(nx, ny, nw, nh);
                            bool visible = false;
                            foreach (Screen sc in Screen.AllScreens)
                            {
                                if (sc.WorkingArea.IntersectsWith(rect)) { visible = true; break; }
                            }
                            if (visible)
                            {
                                f.StartPosition = FormStartPosition.Manual;
                                f.Bounds = rect;
                                applied = true;
                            }
                        }
                        // 上次是最大化：先还原 RestoreBounds 再最大化。
                        // 以前只设 WindowState 不设 Bounds，取消最大化会掉回构造时的尺寸。
                        if (state == 2 && applied) f.WindowState = FormWindowState.Maximized;
                    }
                }
            }
            catch { }
            // 没有记录（首次运行）时保留构造时的默认布局；原 defaultMaximized 分支已删除
        }

        public static void Save(Form f, string name)
        {
            try
            {
                Rectangle r = f.WindowState == FormWindowState.Normal ? f.Bounds : f.RestoreBounds;
                if (r.Width <= 0 || r.Height <= 0) return;
                File.WriteAllText(FileFor(name), string.Format("{0},{1},{2},{3},{4}",
                    r.Width, r.Height, r.Left, r.Top, (int)f.WindowState));
            }
            catch { }
        }

        // 点右上角 × 时问一句：要不要连模型服务一起停掉。
        // 「是」= 停 llama-server → 关保活 → 退出面板（下次启动自动恢复保活状态）
        // 「否」= 只关窗口，模型继续在后台跑
        internal static void AskShutdownOnClose(Form f)
        {
            bool confirmed = false;
            f.FormClosing += delegate (object s, FormClosingEventArgs e)
            {
                if (confirmed || e.CloseReason == CloseReason.WindowsShutDown) return;
                DialogResult r = MessageBox.Show(f,
                    "关闭前是否停止模型服务？\n\n" +
                    "【是】停止 llama-server、关闭保活任务，并退出面板\n" +
                    "         （下次打开会自动恢复到现在的保活状态）\n" +
                    "【否】只关闭窗口，模型继续在后台运行",
                    "TL Harness", MessageBoxButtons.YesNo, MessageBoxIcon.Question);
                if (r != DialogResult.Yes) return;
                confirmed = true;
                // 面板可能已经退出、或者配了 token（旧版面板还没重启）——失败就自己禁用保活任务，
                // 否则用户以为停了，3 分钟后保活又把 llama-server 拉起来。
                bool ok = PostJson(Program.ConsoleUrl + "/api/exit", "{\"restore_keepalive\":true}", 3000);
                if (!ok)
                {
                    try
                    {
                        var psi = new ProcessStartInfo("schtasks",
                            "/Change /TN tlh-keepalive /DISABLE")
                        {
                            UseShellExecute = false,
                            CreateNoWindow = true,
                        };
                        using (var p = Process.Start(psi)) p.WaitForExit(5000);
                    }
                    catch { }
                }
            };
        }

        internal static bool PostJson(string url, string json, int timeoutMs)
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = "POST";
                req.ContentType = "application/json";
                req.Timeout = timeoutMs;
                req.Proxy = null;
                string token = Program.ConfToken();
                if (token.Length > 0) req.Headers["X-Panel-Token"] = token;
                byte[] body = Encoding.UTF8.GetBytes(json);
                req.ContentLength = body.Length;
                using (var stream = req.GetRequestStream()) stream.Write(body, 0, body.Length);
                using (var resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode >= 200 && (int)resp.StatusCode < 300;
                }
            }
            catch { return false; }
        }

        // 关闭时保存；拖动/缩放停手 0.7 秒后也存一次（防止异常退出丢尺寸）
        public static void Track(Form f, string name)
        {
            var timer = new System.Windows.Forms.Timer { Interval = 700 };
            timer.Tick += delegate { timer.Stop(); Save(f, name); };
            f.Resize += delegate { timer.Stop(); timer.Start(); };
            f.Move += delegate { timer.Stop(); timer.Start(); };
            f.FormClosing += delegate { timer.Stop(); Save(f, name); };
        }
    }
}
