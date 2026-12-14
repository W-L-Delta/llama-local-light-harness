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
using System.Windows.Forms;

namespace LlamaChat
{
    internal static class Program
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
        internal const string StateUrl = "http://127.0.0.1:8090/api/state";
        // 探活用轻量接口：/api/state 要跑 nvidia-smi、读模型头，冷启动可能超过 1.2s 超时
        internal const string PingUrl = "http://127.0.0.1:8090/api/ping";
        internal const string HealthUrl = "http://127.0.0.1:8080/health";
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

        internal static bool Ping(string url, int timeoutMs = 1200)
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
                    return (int)resp.StatusCode == 200;
                }
            }
            catch (WebException we)
            {
                // 401 = 面板活着、只是要口令。不能当成"没启动"，否则看门狗会每 30 秒
                // 判定一次失败并反复拉起新进程，UI 线程还会被那 15 秒等待冻住。
                var resp = we.Response as HttpWebResponse;
                if (resp != null && (int)resp.StatusCode == 401) return true;
                return false;
            }
            catch
            {
                return false;
            }
        }

        /// <summary>从网页发来的 JSON 字符串里取某个字符串字段（故意不引 JSON 库）。</summary>
        /// <summary>取 JSON 顶层字符串字段；解析失败/字段缺失返回空串（W4-27）。</summary>
        internal static string StrField(string raw, string key)
        {
            return MiniJson.Str(MiniJson.ParseObject(raw), key);
        }

        /// <summary>WebView2 消息的 type 字段（解析 JSON，不再用 IndexOf 猜）。</summary>
        internal static string MsgType(string raw)
        {
            return StrField(raw, "type");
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

        /// <summary>读 conf 里的 [panel] token；没配就返回空串（默认行为不变）。</summary>
        internal static string ConfToken()
        {
            try
            {
                string path = Path.Combine(Root, "scripts", "llama.conf.ini");
                if (!File.Exists(path)) return "";
                bool inPanel = false;
                foreach (string raw in File.ReadAllLines(path))
                {
                    string line = raw.Trim();
                    if (line.Length == 0 || line[0] == ';' || line[0] == '#') continue;
                    if (line[0] == '[')
                    {
                        inPanel = line.Trim('[', ']').Trim().Equals("panel", StringComparison.OrdinalIgnoreCase);
                        continue;
                    }
                    if (!inPanel) continue;
                    int eq = line.IndexOf('=');
                    if (eq <= 0) continue;
                    if (line.Substring(0, eq).Trim().Equals("token", StringComparison.OrdinalIgnoreCase))
                        return line.Substring(eq + 1).Trim();
                }
            }
            catch { }
            return "";
        }

        internal static string FindPythonw()
        {
            string path = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string dir in path.Split(';'))
            {
                if (string.IsNullOrWhiteSpace(dir)) continue;
                try
                {
                    string candidate = Path.Combine(dir.Trim(), "pythonw.exe");
                    if (File.Exists(candidate)) return candidate;
                }
                catch { }
            }
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string pyRoot = Path.Combine(local, "Programs", "Python");
            try
            {
                if (Directory.Exists(pyRoot))
                {
                    var dirs = Directory.GetDirectories(pyRoot, "Python*");
                    Array.Sort(dirs, StringComparer.OrdinalIgnoreCase);
                    for (int i = dirs.Length - 1; i >= 0; i--)
                    {
                        string candidate = Path.Combine(dirs[i], "pythonw.exe");
                        if (File.Exists(candidate)) return candidate;
                    }
                }
            }
            catch { }
            // 兼容系统级安装（Program Files\Python*）
            string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            try
            {
                if (Directory.Exists(pf))
                {
                    var dirs = Directory.GetDirectories(pf, "Python*");
                    Array.Sort(dirs, StringComparer.OrdinalIgnoreCase);
                    for (int i = dirs.Length - 1; i >= 0; i--)
                    {
                        string candidate = Path.Combine(dirs[i], "pythonw.exe");
                        if (File.Exists(candidate)) return candidate;
                    }
                }
            }
            catch { }
            return null;
        }

        internal static void OpenExternal(string url)
        {
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
            catch { }
        }

        // 面板没起来就拉起它（隐藏控制台）。
        // 等就绪必须异步：旧实现 UI 线程 60×Sleep(250) 最多冻 15 秒（审计 P1-8）。
        internal static async System.Threading.Tasks.Task<bool> EnsurePanelAsync()
        {
            if (Ping(PingUrl)) return true;
            string pythonw = FindPythonw();
            if (pythonw == null) return false;
            try
            {
                var psi = new ProcessStartInfo(pythonw,
                    "\"" + Path.Combine(PanelRoot, "app.py") + "\" --port 8090")
                {
                    WorkingDirectory = PanelRoot,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                Process.Start(psi);
            }
            catch { return false; }

            for (int i = 0; i < 60; i++)
            {
                await System.Threading.Tasks.Task.Delay(250);
                if (Ping(PingUrl)) return true;
            }
            return false;
        }

        // 同步调用点（菜单/看门狗/控制台）：不阻塞调用线程，等就绪交给后台任务。
        // 控制台窗口自带重试（NavigationCompleted 失败后每 1.5s 重试），不会白屏。
        internal static void EnsurePanel()
        {
#pragma warning disable 4014   // 故意不等待：等就绪放到后台，UI 不能冻 15 秒
            EnsurePanelAsync();
#pragma warning restore 4014
        }

        // WebView2 只允许停在面板自己的地址：拖入文本/链接时不能被导航走
        // （Windows 外壳没有后退按钮，草稿会直接丢，审计 P1-4）。
        internal static bool IsPanelUrl(string uri)
        {
            if (string.IsNullOrEmpty(uri)) return false;
            if (string.Equals(uri, "about:blank", StringComparison.OrdinalIgnoreCase)) return true;
            try
            {
                var u = new Uri(uri);
                if (u.Scheme != Uri.UriSchemeHttp) return false;
                if (u.Port != 8090) return false;
                string host = u.Host.ToLowerInvariant();
                return host == "127.0.0.1" || host == "localhost" || host == "::1";
            }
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
