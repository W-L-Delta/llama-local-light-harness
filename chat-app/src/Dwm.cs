// Dwm.cs —— 让非客户区（标题栏/边框）跟着应用主题走：Win11 的 DWM 暗色 + 自定义颜色

using System;
using System.Runtime.InteropServices;

namespace LlamaChat
{
    internal static class Dwm
    {
        [DllImport("dwmapi.dll", PreserveSig = true)]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_BORDER_COLOR = 34;
        private const int DWMWA_CAPTION_COLOR = 35;
        private const int DWMWA_TEXT_COLOR = 36;

        private static int Ref(int r, int g, int b) { return r | (g << 8) | (b << 16); }

        private static int ParseHex(string hex, int dr, int dg, int db)
        {
            if (!string.IsNullOrEmpty(hex) && hex[0] == '#' && hex.Length >= 7)
            {
                int v;
                if (int.TryParse(hex.Substring(1, 6), System.Globalization.NumberStyles.HexNumber, null, out v))
                {
                    return Ref((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
                }
            }
            return Ref(dr, dg, db);
        }

        public static void ApplyColors(IntPtr hwnd, string caption, string text, string border)
        {
            if (hwnd == IntPtr.Zero) return;
            try
            {
                int on = 1;
                DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ref on, sizeof(int));
                int c = ParseHex(caption, 17, 21, 28);
                int t = ParseHex(text, 216, 223, 233);
                int b = ParseHex(border, 30, 38, 50);
                DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ref c, sizeof(int));
                DwmSetWindowAttribute(hwnd, DWMWA_TEXT_COLOR, ref t, sizeof(int));
                DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, ref b, sizeof(int));
            }
            catch { }
        }

        public static void ApplyDark(IntPtr hwnd)
        {
            ApplyColors(hwnd, null, null, null);
        }
    }
}
