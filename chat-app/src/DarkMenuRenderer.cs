// DarkMenuRenderer.cs —— 深色菜单渲染器（含内部 DarkColors 配色表）
// 菜单项画成强调色渐变泡泡：和网页里的主按钮 / 选中行共用一套配色（bg + accent）。

using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Windows.Forms;

namespace LlamaChat
{
    internal sealed class DarkMenuRenderer : ToolStripProfessionalRenderer
    {
        private readonly Color bg;
        private readonly Color accent;

        // B-20/DC-03：删掉未使用的 2 参构造与只赋值不读的 fg（DarkColors.fg 一并清掉）。
        // 菜单文字颜色由 OnRenderItemText 的 TextOn() 按泡泡底色自适应，不吃传入的 fg。
        public DarkMenuRenderer(Color bg, Color accent)
            : base(new DarkColors(bg, accent))
        {
            this.bg = bg;
            this.accent = accent;
        }

        internal static Color Blend(Color a, Color b, double t)
        {
            if (t < 0) t = 0;
            if (t > 1) t = 1;
            return Color.FromArgb(
                (int)(a.R + (b.R - a.R) * t),
                (int)(a.G + (b.G - a.G) * t),
                (int)(a.B + (b.B - a.B) * t));
        }

        /// <summary>圆角矩形路径（半径取一半高度就是胶囊/泡泡）。</summary>
        private static GraphicsPath RoundRect(Rectangle r, int radius)
        {
            var path = new GraphicsPath();
            int d = Math.Max(1, Math.Min(radius, Math.Min(r.Width, r.Height) / 2)) * 2;
            path.AddArc(r.X, r.Y, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        private static double Luma(Color c)
        {
            return (0.2126 * c.R + 0.7152 * c.G + 0.0722 * c.B) / 255.0;
        }

        /// <summary>
        /// 文字颜色自适应：按泡泡顶部渐变色的亮度挑深字或浅字，
        /// 深色主题/深色强调色下也不会看不清。
        /// </summary>
        private Color TextOn(Color fill)
        {
            Color dark = Color.FromArgb(18, 20, 26);
            Color light = Color.FromArgb(250, 251, 255);
            double l = Luma(fill);
            return Math.Abs(l - Luma(dark)) >= Math.Abs(l - Luma(light)) ? dark : light;
        }

        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            using (var brush = new SolidBrush(bg))
            {
                e.Graphics.FillRectangle(brush, e.AffectedBounds);
            }
        }

        protected override void OnRenderMenuItemBackground(ToolStripItemRenderEventArgs e)
        {
            Graphics g = e.Graphics;
            ToolStripItem item = e.Item;
            Rectangle full = new Rectangle(Point.Empty, item.Size);

            // 先铺一层菜单底色，再在上面画泡泡
            using (var back = new SolidBrush(bg))
            {
                g.FillRectangle(back, full);
            }
            if (item is ToolStripSeparator) return;

            bool hot = item.Selected || item.Pressed;
            Rectangle rect = new Rectangle(1, 2, full.Width - 3, full.Height - 5);
            if (rect.Width <= 4 || rect.Height <= 4) return;

            SmoothingMode old = g.SmoothingMode;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            try
            {
                Color start = Blend(bg, accent, hot ? 0.40 : 0.24);
                Color end = Blend(bg, accent, hot ? 0.18 : 0.05);
                Color line = Blend(bg, accent, hot ? 0.62 : 0.42);
                using (GraphicsPath path = RoundRect(rect, rect.Height / 2))
                {
                    using (var brush = new LinearGradientBrush(
                        new Rectangle(rect.X, rect.Y, rect.Width, rect.Height + 1), start, end, 90f))
                    {
                        g.FillPath(brush, path);
                    }
                    using (var pen = new Pen(line))
                    {
                        g.DrawPath(pen, path);
                    }
                }
            }
            finally
            {
                g.SmoothingMode = old;
            }
        }

        protected override void OnRenderItemText(ToolStripItemTextRenderEventArgs e)
        {
            // 文字颜色跟着泡泡顶部渐变色的亮度走（悬停时底色更深，字色也跟着自适应）
            bool hot = e.Item.Selected || e.Item.Pressed;
            e.TextColor = TextOn(Blend(bg, accent, hot ? 0.40 : 0.24));
            base.OnRenderItemText(e);
        }

        protected override void OnRenderSeparator(ToolStripSeparatorRenderEventArgs e)
        {
            // 菜单栏里的竖线：一条淡强调色，左右留白由 separator 的 Margin 控制
            Rectangle b = e.Item.Bounds;
            using (var pen = new Pen(Blend(bg, accent, 0.34)))
            {
                e.Graphics.DrawLine(pen,
                    b.Width / 2, b.Height / 3,
                    b.Width / 2, b.Height - b.Height / 3);
            }
        }

        private sealed class DarkColors : ProfessionalColorTable
        {
            private readonly Color bg;
            private readonly Color accent;

            public DarkColors(Color bg, Color accent)
            {
                this.bg = bg;
                this.accent = accent;
            }

            public override Color MenuItemSelected { get { return Blend(bg, accent, 0.24); } }
            public override Color MenuItemBorder { get { return Blend(bg, accent, 0.42); } }
            public override Color MenuItemPressedGradientBegin { get { return Blend(bg, accent, 0.36); } }
            public override Color MenuItemPressedGradientEnd { get { return Blend(bg, accent, 0.36); } }
            public override Color MenuStripGradientBegin { get { return bg; } }
            public override Color MenuStripGradientEnd { get { return bg; } }
            public override Color SeparatorDark { get { return Blend(bg, accent, 0.34); } }
            public override Color SeparatorLight { get { return Blend(bg, accent, 0.34); } }
        }
    }
}
