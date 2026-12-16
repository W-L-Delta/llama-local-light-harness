// PythonFinder.cs —— 找可用的 Python 启动方式（B-16）
//
// 旧实现只查 PATH 里的 pythonw.exe 与 %LOCALAPPDATA%\Programs\Python、Program Files；
// Microsoft Store 版 Python（WindowsApps 下的 App Execution Alias）、PATH 里只有
// python.exe 的安装、以及 py/pyw 启动器都会漏掉，点 tlh.exe 只看到空白/错误页。
// 纯逻辑（文件系统可注入），MiniJsonTests 里能直接模拟各候选顺序。
using System;
using System.IO;

namespace LlamaChat
{
    /// <summary>一个可用的 Python 启动方式：exe + 前置参数（py/pyw 需要 -3）。</summary>
    internal sealed class PythonCommand
    {
        public readonly string Exe;
        public readonly string[] Prefix;

        public PythonCommand(string exe, string[] prefix)
        {
            Exe = exe;
            Prefix = prefix ?? new string[0];
        }

        public string Display
        {
            get
            {
                if (Prefix.Length == 0) return Exe;
                return Exe + " " + string.Join(" ", Prefix);
            }
        }
    }

    internal static class PythonFinder
    {
        private static readonly string[] PythonwOnly = new string[] { "pythonw.exe" };
        private static readonly string[] PythonNames = new string[] { "pythonw.exe", "python.exe" };
        private static readonly string[] StoreNames = new string[] { "pythonw.exe", "python.exe", "python3.exe" };
        private static readonly string[] PathFallbackNames = new string[] { "python.exe", "python3.exe" };
        private static readonly string[] LauncherNames = new string[] { "pyw.exe", "py.exe" };
        private static readonly string[] Py3Prefix = new string[] { "-3" };

        public static PythonCommand Find()
        {
            string path = Environment.GetEnvironmentVariable("PATH") ?? "";
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string windir = Environment.GetEnvironmentVariable("WINDIR");
            if (string.IsNullOrEmpty(windir)) windir = Environment.GetEnvironmentVariable("SystemRoot");
            return Find(path, local, pf, windir ?? "", File.Exists, SafeListDirs);
        }

        /// <summary>
        /// 固定顺序：PATH 的 pythonw → 当前账户安装 → 系统级安装 → WindowsApps 别名（Store）→
        /// pyw/py 启动器（带 -3）→ PATH 的 python/python3 兜底。fileExists/listDirs 可注入，便于模拟测试。
        /// </summary>
        public static PythonCommand Find(string pathEnv, string localAppData, string programFiles,
                                         string windowsDir, Func<string, bool> fileExists,
                                         Func<string, string[]> listDirs)
        {
            string[] pathDirs = SplitPath(pathEnv);

            // 1) PATH 里的 pythonw.exe（原有行为，优先无控制台窗口的 pythonw）
            PythonCommand found = FindInDirs(pathDirs, PythonwOnly, fileExists, null);
            if (found != null) return found;

            // 2) 当前账户安装：%LOCALAPPDATA%\Programs\Python\Python3xx\pythonw.exe（版本号大的优先）
            if (!string.IsNullOrEmpty(localAppData))
            {
                found = FindInVersionDirs(Path.Combine(localAppData, "Programs", "Python"),
                                          fileExists, listDirs);
                if (found != null) return found;
            }

            // 3) 系统级安装：%ProgramFiles%\Python3xx\pythonw.exe
            if (!string.IsNullOrEmpty(programFiles))
            {
                found = FindInVersionDirs(programFiles, fileExists, listDirs);
                if (found != null) return found;
            }

            // 4) Microsoft Store 版 Python：App Execution Alias 在 WindowsApps 下（常不在 PATH 里）。
            //    放在原有 1-3 之后，保持老机器上的选择不变；Store 安装只会有这里。
            if (!string.IsNullOrEmpty(localAppData))
            {
                string aliasDir = Path.Combine(localAppData, "Microsoft", "WindowsApps");
                found = FindInDirs(new string[] { aliasDir }, StoreNames, fileExists, null);
                if (found != null) return found;
            }

            // 5) Python Launcher：pyw.exe / py.exe，用 `-3` 启动（系统级安装常在 %WINDIR%）
            if (!string.IsNullOrEmpty(localAppData))
            {
                found = FindInDirs(new string[] { Path.Combine(localAppData, "Programs", "Python", "Launcher") },
                                   LauncherNames, fileExists, Py3Prefix);
                if (found != null) return found;
            }
            if (!string.IsNullOrEmpty(windowsDir))
            {
                found = FindInDirs(new string[] { windowsDir }, LauncherNames, fileExists, Py3Prefix);
                if (found != null) return found;
            }
            found = FindInDirs(pathDirs, LauncherNames, fileExists, Py3Prefix);
            if (found != null) return found;

            // 6) 最后兜底：PATH 里只有 python.exe / python3.exe 的安装（没有 pythonw 的少见布局）
            return FindInDirs(pathDirs, PathFallbackNames, fileExists, null);
        }

        private static string[] SplitPath(string pathEnv)
        {
            if (string.IsNullOrEmpty(pathEnv)) return new string[0];
            return pathEnv.Split(new char[] { ';' }, StringSplitOptions.RemoveEmptyEntries);
        }

        private static PythonCommand FindInDirs(string[] dirs, string[] names,
                                                Func<string, bool> fileExists, string[] prefix)
        {
            if (dirs == null || names == null || fileExists == null) return null;
            // 先在所有目录里找更优的名字（pythonw），再退而找 python；避免 PATH 前端的
            // python.exe 抢过后端目录里的 pythonw.exe。
            foreach (string name in names)
            {
                foreach (string raw in dirs)
                {
                    string dir = (raw ?? "").Trim().Trim('"');
                    if (dir.Length == 0) continue;
                    string candidate;
                    try { candidate = Path.Combine(dir, name); }
                    catch { continue; }
                    try
                    {
                        if (fileExists(candidate)) return new PythonCommand(candidate, prefix);
                    }
                    catch { }
                }
            }
            return null;
        }

        private static PythonCommand FindInVersionDirs(string root, Func<string, bool> fileExists,
                                                       Func<string, string[]> listDirs)
        {
            if (string.IsNullOrEmpty(root) || listDirs == null) return null;
            string[] dirs;
            try { dirs = listDirs(root) ?? new string[0]; }
            catch { return null; }
            // 按名字里的版本号取最大（Python312 优先于 Python39）。
            // 旧实现按字典序倒扫，"Python39" > "Python312" 会选错版本。
            string best = null;
            long bestVer = long.MinValue;
            foreach (string d in dirs)
            {
                string name = Path.GetFileName(d);
                if (string.IsNullOrEmpty(name)
                    || !name.StartsWith("Python", StringComparison.OrdinalIgnoreCase)) continue;
                long ver = VersionNumber(name);
                if (best == null || ver > bestVer
                    || (ver == bestVer && string.Compare(d, best, StringComparison.OrdinalIgnoreCase) > 0))
                {
                    best = d;
                    bestVer = ver;
                }
            }
            if (best == null) return null;
            return FindInDirs(new string[] { best }, PythonNames, fileExists, null);
        }

        private static long VersionNumber(string name)
        {
            long value = 0;
            bool any = false;
            foreach (char c in name)
            {
                if (c < '0' || c > '9') continue;
                any = true;
                value = value * 10 + (c - '0');
                if (value > 1000000000L) return value;      // 防异常长目录名溢出
            }
            return any ? value : -1;
        }

        private static string[] SafeListDirs(string root)
        {
            try
            {
                if (string.IsNullOrEmpty(root) || !Directory.Exists(root)) return new string[0];
                return Directory.GetDirectories(root);
            }
            catch
            {
                return new string[0];
            }
        }
    }
}
