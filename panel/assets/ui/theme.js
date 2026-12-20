/* 控制台主题：只跟随聊天设置里的「默认主题色」与「默认强调色」。
 *
 * 控制台是全局界面，不按模型卡变色（模型卡的颜色只作用于聊天页）。
 * 调色板推导与 web/assets/chat/skins.js 保持一致：
 * 主题色本身作为背景，文字按亮度自动深浅，强调色单独覆盖。
 * 两份实现是刻意重复的 —— 两个页面静态资源根不同（/assets 与 /ui-assets），
 * 共享一个文件反而要把其中一侧的发布路径改掉。
 */
(() => {
  const root = document.documentElement;

  function hexToHsl(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return null;
    const n = parseInt(m[1], 16);
    const r = ((n >> 16) & 255) / 255, g = ((n >> 8) & 255) / 255, b = (n & 255) / 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    const l = (max + min) / 2;
    let h = 0, s = 0;
    if (max !== min) {
      const d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      if (max === r) h = (g - b) / d + (g < b ? 6 : 0);
      else if (max === g) h = (b - r) / d + 2;
      else h = (r - g) / d + 4;
      h *= 60;
    }
    return { h, s: s * 100, l: l * 100 };
  }
  function hslToHex(h, s, l) {
    const S = Math.max(0, Math.min(100, s)) / 100, L = Math.max(0, Math.min(100, l)) / 100;
    const k = (n) => (n + h / 30) % 12;
    const a = S * Math.min(L, 1 - L);
    const f = (n) => L - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
    const to = (x) => Math.round(255 * x).toString(16).padStart(2, "0");
    return "#" + to(f(0)) + to(f(8)) + to(f(4));
  }
  function relLum(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return 0;
    const n = parseInt(m[1], 16);
    const rgb = [(n >> 16) & 255, (n >> 8) & 255, n & 255], w = [0.2126, 0.7152, 0.0722];
    let sum = 0;
    for (let i = 0; i < 3; i++) {
      const s = rgb[i] / 255;
      sum += (s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4)) * w[i];
    }
    return sum;
  }
  const norm = (hex) => {
    const t = String(hex || "").trim();
    if (/^#[0-9a-f]{6}$/i.test(t)) return t.toLowerCase();
    if (/^[0-9a-f]{6}$/i.test(t)) return "#" + t.toLowerCase();
    return "";
  };
  const shade = (hex, dl) => {
    const c = hexToHsl(hex);
    return c ? hslToHex(c.h, c.s, c.l + dl) : hex;
  };
  const fade = (hex, a) => {
    const c = hexToHsl(hex);
    return c ? "hsla(" + c.h.toFixed(0) + "," + c.s.toFixed(0) + "%," + c.l.toFixed(0) + "%," + a + ")" : hex;
  };

  // 新账户 / 未设置时的默认外观：白色主题 + 蓝色强调色（和聊天页 core.js 的常量对应）
  const DEFAULT_THEME = "#ffffff";
  const DEFAULT_ACCENT = "#4d6aff";

  const FIELDS = ["--bg", "--panel", "--panel-2", "--line", "--line-soft", "--text",
    "--muted", "--dim", "--accent", "--accent-soft",
    "--field", "--sunken", "--hover", "--line-strong", "--on-accent",
    "--accent-strong", "--accent-border", "--accent-faint", "--stripe",
    // 别名（不带连字符）：ui.css 里大量权限说明/边框用这三个名字，和聊天页 skins.js
    // 对齐。以前没生成，深色主题下会落回 :root 的浅色默认值——深色底上写深灰字，
    // 「自动判定」「工具权限上限」「只对这张卡生效」这些安全说明几乎看不见。
    "--panel2", "--line2", "--dim2",
    // 配置警告横幅（配置文件为空/损坏时的 #confBanner）：深色主题下也要可读
    "--banner-bg", "--banner-line", "--banner-fg"];

  // 把当前配色发给外壳（WinForms 标题栏 + 菜单栏只能由外壳自己画）。
  // 以前只有聊天页发 theme，浮出的控制台窗口因此一直是深色标题栏。
  function postTheme(caption, text, border, accent) {
    const wv = window.chrome && window.chrome.webview;
    if (!wv) return;
    try {
      wv.postMessage(JSON.stringify({
        type: "theme", caption: caption, text: text, border: border,
        // 显式给强调色：以前靠「border 位置传的就是 accent」这条隐式约定，
        // 浮出窗口/菜单各猜各的（审计 P3-24）。
        accent: accent || border,
      }));
    } catch (e) {}
  }

  function reset() {
    FIELDS.forEach((k) => root.style.removeProperty(k));
    postTheme("#0b0f14", "#e7eef7", "#263041", "#4c8dff");   // 默认深色主题
  }

  function apply(themeHex, accentHex) {
    const base = norm(themeHex) || norm(DEFAULT_THEME);
    if (!base) { reset(); return; }
    const light = relLum(base) > 0.35;
    const ink = light ? "#0f1115" : "#f7f9fc";
    const y = relLum(base);
    const accent = norm(accentHex) || norm(DEFAULT_ACCENT) || shade(base, y < 0.12 ? 45 : (y > 0.75 ? -55 : -28));
    const vars = {
      "--bg": base,
      "--panel": fade(shade(base, light ? 4 : -6), 0.90),
      "--panel-2": fade(shade(base, light ? 3 : -9), 0.82),
      "--line": light ? "rgba(15,17,21,0.15)" : "rgba(247,249,252,0.15)",
      "--line-soft": light ? "rgba(15,17,21,0.10)" : "rgba(247,249,252,0.10)",
      "--text": ink,
      "--muted": light ? "rgba(15,17,21,0.70)" : "rgba(247,249,252,0.70)",
      "--dim": light ? "rgba(15,17,21,0.52)" : "rgba(247,249,252,0.52)",
      "--accent": accent,
      "--accent-soft": fade(accent, 0.18),
      "--field": fade(shade(base, light ? 2 : -10), 0.94),
      "--sunken": shade(base, light ? -9 : -12),
      "--hover": fade(shade(base, light ? -5 : 9), 0.92),
      "--line-strong": light ? "rgba(15,17,21,0.28)" : "rgba(247,249,252,0.28)",
      "--on-accent": relLum(accent) > 0.35 ? "#0f1115" : "#ffffff",
      "--accent-strong": shade(accent, -8),
      "--accent-border": fade(accent, 0.45),
      "--accent-faint": fade(accent, 0.06),
      "--stripe": light ? "rgba(0,0,0,0.04)" : "rgba(255,255,255,0.05)",
      // 别名：公式与 web/assets/chat/skins.js 保持一致（panel2 明度 ±3/-9；
      // line2 固定 0.24；dim2 固定 0.52），浅色底用深色半透明、深色底用浅色半透明。
      "--panel2": fade(shade(base, light ? 3 : -9), 0.82),
      "--line2": light ? "rgba(15,17,21,0.24)" : "rgba(247,249,252,0.24)",
      "--dim2": light ? "rgba(15,17,21,0.52)" : "rgba(247,249,252,0.52)",
      // 配置警告横幅：#confBanner 用琥珀色系；浅色主题给深琥珀字，深色主题给亮琥珀字
      "--banner-bg": fade("#f0b64b", light ? 0.12 : 0.10),
      "--banner-line": fade("#f0b64b", light ? 0.45 : 0.32),
      "--banner-fg": shade("#f0b64b", light ? -35 : 18),
    };
    FIELDS.forEach((k) => root.style.setProperty(k, vars[k]));
    root.style.colorScheme = light ? "light" : "dark";
    // 首屏兜底：刷新时 theme-boot.js 会先贴这份缓存，避免先闪一下深色再变过来
    try { localStorage.setItem("llama-console-palette", JSON.stringify({ light: light, vars: vars })); } catch (e) {}
    postTheme(shade(base, light ? 4 : -6), ink, accent, accent);
  }

  let lastKey = null;
  async function load() {
    let settings = null, ok = false;
    try {
      const r = await fetch("/api/sessions", { cache: "no-store" });
      if (r.ok) {
        const j = await r.json();
        settings = (j && j.data && j.data.settings) || null;
        ok = true;
      }
    } catch (e) { /* 面板刚起时读不到，下一轮再试 */ }
    // 等 settings 真的到齐才首次 apply：之前这里先 apply 默认白/蓝，
    // 会把 <head> 里 theme-boot.js 贴好的上次配色覆盖掉，刷新就闪一下默认界面。
    if (!ok) return;
    const s = settings || {};
    const key = String(s.accent || "") + "|" + String(s.accentColor || "");
    if (key === lastKey) return;
    lastKey = key;
    apply(s.accent, s.accentColor);
  }

  load();
  setInterval(load, 5000);   // 聊天设置里改完，控制台最迟 5 秒跟上
  window.__consoleThemeRefresh = () => { lastKey = ""; load(); };
  // 设置里的默认色（render-look.js 里模型卡拾色器的兜底值要用）
  window.DEFAULT_THEME = DEFAULT_THEME;
  window.DEFAULT_ACCENT = DEFAULT_ACCENT;
})();
