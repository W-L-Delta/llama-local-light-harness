// Program.cs —— 入口与公共工具：命令行、面板/模型服务拉起、HTTP 探测、配置读取
//
// 设计：
//   * 界面复用 panel 提供的 /chat 页面（纯本地 http://127.0.0.1:8090），
//     跨域、会话存储、目录浏览都由 panel 的接口负责，这里只做壳。
//   * 启动时若 8090 没在跑，自动拉起 pythonw panel\app.py（隐藏窗口）。
//   * 若 8080 的 llama-server 没在跑，用 windowless-runner 触发一次 -EnsureRunning。
//   * 单向指向控制台：菜单「控制台」和页面里的按钮都只在默认浏览器里打开 8090，
//     控制台不回指本程序。
//
// 编译：chat-app\build.ps1（自动收集 src\*.cs；本文件只放 Program 类，其余按类拆分）

using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Text;
using System.Windows.Forms;

namespace LlamaChat
{
    internal static partial class Program
    {
        // 项目根目录：从 exe 所在目录向上找，直到发现 panel/app.py
        internal static string FindRoot()
        {
            var dir = new DirectoryInfo(AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar));
            for (int i = 0; i < 5 && dir != null; i++, dir = dir.Parent)
            {
                if (File.Exists(Path.Combine(dir.FullName, "panel", "app.py"))) return dir.FullName;
            }
            return AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        }

        internal static readonly string Root = FindRoot();
        internal static readonly string PanelRoot = Path.Combine(Root, "panel");
        internal const string ChatUrl = "http://127.0.0.1:8090/chat";
        internal const string ConsoleUrl = "http://127.0.0.1:8090";
        // WebView2 导航用：每次现读 token 拼自动登录地址（token 为空时就是基础 URL，行为不变）。
        // ChatUrl / ConsoleUrl 继续保持基础常量，供 /api/exit 等 API 拼接与探活使用。
        internal static string ChatNavUrl { get { return LoginUrlFor(ChatUrl, ConfToken()); } }
        internal static string ConsoleNavUrl { get { return LoginUrlFor(ConsoleUrl, ConfToken()); } }
        // 探活用轻量接口：/api/state 要跑 nvidia-smi、读模型头，冷启动可能超过 1.2s 超时
        internal const string PingUrl = "http://127.0.0.1:8090/api/ping";
        internal const string HealthUrl = "http://127.0.0.1:8080/health";
        // 控制台导航失败后的重试节奏（B-15，内嵌与浮出共用）：每 1.5s 探活一次，最多 20 次
        internal const int ConsoleRetryAttempts = 20;
        internal const int ConsoleRetryDelayMs = 1500;
        internal static readonly string Runner = Path.Combine(Root, "bin", "windowless-runner.exe");
        internal static readonly string StartScript = Path.Combine(Root, "scripts", "start-llama.ps1");

        internal static bool StartConsole;

        [STAThread]
        private static void Main(string[] args)
        {
            if (!SingleInstance.TryAcquire())
            {
                SingleInstance.WakeExisting();
                return;
            }
            try
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                foreach (string a in args)
                {
                    if (string.Equals(a, "--console", StringComparison.OrdinalIgnoreCase)) StartConsole = true;
                }
                Application.Run(new MainForm());
            }
            finally
            {
                SingleInstance.Release();
            }
        }

        private static ConsoleForm consoleForm;
        internal static MainForm mainForm;

        internal static bool ConsoleFloated
        {
            get { return consoleForm != null && !consoleForm.IsDisposed; }
        }

        // 页面/菜单要「看控制台」：已经浮出就聚焦那个窗口（不重复开），
        // 否则让主窗口切到内嵌控制台
        internal static void ShowConsole()
        {
            EnsurePanel();
            if (ConsoleFloated) { FocusConsole(); return; }
            if (mainForm != null) { mainForm.ShowConsoleTab(); return; }
            OpenConsoleFloat();                     // 没有主窗口时兜底
        }

        internal static void ShowChat()
        {
            if (mainForm != null) mainForm.ShowChatTab();
        }

        // 浮出成独立窗口：同一时刻只允许一个
        internal static void OpenConsoleFloat()
        {
            EnsurePanel();
            if (!ConsoleFloated)
            {
                consoleForm = new ConsoleForm();
                consoleForm.FormClosed += delegate
                {
                    consoleForm = null;
                    if (mainForm != null) mainForm.OnConsoleFloatClosed();
                };
                consoleForm.Show();
            }
            FocusConsole();
        }

        internal static void CloseConsoleFloat()
        {
            if (!ConsoleFloated) return;
            ConsoleForm f = consoleForm;
            consoleForm = null;
            try { f.Close(); } catch { }
        }

        internal static void FocusConsole()
        {
            if (!ConsoleFloated) return;
            if (consoleForm.WindowState == FormWindowState.Minimized)
                consoleForm.WindowState = FormWindowState.Normal;
            consoleForm.Show();
            // 只调 Activate() 时，同进程里后激活的窗口会把它压下去（正是浮出后被主窗遮住的原因）
            consoleForm.BringToFront();
            consoleForm.Activate();
        }

        internal static string StateDir
        {
            get
            {
                string dir = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "tlh");
                Directory.CreateDirectory(dir);
                return dir;
            }
        }

        /// <summary>
        /// 上次应用的主题（bg,fg,accent）：外壳启动时先拿它铺底色，
        /// 重启时就不会先闪一下默认深色、再渐变到当前主题。
        /// </summary>
        internal static string[] ReadTheme()
        {
            try
            {
                string file = Path.Combine(StateDir, "theme.txt");
                if (!File.Exists(file)) return new string[0];
                return File.ReadAllText(file).Trim().Split(',');
            }
            catch { return new string[0]; }
        }

        internal static void RememberTheme(string bgHex, string fgHex, string accentHex)
        {
            try
            {
                if (string.IsNullOrEmpty(bgHex)) return;
                File.WriteAllText(Path.Combine(StateDir, "theme.txt"),
                                  string.Join(",", new string[] { bgHex, fgHex ?? "", accentHex ?? "" }));
            }
            catch { }
        }

        internal enum PanelProbeResult
        {
            Down,          // 连不上 / 超时 / 非 200 错误
            Ok,            // /api/ping 返回 {"ok": true}
            Unauthorized,  // 401 = 旧版面板配了口令（兼容：视为活着）
            Foreign,       // 8090 有服务在响应，但不是 TL Harness 面板（/api/ping 不是 {"ok": true}）
        }

        internal static bool IsPanelPing(string url)
        {
            return !string.IsNullOrEmpty(url)
                && url.IndexOf("/api/ping", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        /// <summary>
        /// 探测面板 /api/ping：B-16 起不只判 200，还要求响应 JSON 是 {"ok": true}；
        /// 别的服务占了 8090 返回 200 时不能当成「面板活着」，否则外壳/看门狗会误判。
        /// </summary>
        internal static PanelProbeResult ProbePanel(string url, int timeoutMs = 1200)
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Timeout = timeoutMs;
                req.Proxy = null;
                req.Method = "GET";
                string token = ConfToken();
                if (token.Length > 0) req.Headers["X-Panel-Token"] = token;
                using (var resp = (HttpWebResponse)req.GetResponse())
                {
                    if ((int)resp.StatusCode != 200) return PanelProbeResult.Foreign;
                    string body;
                    using (var reader = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                    {
                        body = reader.ReadToEnd();
                    }
                    return MiniJson.Bool(MiniJson.ParseObject(body), "ok")
                        ? PanelProbeResult.Ok : PanelProbeResult.Foreign;
                }
            }
            catch (WebException we)
            {
                // 401 = 面板活着、只是要口令（旧版面板连 /api/ping 也要口令）。不能当成
                // "没启动"，否则看门狗会每 30 秒判定一次失败并反复拉起新进程。
                var resp = we.Response as HttpWebResponse;
                if (resp != null && (int)resp.StatusCode == 401) return PanelProbeResult.Unauthorized;
                return PanelProbeResult.Down;
            }
            catch
            {
                return PanelProbeResult.Down;
            }
        }

        internal static bool Ping(string url, int timeoutMs = 1200)
        {
            if (IsPanelPing(url))
            {
                PanelProbeResult probe = ProbePanel(url, timeoutMs);
                return probe == PanelProbeResult.Ok || probe == PanelProbeResult.Unauthorized;
            }
            // 其它 URL（如 llama-server /health）沿用 200 判定
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Timeout = timeoutMs;
                req.Proxy = null;
                req.Method = "GET";
                using (var resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode == 200;
                }
            }
            catch
            {
                return false;
            }
        }

        /// <summary>取 JSON 顶层字符串字段；解析失败/字段缺失返回空串（W4-27）；统一走 WebMessage。</summary>
        internal static string StrField(string raw, string key)
        {
            return WebMessage.Field(raw, key);
        }

        /// <summary>WebView2 消息的 type 字段（解析 JSON，不再用 IndexOf 猜）。</summary>
        internal static string MsgType(string raw)
        {
            return WebMessage.Kind(raw);
        }

        /// <summary>界面语言存在会话设置的 settings.language 里（zh / en）。</summary>
        internal static bool ReadLangEn()
        {
            try
            {
                string path = Path.Combine(Root, "panel", "data", "chat-sessions.json");
                if (!File.Exists(path)) return false;
                return StrField(File.ReadAllText(path), "language") == "en";
            }
            catch { return false; }
        }

        internal static void ApplyConsoleLang(bool en)
        {
            if (consoleForm == null || consoleForm.IsDisposed) return;
            try { consoleForm.Text = en ? "TL Harness Console" : "TL Harness 控制台"; } catch { }
        }

        /// <summary>读 conf 里的 [panel] token；没配就返回空串（默认行为不变）。
        /// 规则与 panel/config.py（parse_conf）和 shell/tlh_shell.py（read_panel_token）对齐（审计 P3-7）：
        /// 普通键支持「空白 + #/;」行内注释（先找空白后的标记；没有时值以 #/; 开头视为整段注释），
        /// 值里没有空白的 #/; 保留；不剥引号；同一键/重复 [panel] 段以最后一次为准。</summary>
        internal static string ConfToken()
        {
            try
            {
                string path = Path.Combine(Root, "scripts", "llama.conf.ini");
                if (!File.Exists(path)) return "";
                bool inPanel = false;
                string token = "";
                foreach (string raw in File.ReadAllLines(path))
                {
                    string line = raw.Trim();
                    if (line.Length == 0 || line[0] == ';' || line[0] == '#') continue;
                    if (line[0] == '[')
                    {
                        // 与面板 HEADER_RE 对齐：整行必须是 [section]；坏行不改变当前段。
                        int close = line.IndexOf(']');
                        if (close == line.Length - 1 && close > 1)
                            inPanel = line.Substring(1, close - 1).Trim().Equals("panel", StringComparison.OrdinalIgnoreCase);
                        continue;
                    }
                    if (!inPanel) continue;
                    int eq = line.IndexOf('=');
                    if (eq <= 0) continue;
                    if (!line.Substring(0, eq).Trim().Equals("token", StringComparison.OrdinalIgnoreCase)) continue;
                    string value = line.Substring(eq + 1);
                    // 行内注释：先找「空白 + #/;」，没有再认值首的 #/;（与面板 _inline_comment_at 同序）。
                    int cut = -1;
                    for (int i = 1; i < value.Length; i++)
                    {
                        char c = value[i];
                        if ((c == '#' || c == ';') && char.IsWhiteSpace(value[i - 1]))
                        {
                            cut = i;
                            break;
                        }
                    }
                    if (cut < 0 && value.Length > 0 && (value[0] == '#' || value[0] == ';')) cut = 0;
                    if (cut >= 0) value = value.Substring(0, cut);
                    token = value.Trim();
                }
                return token;
            }
            catch { }
            return "";
        }

        /// <summary>
        /// 找可用的 Python 启动方式（B-16）：PATH / Store（WindowsApps 别名）/ 个人级 /
        /// 系统级 / pyw、py 启动器（py -3）。候选顺序与可注入逻辑在 PythonFinder 里，
        /// MiniJsonTests 用假文件系统直接测。
        /// </summary>
        internal static PythonCommand FindPython()
        {
            return PythonFinder.Find();
        }

        /// <summary>兼容旧调用：只返回 Python 可执行文件路径（没有则 null）。</summary>
        internal static string FindPythonw()
        {
            PythonCommand py = FindPython();
            return py == null ? null : py.Exe;
        }

        internal static string BuildPanelArgs(PythonCommand py)
        {
            string script = "\"" + Path.Combine(PanelRoot, "app.py") + "\" --port 8090";
            if (py.Prefix.Length > 0) return string.Join(" ", py.Prefix) + " " + script;
            return script;
        }

        // 外部链接只交给系统浏览器/邮件客户端打开 http(s)/mailto：NewWindowRequested 传来的 URI
        // 不能原样进 Process.Start，否则 file:/data:/javascript:/自定义协议会命中本机协议处理器
        // （纵深防御，对齐 Linux 外壳的 uri_action 白名单）。
        private static string lastRejectedExternalScheme = "";
        private static DateTime lastRejectedExternalAt = DateTime.MinValue;

        internal static void OpenExternal(string url)
        {
            if (string.IsNullOrWhiteSpace(url)) return;
            // 系统浏览器没有 WebView2 的登录 cookie：面板链接在 token 非空时先换成自动登录地址，
            // 仍要经过下面的 scheme 白名单；非面板链接/无 token 原样不动。
            string token = ConfToken();
            if (token.Length > 0) url = LoginUrlFor(url, token);
            Uri uri;
            if (!Uri.TryCreate(url, UriKind.Absolute, out uri)) return;
            string scheme = uri.Scheme.ToLowerInvariant();
            if (scheme != "http" && scheme != "https" && scheme != "mailto")
            {
                // 只记协议名（不写完整 URL，避免 query/token 进日志）；同一协议 60 秒内只记一条，避免被反复触发刷屏。
                string shownScheme = scheme.Length > 24 ? scheme.Substring(0, 24) + "..." : scheme;
                DateTime now = DateTime.UtcNow;
                if (shownScheme != lastRejectedExternalScheme ||
                    (now - lastRejectedExternalAt).TotalSeconds >= 60)
                {
                    lastRejectedExternalScheme = shownScheme;
                    lastRejectedExternalAt = now;
                    LogShell("已拒绝打开外部链接：不允许的协议 " + shownScheme);
                }
                return;
            }
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
            catch { }
        }

        // 外壳自己的诊断日志（B-16）：面板拉不起来/看门狗重试/控制台重试都记一笔，
        // 报障时能直接看到原因（不依赖面板日志，因为面板本身可能就没起来）。
        internal static string LastPanelError = "";

        internal static string ShellLogPath
        {
            get { return Path.Combine(StateDir, "shell.log"); }
        }

        internal static void LogShell(string message)
        {
            try
            {
                File.AppendAllText(ShellLogPath,
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " + message + Environment.NewLine,
                    new UTF8Encoding(false));
            }
            catch { }
        }

        // 面板没起来就拉起它（隐藏控制台）。
        // 等就绪必须异步：旧实现 UI 线程 60×Sleep(250) 最多冻 15 秒（审计 P1-8）。
        // B-16：失败时把原因写进 LastPanelError + shell.log，调用方据此给界面可见提示。
        internal static async System.Threading.Tasks.Task<bool> EnsurePanelAsync()
        {
            LastPanelError = "";
            if (Ping(PingUrl)) return true;
            PythonCommand py = FindPython();
            if (py == null)
            {
                LastPanelError = "找不到 Python（需要 Python 3.10+）。已检查 PATH、Microsoft Store 的 " +
                                 "python 别名（WindowsApps）、%LOCALAPPDATA%\\Programs\\Python、" +
                                 "Program Files 以及 py/pyw 启动器；请安装 Python 3（或把 pythonw.exe 加入 PATH）后重试。";
                LogShell("面板未启动：" + LastPanelError);
                return false;
            }
            try
            {
                var psi = new ProcessStartInfo(py.Exe, BuildPanelArgs(py))
                {
                    WorkingDirectory = PanelRoot,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                Process.Start(psi);
                LogShell("已拉起面板：" + py.Display + "（工作目录 " + PanelRoot + "）");
            }
            catch (Exception ex)
            {
                LastPanelError = "启动面板失败（" + py.Display + "）：" + ex.Message;
                LogShell(LastPanelError);
                return false;
            }

            for (int i = 0; i < 60; i++)
            {
                await System.Threading.Tasks.Task.Delay(250);
                if (Ping(PingUrl)) return true;
            }
            // 区分「8090 被别的程序占了」和「面板自己没起来」，提示才有可操作性
            PanelProbeResult probe = ProbePanel(PingUrl);
            if (probe == PanelProbeResult.Foreign)
            {
                LastPanelError = "端口 8090 被其它程序占用：/api/ping 返回的不是 TL Harness 面板的 " +
                                 "{\"ok\": true}。请关闭占用 8090 的程序后重新打开外壳。";
            }
            else
            {
                LastPanelError = "面板进程已启动，但 15 秒内 /api/ping 一直没有响应（可能启动报错、缺依赖或端口冲突）。";
            }
            LogShell("面板启动超时：" + LastPanelError);
            return false;
        }

        // 同步调用点（菜单/看门狗/控制台）：不阻塞调用线程，等就绪交给后台任务。
        // 内嵌/浮出控制台都自带 NavigationCompleted 重试（B-15），不会白屏。
        internal static void EnsurePanel()
        {
#pragma warning disable 4014   // 故意不等待：等就绪放到后台，UI 不能冻 15 秒
            EnsurePanelAsync();
#pragma warning restore 4014
        }

        /// <summary>
        /// 控制台导航失败重试（B-15，内嵌控制台与浮出控制台共用）：每 1.5s 探活一次，最多 20 次；
        /// 探活成功后调用 navigate 并返回 true；20 次都没成功返回 false。
        /// stillWanted 返回 false 时提前放弃（例如内嵌控制台已浮出，旧重试不应再导航它）。
        /// </summary>
        internal static async System.Threading.Tasks.Task<bool> RetryConsoleNavigateAsync(
            Action navigate, Func<bool> stillWanted = null)
        {
            for (int i = 0; i < ConsoleRetryAttempts; i++)
            {
                await System.Threading.Tasks.Task.Delay(ConsoleRetryDelayMs);
                if (stillWanted != null && !stillWanted()) return false;
                if (!Ping(PingUrl)) continue;
                if (stillWanted != null && !stillWanted()) return false;
                try { navigate(); } catch { return false; }
                return true;
            }
            return false;
        }

        // WebView2 只允许停在面板自己的地址：拖入文本/链接时不能被导航走
        // （Windows 外壳没有后退按钮，草稿会直接丢，审计 P1-4）。
        internal static bool IsPanelUrl(string uri)
        {
            if (string.IsNullOrEmpty(uri)) return false;
            if (string.Equals(uri, "about:blank", StringComparison.OrdinalIgnoreCase)) return true;
            try { return IsPanelHttpUri(new Uri(uri)); }
            catch { return false; }
        }

        // llama-server 没起来就触发一次保活脚本（不阻塞窗口）
        internal static void EnsureService()
        {
            if (Ping(HealthUrl)) return;
            if (!File.Exists(Runner)) return;
            try
            {
                var psi = new ProcessStartInfo(Runner,
                    "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"" +
                    StartScript + "\" -EnsureRunning")
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                Process.Start(psi);
            }
            catch { }
        }
    }
}
