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
                return Acquire(MutexName);
            }
            catch (UnauthorizedAccessException)
            {
                // 极少数受策略限制的账户不能建 Global 对象：会话内 Local 仍能防重复。
                try
                {
                    return Acquire(LocalMutexName);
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

        // 用「不请求初始所有权的构造 + WaitOne(0)」抢占，而不是 new Mutex(true, ...)：
        //   * 新对象或空闲 → WaitOne 返回 true，保存 held；
        //   * 已有实例在跑 → WaitOne(0) 返回 false，后启动者唤醒旧窗口后退出；
        //   * 上一个持有者没 Release 就退出（abandoned）→ WaitOne 抛 AbandonedMutexException，
        //     但所有权此时已归当前线程；必须接住并保存句柄，退出时 Release 才能生效（审计 P3-8）。
        private static bool Acquire(string name)
        {
            Mutex m = null;
            try
            {
                bool created;
                m = new Mutex(false, name, out created);
                bool owned;
                try
                {
                    owned = m.WaitOne(0);
                }
                catch (AbandonedMutexException)
                {
                    // WaitOne 抛异常时本线程已经拿到所有权：照常保存 held，退出时 Release。
                    owned = true;
                }
                if (!owned)
                {
                    m.Dispose();
                    return false;
                }
                held = m;
                return true;
            }
            catch
            {
                if (m != null)
                {
                    try { m.Dispose(); } catch { }
                }
                throw;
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
