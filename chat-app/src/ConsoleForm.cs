// ConsoleForm.cs —— 程序内的 TL Harness 控制台（再开一个 WebView2，指向面板 8090）

using System;
using System.Drawing;
using System.IO;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace LlamaChat
{
    internal sealed class ConsoleForm : Form
    {
        private readonly WebView2 view;
        private bool navRetrying;                  // 重试循环进行中：避免多次导航失败叠加多个重试

        /// <summary>#rrggbb 解析；失败就用兜底色。</summary>
        private static Color HexColor(string hex, Color fallback)
        {
            if (!string.IsNullOrEmpty(hex) && hex.Length >= 7 && hex[0] == '#')
            {
                int v;
                if (int.TryParse(hex.Substring(1, 6), System.Globalization.NumberStyles.HexNumber, null, out v))
                    return Color.FromArgb((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
            }
            return fallback;
        }

        public ConsoleForm()
        {
            // 上次的主题色先铺上：浮出控制台时不会先闪一下深色再变过来
            string[] savedTheme = Program.ReadTheme();
            Color startBg = HexColor(savedTheme.Length > 0 ? savedTheme[0] : "",
                                     Color.FromArgb(255, 255, 255));
            Text = Program.ReadLangEn() ? "TL Harness Console" : "TL Harness 控制台";
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(1024, 720);                         // 首次是小窗
            MinimumSize = new Size(900, 600);
            WindowMemory.Restore(this, "console");             // 不再首次铺满；放大后会记住
            WindowMemory.Track(this, "console");
            BackColor = startBg;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            HandleCreated += delegate { Dwm.ApplyDark(Handle); };

            view = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = startBg };
            Controls.Add(view);
            Load += async (s, e) => await BootAsync();
        }

        private async System.Threading.Tasks.Task BootAsync()
        {
            try
            {
                string dataDir = Path.Combine(Program.StateDir, "WebView2");
                Directory.CreateDirectory(dataDir);
                var options = new CoreWebView2EnvironmentOptions(
                    "--disable-background-timer-throttling --disable-renderer-backgrounding " +
                    "--disable-backgrounding-occluded-windows");
                CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, dataDir, options);
                await view.EnsureCoreWebView2Async(env);
                // W9：浮出控制台也要能走外壳的原生文件选择框
                try { await view.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync("window.__tlhPickFileShell = true;"); } catch { }

                view.CoreWebView2.Settings.IsStatusBarEnabled = false;
                view.CoreWebView2.NewWindowRequested += delegate (object s, CoreWebView2NewWindowRequestedEventArgs e)
                {
                    e.Handled = true;
                    Program.OpenExternal(e.Uri);
                };

                // 控制台页的「对话」按钮：切回主窗口的聊天面板（不新开程序）
                view.CoreWebView2.WebMessageReceived += delegate (object s, CoreWebView2WebMessageReceivedEventArgs e)
                {
                    string raw = null;
                    try { raw = e.TryGetWebMessageAsString(); } catch { }
                    if (string.IsNullOrEmpty(raw)) return;
                    if (PickFile.Handle(raw, this, view.CoreWebView2)) return;
                    string kind = Program.MsgType(raw);
                    if (kind == "open-chat") Program.ShowChat();
                    if (kind == "theme")
                    {
                        string cap = Program.StrField(raw, "caption");
                        if (cap.Length > 0)
                        {
                            // accent 显式字段优先；旧页面只发 border 时用它兜底。
                            // 兼容垫片，有意保留（P2-BRIEF §4.3；面板/聊天页现已都发 accent，见审计 P3-24）。
                            // W4-28 原写「回退分支删除」与实际不符：此处保留的是旧页面兜底，不是新逻辑。
                            string acc = Program.StrField(raw, "accent");
                            if (acc.Length == 0) acc = Program.StrField(raw, "border");
                            Dwm.ApplyColors(Handle, cap, Program.StrField(raw, "text"), acc);
                            // 窗口/WebView2 底色跟着主题走：下次导航不会先闪旧底色
                            Color bg = HexColor(cap, Color.FromArgb(255, 255, 255));
                            BackColor = bg;
                            try { view.DefaultBackgroundColor = bg; } catch { }
                        }
                    }
                };

                view.CoreWebView2.NavigationStarting += delegate (object s, CoreWebView2NavigationStartingEventArgs e)
                {
                    if (!Program.IsPanelUrl(e.Uri)) e.Cancel = true;
                };
                // 面板可能还在启动：失败后每 1.5s 重试（上限 20 次），不阻塞 UI。
                // EnsurePanel 已经改成异步，控制台不能再假设「打开时面板一定就绪」。
                // B-15：与内嵌控制台共用 Program.RetryConsoleNavigateAsync（20×1.5s + /api/ping）。
                view.CoreWebView2.NavigationCompleted += async delegate (object s, CoreWebView2NavigationCompletedEventArgs e)
                {
                    if (e.IsSuccess) { navRetrying = false; return; }
                    if (navRetrying) return;          // 已有重试在跑，不叠加
                    navRetrying = true;
                    try
                    {
                        await Program.RetryConsoleNavigateAsync(delegate
                        {
                            view.CoreWebView2.Navigate(Program.ConsoleNavUrl);
                        });
                    }
                    finally
                    {
                        navRetrying = false;
                    }
                };

                // 端口被非 TLH 程序占用时不把外站页面载入控制台（它有原生消息桥与文件选择框）：
                // 只有 /api/ping 认出 TLH 面板（Ok / 旧版 401）才导航；Foreign 或 Down（面板慢启动，
                // 或占用者把 /api/ping 回成 404/5xx）都保持空白，等面板可用后再导航；窗口关闭即停止等待。
                Program.PanelProbeResult probe = Program.ProbePanel(Program.PingUrl);
                if (probe == Program.PanelProbeResult.Foreign)
                {
                    Program.LogShell("控制台：端口 8090 被其它程序占用，暂不加载页面，等待面板可用");
                }
                if (probe != Program.PanelProbeResult.Ok && probe != Program.PanelProbeResult.Unauthorized)
                {
                    await WaitForPanelAsync();
                    return;
                }
                view.CoreWebView2.Navigate(Program.ConsoleNavUrl);
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "控制台打开失败：" + ex.Message, "TL Harness 控制台",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        // 每轮沿用 B-15 的 20×1.5s 探活（RetryConsoleNavigateAsync）；仍不可用就继续等，
        // 面板恢复后由同一 helper 导航，之后成功/失败仍由 NavigationCompleted 的既有逻辑收尾。
        private async System.Threading.Tasks.Task WaitForPanelAsync()
        {
            while (!IsDisposed)
            {
                bool navigated = await Program.RetryConsoleNavigateAsync(
                    delegate { view.CoreWebView2.Navigate(Program.ConsoleNavUrl); },
                    delegate { return !IsDisposed; });
                if (navigated) return;
            }
        }
    }
}
