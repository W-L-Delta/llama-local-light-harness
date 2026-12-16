// SingleInstance.cs —— Windows 外壳单实例（W4-25）
//
// 双击两次会起两个看门狗、两个 WebView2 profile 写者，theme.txt/window.txt 互相覆盖。
// 这里用命名 Mutex 做跨进程单实例；后启动的实例唤醒已有主窗口后退出。

using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

namespace LlamaChat
{
    internal static class SingleInstance
    {
        private const string MutexName = @"Global\TLH.Shell";
        private const string LocalMutexName = @"Local\TLH.Shell";
        private static Mutex held;
        private const int SW_SHOW = 5;
        private const int SW_RESTORE = 9;

        public static bool TryAcquire()
        {
            try
            {
                bool created;
                Mutex m = new Mutex(true, MutexName, out created);
                if (created)
                {
                    held = m;
                    return true;
                }
                m.Dispose();
                return false;
            }
            catch (UnauthorizedAccessException)
            {
                // 极少数受策略限制的账户不能建 Global 对象：会话内 Local 仍能防重复。
                try
                {
                    bool created;
                    Mutex m = new Mutex(true, LocalMutexName, out created);
                    if (created)
                    {
                        held = m;
                        return true;
                    }
                    m.Dispose();
                    return false;
                }
                catch
                {
                    return true;   // 连命名 Mutex 都建不了，别把操作者挡在外面
                }
            }
            catch
            {
                return true;
            }
        }

        public static void Release()
        {
            Mutex m = held;
            held = null;
            if (m == null) return;
            try { m.ReleaseMutex(); } catch { }
            try { m.Dispose(); } catch { }
        }

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);

        /// <summary>把已有实例的主窗口恢复（若最小化）并提到前台；最多等 3 秒。</summary>
        public static bool WakeExisting()
        {
            int myPid;
            string name;
            using (Process me = Process.GetCurrentProcess())
            {
                myPid = me.Id;
                name = me.ProcessName;
            }
            for (int attempt = 0; attempt < 30; attempt++)
            {
                Process[] procs;
                try { procs = Process.GetProcessesByName(name); }
                catch { return false; }
                try
                {
                    foreach (Process p in procs)
                    {
                        try
                        {
                            if (p.Id == myPid) continue;
                            p.Refresh();
                            IntPtr h = p.MainWindowHandle;
                            if (h == IntPtr.Zero) continue;
                            if (IsIconic(h)) ShowWindowAsync(h, SW_RESTORE);
                            else ShowWindowAsync(h, SW_SHOW);
                            SetForegroundWindow(h);
                            return true;
                        }
                        catch
                        {
                            // 另一个实例刚好退出：继续找下一个候选
                        }
                    }
                }
                finally
                {
                    foreach (Process p in procs)
                    {
                        try { p.Dispose(); } catch { }
                    }
                }
                Thread.Sleep(100);
            }
            return false;
        }
    }
}
