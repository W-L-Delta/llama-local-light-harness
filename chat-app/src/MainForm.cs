// MainForm.cs —— 主窗口：双面板切换 / 浮出控制台 / 菜单语言与配色

using System;
using System.Drawing;
using System.IO;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace LlamaChat
{
    internal sealed class MainForm : Form
    {
        private readonly WebView2 chatView;
        private readonly WebView2 consoleView;     // 内嵌控制台（和聊天双面板切换）
        private readonly MenuStrip menu;
        private readonly ToolStripMenuItem floatItem;
        private ToolStripMenuItem miChat;              // 菜单文字由 ApplyLang 统一刷
        private ToolStripMenuItem miConsole;
        private ToolStripMenuItem miRefresh;
        private bool langEn;                           // 当前界面语言是否英文
        private CoreWebView2Environment env;
        private bool consoleLoaded;                // 内嵌控制台页面是否已成功加载（B-15：只在成功后置真）
        private bool consoleLoading;               // 内嵌控制台正在导航/重试
        private int consoleNavSeq;                 // 导航代次：浮出/重新加载时 +1，旧重试循环据此放弃
        private bool chatLoaded;                   // 聊天页是否加载成功过（面板恢复后可自动重载）

        public MainForm()
        {
            // 上次应用的主题：先铺上它，重启时就不会先闪一下默认深色再渐变过去
            string[] savedTheme = Program.ReadTheme();
            Color startBg = ColorFromHex(savedTheme.Length > 0 ? savedTheme[0] : "",
                                        Color.FromArgb(255, 255, 255));
            Color startFg = ColorFromHex(savedTheme.Length > 1 ? savedTheme[1] : "",
                                        Color.FromArgb(15, 17, 21));
            Color startAccent = ColorFromHex(savedTheme.Length > 2 ? savedTheme[2] : "",
                                             Color.FromArgb(77, 106, 255));
            Text = "TL Harness";
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(1280, 860);
            MinimumSize = new Size(900, 600);
            BackColor = startBg;
            DoubleBuffered = true;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            menu = new MenuStrip
            {
                BackColor = startBg,
                ForeColor = startFg,
                Padding = new Padding(10, 4, 10, 4),
                Renderer = new DarkMenuRenderer(startBg, startAccent),
            };
            miRefresh = new ToolStripMenuItem("刷新", null, delegate { ReloadCurrent(); });
            miChat = new ToolStripMenuItem("聊天", null, delegate { ShowChatTab(); });
            miConsole = new ToolStripMenuItem("控制台", null, delegate { Program.ShowConsole(); });
            floatItem = new ToolStripMenuItem("浮出控制台", null, delegate { ToggleFloat(); });
            // 每个菜单项都是独立的渐变泡泡：靠 Margin 拉开、Padding 撑出胶囊
            ToolStripMenuItem[] items = new ToolStripMenuItem[] { miRefresh, miChat, miConsole, floatItem };
            foreach (ToolStripMenuItem item in items)
            {
                item.Margin = new Padding(2, 3, 2, 3);
                item.Padding = new Padding(12, 4, 12, 4);
            }
            menu.Items.Add(miRefresh);
            menu.Items.Add(miChat);
            menu.Items.Add(miConsole);
            menu.Items.Add(floatItem);

            chatView = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = startBg };
            consoleView = new WebView2
            {
                Dock = DockStyle.Fill,
                Visible = false,
                DefaultBackgroundColor = startBg,
            };
            Controls.Add(consoleView);
            Controls.Add(chatView);
            Controls.Add(menu);
            MainMenuStrip = menu;

            Program.mainForm = this;
            WindowMemory.Restore(this, "window");
            HandleCreated += delegate { Dwm.ApplyDark(Handle); };
            Load += async (s, e) => await BootAsync();
            WindowMemory.Track(this, "window");
            WindowMemory.AskShutdownOnClose(this);
        }

        private async System.Threading.Tasks.Task BootAsync()
        {
            try
            {
                string dataDir = Path.Combine(Program.StateDir, "WebView2");
                Directory.CreateDirectory(dataDir);
                // 关掉后台节流：窗口被遮挡/最小化时也要能及时换肤
                var options = new CoreWebView2EnvironmentOptions(
                    "--disable-background-timer-throttling --disable-renderer-backgrounding " +
                    "--disable-backgrounding-occluded-windows");
                env = await CoreWebView2Environment.CreateAsync(null, dataDir, options);
                await chatView.EnsureCoreWebView2Async(env);
                await consoleView.EnsureCoreWebView2Async(env);

                WireCommon(chatView);
                WireCommon(consoleView);
                // W9：告诉页面「这个外壳支持原生文件选择框」，页面据此走 postMessage 桥；
                // 旧外壳/纯浏览器没有这个标记，会自动回退到 panel 的 /api/pick-file。
                try { await chatView.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync("window.__tlhPickFileShell = true;"); } catch { }
                try { await consoleView.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync("window.__tlhPickFileShell = true;"); } catch { }

                // 聊天页加载状态：面板启动失败时聊天页停在错误页，看门狗把面板拉回来后据此自动重载
                chatView.CoreWebView2.NavigationCompleted += delegate (object s, CoreWebView2NavigationCompletedEventArgs e)
                {
                    chatLoaded = e.IsSuccess;
                };

                // 聊天页：open-console = 切到内嵌控制台（浮出状态下改为聚焦那个窗口）。
                // B-14：统一按 JSON type 字段分发（Program.MsgType / StrField），不再手写字符串
                // 嗅探——正文里出现 open-console/lang/theme 字样不会误触发（旧扫描已删除）。
                chatView.CoreWebView2.WebMessageReceived += delegate (object s, CoreWebView2WebMessageReceivedEventArgs e)
                {
                    string raw = null;
                    try { raw = e.TryGetWebMessageAsString(); } catch { }
                    if (string.IsNullOrEmpty(raw)) return;
                    if (PickFile.Handle(raw, this, chatView.CoreWebView2)) return;
                    string kind = Program.MsgType(raw);
                    if (kind == "open-console")
                    {
                        ShowConsoleTab();
                        return;
                    }
                    // 语言切换：网页里的 data-i18n 会自己换，原生菜单栏得由外壳换
                    if (kind == "lang")
                    {
                        ApplyLang(Program.StrField(raw, "value") == "en");
                        return;
                    }
                    if (kind != "theme") return;
                    string cap = Program.StrField(raw, "caption");
                    if (cap.Length == 0) return;
                    string txt = Program.StrField(raw, "text");
                    Dwm.ApplyColors(Handle, cap, txt, Program.StrField(raw, "border"));
                    ApplyMenuTheme(cap, txt, Program.StrField(raw, "accent"));
                };

                // 控制台页：open-chat = 切回聊天面板
                consoleView.CoreWebView2.WebMessageReceived += delegate (object s, CoreWebView2WebMessageReceivedEventArgs e)
                {
                    string raw = null;
                    try { raw = e.TryGetWebMessageAsString(); } catch { }
                    if (string.IsNullOrEmpty(raw)) return;
                    if (PickFile.Handle(raw, this, consoleView.CoreWebView2)) return;
                    string kind = Program.MsgType(raw);
                    if (kind == "open-chat") ShowChatTab();
                    if (kind == "theme")
                    {
                        string cap = Program.StrField(raw, "caption");
                        if (cap.Length > 0)
                        {
                            Dwm.ApplyColors(Handle, cap, Program.StrField(raw, "text"),
                                            Program.StrField(raw, "border"));
                            // accent 现在是显式字段（审计 P3-24）；两个页面都发它了
                            ApplyMenuTheme(cap, Program.StrField(raw, "text"),
                                           Program.StrField(raw, "accent"));
                        }
                    }
                };

                // B-15：内嵌控制台导航失败重试（面板还在启动/看门狗重启窗口期）。
                // consoleLoaded 只在成功后置真；失败清标志并走 20×1.5s 探活重试，
                // 全部失败后保持 false，下次点「控制台」还能重新加载。
                consoleView.CoreWebView2.NavigationCompleted += async delegate (object s, CoreWebView2NavigationCompletedEventArgs e)
                {
                    if (e.IsSuccess)
                    {
                        if (consoleLoading) { consoleLoaded = true; consoleLoading = false; }
                        return;
                    }
                    int seq = consoleNavSeq;
                    if (!consoleLoading && !consoleView.Visible)
                    {
                        consoleLoaded = false;
                        return;
                    }
                    consoleLoaded = false;
                    bool recovered = await Program.RetryConsoleNavigateAsync(
                        delegate { consoleView.CoreWebView2.Navigate(Program.ConsoleNavUrl); },
                        delegate { return seq == consoleNavSeq; });
                    if (seq != consoleNavSeq) return;       // 期间已浮出/重新加载：交给新的导航
                    consoleLoaded = recovered;
                    consoleLoading = false;
                };

                bool panelReady = await Program.EnsurePanelAsync();
                Program.EnsureService();
                StartPanelWatchdog();
                if (!panelReady)
                {
                    // B-16：不再忽略失败——告知操作者是没装 Python、端口被占还是面板没就绪
                    ShowPanelProblem(Program.LastPanelError);
                    // 未就绪（尤其端口被非 TLH 程序占用）时不导航：IsPanelUrl 只认 host/port，
                    // 否则外站页面会进带原生消息桥的 WebView。保持空白，并记下面板不可用，
                    // 看门狗在 /api/ping 恢复后仍会走「面板已恢复」分支自动导航聊天页。
                    panelDown = true;
                    chatLoaded = false;
                }
                else
                {
                    chatView.CoreWebView2.Navigate(Program.ChatNavUrl);
                }
                ApplyLang(Program.ReadLangEn());

                // 截图/调试用：启动后直接浮出控制台（默认不设置这个环境变量，行为不变）
                if (Environment.GetEnvironmentVariable("TLH_FLOAT_CONSOLE") == "1")
                {
                    await System.Threading.Tasks.Task.Delay(900);
                    try { Program.OpenConsoleFloat(); } catch { }
                }
                if (Program.StartConsole)
                {
                    await System.Threading.Tasks.Task.Delay(600);
                    ShowConsoleTab();
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "启动失败：" + ex.Message, "TL Harness",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private static void WireCommon(WebView2 v)
        {
            v.CoreWebView2.Settings.IsStatusBarEnabled = false;
            v.CoreWebView2.Settings.AreDevToolsEnabled = true;
            v.CoreWebView2.Settings.AreDefaultContextMenusEnabled = true;
            // 白名单导航：拖入普通文本/链接时 WebView2 会把整个 SPA 导航走
            // （审计 P1-4）。外链仍由 NewWindowRequested 交给系统浏览器。
            v.CoreWebView2.NavigationStarting += delegate (object s, CoreWebView2NavigationStartingEventArgs e)
            {
                if (!Program.IsPanelUrl(e.Uri)) e.Cancel = true;
            };
            v.CoreWebView2.NewWindowRequested += delegate (object s, CoreWebView2NewWindowRequestedEventArgs e)
            {
                e.Handled = true;
                Program.OpenExternal(e.Uri);
            };
        }

        // ---- 双面板切换 / 浮出 ----
        internal void ShowChatTab()
        {
            if (consoleView.Visible) consoleView.Visible = false;
            chatView.Visible = true;
            chatView.BringToFront();
            UpdateTitle();
            UpdateMenuState();
            try { Activate(); } catch { }
        }

        internal void ShowConsoleTab()
        {
            if (Program.ConsoleFloated)
            {
                Program.FocusConsole();
                return;
            }
            EnsureConsoleLoaded();
            chatView.Visible = false;
            consoleView.Visible = true;
            consoleView.BringToFront();
            UpdateTitle();
            UpdateMenuState();
            try { Activate(); } catch { }
        }

        private void EnsureConsoleLoaded()
        {
            // B-15：consoleLoaded 只在 NavigationCompleted(IsSuccess) 后置真；
            // 正在加载/重试时不重复发起（consoleLoading）。
            if (consoleLoaded || consoleLoading || consoleView.CoreWebView2 == null) return;
            consoleNavSeq++;
            consoleLoading = true;
            int seq = consoleNavSeq;
#pragma warning disable 4014
            LoadConsoleAsync(seq);
#pragma warning restore 4014
        }

        // 内嵌控制台同样带原生消息桥与文件选择框：8090 被非 TLH 程序占用时不能导航外站。
        // 只有 /api/ping 认出 TLH 面板（Ok / 旧版 401）才导航；Foreign 或 Down（含面板慢启动）
        // 都保持空白，沿用 B-15 的探活重试等面板可用；导航后失败仍由 NavigationCompleted 重试。
        private async System.Threading.Tasks.Task LoadConsoleAsync(int seq)
        {
            try
            {
                Program.PanelProbeResult probe = Program.ProbePanel(Program.PingUrl);
                if (probe == Program.PanelProbeResult.Foreign)
                {
                    Program.LogShell("内嵌控制台：端口 8090 被其它程序占用，暂不加载页面，等待面板可用");
                }
                if (probe != Program.PanelProbeResult.Ok && probe != Program.PanelProbeResult.Unauthorized)
                {
                    while (seq == consoleNavSeq && !IsDisposed)
                    {
                        bool recovered = await Program.RetryConsoleNavigateAsync(
                            delegate
                            {
                                if (seq == consoleNavSeq) consoleView.CoreWebView2.Navigate(Program.ConsoleNavUrl);
                            },
                            delegate { return seq == consoleNavSeq && !IsDisposed; });
                        if (seq != consoleNavSeq) return;
                        if (recovered)
                        {
                            // 与 NavigationCompleted 的 recovered 分支一致：导航已发起，成功/失败交回既有事件处理。
                            consoleLoaded = true;
                            consoleLoading = false;
                            return;
                        }
                    }
                    return;
                }
                if (seq != consoleNavSeq) return;
                consoleView.CoreWebView2.Navigate(Program.ConsoleNavUrl);
            }
            catch
            {
                if (seq == consoleNavSeq) consoleLoading = false;
            }
        }

        private void ReloadCurrent()
        {
            WebView2 cur = consoleView.Visible ? consoleView : chatView;
            if (cur.CoreWebView2 == null) return;
            if (cur == chatView && chatLoaded)
            {
                // 聊天页的「刷新」只重取数据：软刷新不关设置弹窗，也不切断后台回合的订阅。
                try
                {
                    cur.CoreWebView2.PostWebMessageAsJson("{\"type\":\"soft-refresh\"}");
                    return;
                }
                catch { }
            }
            cur.CoreWebView2.Reload();
        }

        private void ToggleFloat()
        {
            if (Program.ConsoleFloated) DockConsole();
            else FloatConsole();
        }

        internal void FloatConsole()
        {
            // 顺序很重要：ShowChatTab() 结尾会 Activate() 主窗口，
            // 必须放在浮出之前，否则刚弹出的控制台会被主窗口压到下层。
            if (consoleView.CoreWebView2 != null && consoleView.Visible)
            {
                // 内嵌那份先停掉，否则两个控制台会同时轮询 /api/state（每轮都跑 nvidia-smi）
                consoleView.CoreWebView2.Navigate("about:blank");
            }
            // 递增代次：让还在跑的内嵌重试循环放弃，避免浮出期间又把内嵌页导航回面板
            consoleNavSeq++;
            consoleLoaded = false;
            consoleLoading = false;
            ShowChatTab();
            Program.OpenConsoleFloat();
            UpdateMenuState();
        }

        internal void DockConsole()
        {
            Program.CloseConsoleFloat();
            ShowConsoleTab();
            UpdateMenuState();
        }

        internal void OnConsoleFloatClosed()
        {
            UpdateMenuState();
        }

        private void UpdateMenuState()
        {
            if (floatItem == null) return;
            // 状态切换（浮出 / 收回 / 切回聊天）也会走到这里：必须跟随当前语言，
            // 否则英文模式下点一次「浮出控制台」就被改回中文（实测反馈）。
            if (langEn)
            {
                floatItem.Text = Program.ConsoleFloated ? "Dock console" : "Float console";
            }
            else
            {
                floatItem.Text = Program.ConsoleFloated ? "收回控制台" : "浮出控制台";
            }
        }

        private static Color ColorFromHex(string hex, Color fallback)
        {
            if (string.IsNullOrEmpty(hex) || hex[0] != '#' || hex.Length < 7) return fallback;
            int v;
            if (!int.TryParse(hex.Substring(1, 6), System.Globalization.NumberStyles.HexNumber, null, out v))
                return fallback;
            return Color.FromArgb((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
        }

        /// <summary>原生菜单栏和窗口标题不归网页管：语言变了由这里统一刷新。</summary>
        internal void ApplyLang(bool en)
        {
            langEn = en;
            if (miChat != null) miChat.Text = en ? "Chat" : "聊天";
            if (miConsole != null) miConsole.Text = en ? "Console" : "控制台";
            if (miRefresh != null) miRefresh.Text = en ? "Refresh" : "刷新";
            // 「浮出/收回」还取决于 ConsoleFloated，不能在这里写死成 Float console。
            UpdateMenuState();
            UpdateTitle();
            Program.ApplyConsoleLang(en);
        }

        private void UpdateTitle()
        {
            bool console = consoleView != null && consoleView.Visible;
            if (langEn)
                Text = console ? "TL Harness · Console" : "TL Harness";
            else
                Text = console ? "TL Harness · 控制台" : "TL Harness";
        }

        private void ApplyMenuTheme(string captionHex, string textHex, string accentHex)
        {
            Color bg = ColorFromHex(captionHex, Color.FromArgb(17, 21, 28));
            Color fg = ColorFromHex(textHex, Color.FromArgb(216, 223, 233));
            Color accent = ColorFromHex(accentHex, Color.FromArgb(76, 141, 255));
            menu.BackColor = bg;
            menu.ForeColor = fg;
            menu.Renderer = new DarkMenuRenderer(bg, accent);
            BackColor = bg;
            // WebView2 自己的底色也跟上：下次导航/切换标签不会先闪一下旧底色
            try { chatView.DefaultBackgroundColor = bg; } catch { }
            try { consoleView.DefaultBackgroundColor = bg; } catch { }
            Program.RememberTheme(captionHex, textHex, accentHex);
            menu.Invalidate();
        }

        // B-16：面板起不来时给操作者看得懂的提示（不只是一片空白/WebView2 错误页）。
        // 详细原因（没 Python / 端口被占 / 启动超时）由 Program.EnsurePanelAsync 写进 LastPanelError。
        private void ShowPanelProblem(string reason)
        {
            if (string.IsNullOrEmpty(reason)) reason = "面板没有响应。";
            try
            {
                MessageBox.Show(this,
                    "TL Harness 面板没有启动成功。\n\n" + reason + "\n\n" +
                    "外壳会继续每 15 秒在后台重试；也可以：\n" +
                    "  • 安装 Python 3.10+，或把 pythonw.exe 加入 PATH\n" +
                    "  • 确认端口 8090 没有被其它程序占用\n" +
                    "  • 查看日志：" + Program.ShellLogPath + "\n" +
                    "  • 修好后点菜单「刷新」，或关掉重开外壳",
                    "TL Harness", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
            catch { }
        }

        // 面板看门狗：面板进程没了就重新拉起，否则工具调用会全部失败
        private System.Windows.Forms.Timer panelTimer;
        private int panelFails;
        private bool panelDown;

        private void StartPanelWatchdog()
        {
            panelTimer = new System.Windows.Forms.Timer { Interval = 15000 };
            panelTimer.Tick += delegate
            {
                System.Threading.Tasks.Task.Run(delegate
                {
                    bool ok = Program.Ping(Program.PingUrl);
                    try
                    {
                        BeginInvoke((Action)delegate
                        {
                            if (ok)
                            {
                                panelFails = 0;
                                if (panelDown)
                                {
                                    panelDown = false;
                                    Program.LogShell("看门狗：面板已恢复");
                                    // 启动时面板没起来 → 聊天页停在 WebView2 错误页；恢复后自动重载一次
                                    if (!chatLoaded && chatView.CoreWebView2 != null)
                                    {
                                        try { chatView.CoreWebView2.Navigate(Program.ChatNavUrl); } catch { }
                                    }
                                }
                                return;
                            }
                            panelDown = true;
                            panelFails++;
                            Program.LogShell("看门狗：/api/ping 失败（连续 " + panelFails + " 次）");
                            if (panelFails >= 2)
                            {
                                panelFails = 0;
                                Program.LogShell("看门狗：面板不可达，尝试重新拉起");
                                Program.EnsurePanel();
                            }
                        });
                    }
                    catch { }
                });
            };
            panelTimer.Start();
        }

    }
}
