/* 主题引擎 v3 —— 单一默认主题 + 每个模型卡自己的主题色（不再按模型「家族」切皮肤）
 *
 * 颜色优先级：当前模型卡配的 accent > 设置里的「默认主题色」> 默认主题（黑）
 * 背景图：当前模型卡配的背景（由面板提供 URL）；没有就不铺图，只留默认渐变。
 * 渐变（--bg0 / --bg1）保留，换模型/换主题色时仍然走 crossfade 过渡。
 */
(() => {
  const $ = (id) => document.getElementById(id);
  const LOGO_DIR = "/skins/";
  let manifest = null, curKey = "", curImage = "", active = 0, layers = [];
  // 首屏配色由 theme-boot.js 的缓存负责；状态/模型外观还没到之前绝不能先套默认白/蓝并把缓存覆盖。
  let ready = false;

  function setVar(k, v) { if (v) document.documentElement.style.setProperty(k, v); }

  // 背景图文字自适应：把图片缩成 24×24 采样平均相对亮度，选与背景对比更高的深/浅字。
  // #app 挂 bg-ink-light（深底浅字）或 bg-ink-dark（浅底深字）；清空/读取失败就不挂，退回主题字色。
  let inkSeq = 0;
  function setBgInk(kind) {
    const app = $("app");
    if (app) {
      app.classList.toggle("bg-ink-light", kind === "light");
      app.classList.toggle("bg-ink-dark", kind === "dark");
    }
    window.__bgInk = kind || "";
  }
  function analyzeBgInk(url) {
    inkSeq += 1;
    const seq = inkSeq;
    setBgInk("");
    if (!url) return;
    const img = new Image();
    img.onload = () => {
      if (seq !== inkSeq || url !== curImage) return;
      try {
        const n = 24;
        const c = document.createElement("canvas");
        c.width = n;
        c.height = n;
        const ctx = c.getContext("2d", { willReadFrequently: true });
        if (!ctx) return;
        ctx.drawImage(img, 0, 0, n, n);
        const px = ctx.getImageData(0, 0, n, n).data;
        const lin = (v) => {
          const s = v / 255;
          return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
        };
        let sum = 0, wt = 0;
        for (let i = 0; i < px.length; i += 4) {
          const a = px[i + 3] / 255;
          if (a <= 0) continue;
          const lum = 0.2126 * lin(px[i]) + 0.7152 * lin(px[i + 1]) + 0.0722 * lin(px[i + 2]);
          sum += lum * a;
          wt += a;
        }
        if (!wt) return;
        const avg = sum / wt;
        const contrast = (l) => (Math.max(l, avg) + 0.05) / (Math.min(l, avg) + 0.05);
        const darkOk = contrast(relLum("#0f1115")), lightOk = contrast(relLum("#f7f9fc"));
        setBgInk(darkOk >= lightOk ? "dark" : "light");
      } catch (e) {
        setBgInk("");
      }
    };
    img.onerror = () => { if (seq === inkSeq) setBgInk(""); };
    img.src = url;
  }

  // 只剩一个默认主题；manifest 保留 families 结构，兼容 /api/skins 的既有形状
  function skinFor() {
    if (!manifest || !manifest.families) return null;
    return manifest.families[manifest.fallback] || Object.values(manifest.families)[0] || null;
  }

  async function loadManifest() {
    try {
      const r = await fetch("/api/skins", { cache: "no-store" });
      if (r.ok) manifest = await r.json();
    } catch (e) { manifest = null; }
  }

  function postTheme(skin) {
    if (!skin) return;
    window.__lastThemePayload = skin;      // 便于自检：确认发出去的是 hex
    const wv = window.chrome && window.chrome.webview;
    if (!wv) return;
    try {
      wv.postMessage(JSON.stringify({
        type: "theme",
        caption: skin.caption,
        text: skin.text,
        border: skin.border || "#1e2632",
        accent: skin.accent,
      }));
    } catch (e) {}
  }

  // 接受完整 URL（模型卡背景来自面板），空串表示不铺图、只留渐变
  function crossfade(url) {
    const next_url = url || "";
    if (next_url === curImage) return;
    curImage = next_url;
    analyzeBgInk(next_url);
    if (!layers.length) return;
    if (!next_url) { layers.forEach((l) => l.classList.remove("on")); return; }
    const next = layers[1 - active], prev = layers[active];
    next.style.backgroundImage = 'url("' + next_url + '")';
    next.classList.add("on");
    prev.classList.remove("on");
    active = 1 - active;
  }

  // 把「一个主题色」推导成整套配色。
  // 亮/暗由底色明度决定：深色底配浅字，浅色底配深字（文字始终是 tinted 中性色，不是纯黑纯白）。
  const VARS = ["--bg", "--bg0", "--bg1", "--panel", "--panel2", "--line", "--line2",
    "--text", "--dim", "--dim2", "--accent", "--accent-soft", "--user-bg", "--user-line",
    "--border", "--caption",
    // 语义变量：控件底色 / 悬停 / 深底 / 强调色上的文字 / 危险色 / 条纹
    "--field", "--hover", "--sunken", "--accent-fg", "--accent-text",
    // 渐变（按钮 / 选中行 / 泡泡）用的强调色档位，取值和控制台一致
    "--accent-strong", "--accent-border", "--accent-faint",
    "--danger-bg", "--danger-line", "--danger-fg", "--stripe",
    // 语义色也要跟着主题重算：以前硬写在 :root，浅色主题下对比度不足
    "--red", "--amber", "--green",
    // 背景图文字自适应：主题原字色副本（给不透明的代码块/表头等复位）+ 两种强调文字变体
    "--theme-text", "--theme-dim", "--theme-dim2", "--theme-accent-text",
    "--accent-text-on-dark", "--accent-text-on-light",
    // 代码块与语法高亮：随主题明暗自适应的同一套 token，不再固定深色
    "--code-bg", "--code-head", "--code-text",
    "--tok-kw", "--tok-control", "--tok-str", "--tok-com", "--tok-num", "--tok-hex",
    "--tok-fn", "--tok-type", "--tok-var", "--tok-key", "--tok-attr", "--tok-prop",
    "--tok-tag", "--tok-at", "--tok-sel"];

  // 语义色两套取值：浅色主题用压深的版本，保证白底上 ≥ AA 4.5:1。
  function semanticColors(light) {
    return light
      ? { "--red": "#b42318", "--amber": "#8a5a00", "--green": "#1a7f37" }
      : { "--red": "#f85149", "--amber": "#d29922", "--green": "#3fb950" };
  }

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
      if (max === r) h = ((g - b) / d + (g < b ? 6 : 0));
      else if (max === g) h = ((b - r) / d + 2);
      else h = ((r - g) / d + 4);
      h *= 60;
    }
    return { h, s: s * 100, l: l * 100 };
  }

  // 外壳（WinForms）只认 #rrggbb：把 HSL 再转回 hex 再发过去，否则 ColorFromHex 解析失败
  // 会退回默认深色，表现就是「网页变浅了、顶部菜单还是黑的」。
  function hslToHex(h, s, l) {
    const S = Math.max(0, Math.min(100, s)) / 100, L = Math.max(0, Math.min(100, l)) / 100;
    const k = (n) => (n + h / 30) % 12;
    const a = S * Math.min(L, 1 - L);
    const f = (n) => L - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
    const to = (x) => Math.round(255 * x).toString(16).padStart(2, "0");
    return "#" + to(f(0)) + to(f(8)) + to(f(4));
  }
  const hsla = (h, s, l, a) => "hsla(" + h.toFixed(0) + ", " + Math.max(0, Math.min(100, s)).toFixed(0) + "%, "
    + Math.max(0, Math.min(100, l)).toFixed(0) + "%, " + a + ")";

  // 相对亮度（WCAG）：决定文字用深色还是浅色
  function relLum(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return 0;
    const n = parseInt(m[1], 16);
    const rgb = [(n >> 16) & 255, (n >> 8) & 255, n & 255];
    const w = [0.2126, 0.7152, 0.0722];
    let sum = 0;
    for (let i = 0; i < 3; i++) {
      const s = rgb[i] / 255;
      const lin = s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
      sum += lin * w[i];
    }
    return sum;
  }
  function normHex(hex) {
    const t = String(hex || "").trim();
    if (/^#[0-9a-f]{6}$/i.test(t)) return t.toLowerCase();
    if (/^[0-9a-f]{6}$/i.test(t)) return "#" + t.toLowerCase();
    return "";
  }
  // 只动明度，色相/饱和度保持不变
  function shade(hex, dl) {
    const c = hexToHsl(hex);
    return c ? hslToHex(c.h, c.s, c.l + dl) : hex;
  }
  // 同色半透明
  function fade(hex, a) {
    const c = hexToHsl(hex);
    return c ? hsla(c.h, c.s, c.l, a) : hex;
  }

  // 压在 --accent-soft 淡底上的文字色：跟**主题**深浅走，不跟强调色亮度走。
  // 以前用 shade(hex, ±42/55)：浅色强调色 +55 会被裁到纯白，白底上就成了「白字白底」
  // （清单胶囊看不见就是这个）。浅主题 → 压深；深主题 → 提亮，太亮就退到固定浅色。
  function accentTextFor(accent, themeIsLight) {
    if (themeIsLight) return shade(accent, -46);
    const lifted = shade(accent, 46);
    return relLum(lifted) > 0.86 ? "#dbe6f5" : lifted;
  }

  // 主题色 = 选的那个颜色**本身**（不再调制成一套暗色）。
  // 只按它的亮度决定文字深浅；面板/输入框是它的同色变体，保证还是同一个颜色。
  function derivePalette(hex) {
    const base = normHex(hex);
    if (!base) return null;
    const light = relLum(base) > 0.35;                    // 浅底 → 深字
    const ink = light ? "#0f1115" : "#f7f9fc";
    // 没单独配强调色时，取同色系里"和背景对比够"的变体：
    // 很暗的底 → 提亮；中间调/浅底 → 压深。否则按钮会和背景糊在一起。
    const y = relLum(base);
    const accent = shade(base, y < 0.12 ? 45 : (y > 0.75 ? -55 : -28));
    return {
      "--bg": base,
      "--bg0": base,
      "--bg1": shade(base, light ? -6 : 7),
      "--panel": fade(shade(base, light ? 4 : -6), 0.88),
      "--panel2": fade(shade(base, light ? 3 : -9), 0.80),
      "--line": light ? "rgba(15,17,21,0.15)" : "rgba(247,249,252,0.15)",
      "--line2": light ? "rgba(15,17,21,0.24)" : "rgba(247,249,252,0.24)",
      "--text": ink,
      "--dim": light ? "rgba(15,17,21,0.70)" : "rgba(247,249,252,0.70)",
      "--dim2": light ? "rgba(15,17,21,0.52)" : "rgba(247,249,252,0.52)",
      "--accent": accent,
      "--accent-soft": fade(accent, 0.20),
      // 和控制台同一套：实底按钮的深一档 / 渐变描边 / 渐变淡端
      "--accent-strong": shade(accent, -8),
      "--accent-border": fade(accent, 0.45),
      "--accent-faint": fade(accent, 0.06),
      "--user-bg": fade(shade(base, light ? -5 : 12), 0.85),
      "--user-line": fade(accent, 0.55),
      "--border": shade(base, light ? -18 : 20),
      "--caption": base,                                  // 标题栏就是选的颜色
      "--field": fade(shade(base, light ? 3 : -10), 0.94),
      "--hover": fade(shade(base, light ? -5 : 9), 0.92),
      "--sunken": shade(base, light ? -9 : -12),
      "--accent-fg": relLum(accent) > 0.35 ? "#0f1115" : "#ffffff",
      // 用在 accent-soft 淡底上的文字：必须从**强调色**推，
      // 之前从主题底色推，白底会得到浅灰，选中行文字几乎看不见。
      "--accent-text": accentTextFor(accent, light),
      "--danger-bg": light ? "#fdecec" : "#3a1414",
      "--danger-line": light ? "#e8b4b4" : "#6b2a2a",
      "--danger-fg": light ? "#a01f1f" : "#ffb3b3",
      "--stripe": light ? "rgba(15,17,21,0.04)" : "rgba(255,255,255,0.05)",
      ...codePalette(light),
    };
  }

  // 代码块与语法高亮 token：浅色主题用浅底深字，深色主题用深底浅字。
  function codePalette(light) {
    return light ? {
      "--code-bg": "#f6f8fd", "--code-head": "#edf1fa", "--code-text": "#27314c",
      "--tok-kw": "#7c4dcc", "--tok-control": "#7c4dcc", "--tok-str": "#1a8a64",
      "--tok-com": "#7b879f", "--tok-num": "#b35d1a", "--tok-hex": "#b35d1a",
      "--tok-fn": "#2d58c9", "--tok-type": "#1a7f8f", "--tok-var": "#2d58c9",
      "--tok-key": "#2d58c9", "--tok-attr": "#b35d1a", "--tok-prop": "#2d58c9",
      "--tok-tag": "#c14869", "--tok-at": "#b35d1a", "--tok-sel": "#b35d1a",
    } : {
      "--code-bg": "#0d1320", "--code-head": "#171f30", "--code-text": "#d7def0",
      "--tok-kw": "#c5a1ff", "--tok-control": "#c5a1ff", "--tok-str": "#83d9b3",
      "--tok-com": "#7f8aa3", "--tok-num": "#ffc07d", "--tok-hex": "#ffc07d",
      "--tok-fn": "#93b3ff", "--tok-type": "#7ad4d1", "--tok-var": "#93b3ff",
      "--tok-key": "#93b3ff", "--tok-attr": "#ffc07d", "--tok-prop": "#93b3ff",
      "--tok-tag": "#ff9fbd", "--tok-at": "#c5a1ff", "--tok-sel": "#ffc07d",
    };
  }

  // 默认主题（没设主题色）时的整份变量，来自 /api/skins 的 default 家族
  function defaultVars(skin) {
    const light = relLum(normHex(skin.bg0 || "#ffffff")) > 0.35;
    return {
      "--bg": skin.bg0,
      "--bg0": skin.bg0,
      "--bg1": skin.bg1,
      "--panel": skin.panel,
      "--panel2": skin.panel2,
      "--line": skin.line,
      "--line2": skin.line2,
      "--text": skin.text,
      "--dim": skin.dim,
      "--dim2": skin.dim2 || skin.dim,
      "--accent": skin.accent,
      "--accent-soft": skin.accentSoft,
      "--accent-strong": shade(skin.accent, -8),
      "--accent-border": fade(skin.accent, 0.45),
      "--accent-faint": fade(skin.accent, 0.06),
      "--user-bg": skin.userBg,
      "--user-line": skin.userLine,
      "--border": skin.border || "#1e2632",
      "--caption": skin.caption || "#000000",
      "--field": skin.field || "#0f141b",
      "--hover": skin.hover || "#161d27",
      "--sunken": skin.sunken || "#080b10",
      "--accent-fg": skin.accentFg || "#ffffff",
      "--accent-text": skin.accentText || "#a9c8ff",
      "--danger-bg": skin.dangerBg || "#3a1a1a",
      "--danger-line": skin.dangerLine || "#5c2a2a",
      "--danger-fg": skin.dangerFg || "#ff9d95",
      "--stripe": skin.stripe || "rgba(255, 255, 255, 0.02)",
      ...codePalette(light),
    };
  }

  // 强调色只覆盖「有色的胶囊/按钮」，不动背景与文字
  function applyAccent(vars, hex, themeIsLight) {
    const c = hexToHsl(hex);
    if (!c) return;
    vars["--accent"] = hex;
    vars["--accent-soft"] = hsla(c.h, c.s, 45, themeIsLight ? 0.16 : 0.24);
    vars["--accent-strong"] = shade(hex, -8);
    vars["--accent-border"] = hsla(c.h, c.s, c.l, 0.45);
    vars["--accent-faint"] = hsla(c.h, c.s, c.l, 0.06);
    // 两种文字色要分开算：
    //   --accent-fg   = 压在强调色实底（主按钮）上的文字 → 看强调色亮度
    //   --accent-text = 压在 accent-soft 淡底（胶囊/选中行）上的文字 → 看主题深浅
    const onFillLight = relLum(hex) > 0.35;
    vars["--accent-fg"] = onFillLight ? "#0f1115" : "#ffffff";
    vars["--accent-text"] = accentTextFor(hex, themeIsLight);
  }

  function applySkin(skin, themeColor, imageUrl, accentColor) {
    if (!skin) return;
    // 主题色 = 整套配色（背景/面板/边框/文字）；强调色 = 胶囊/按钮
    const vars = (themeColor && derivePalette(themeColor)) || defaultVars(skin);
    // 没设主题色时也要按默认主题的底色判断深浅：默认是白底，旧代码只看 themeColor，
    // 默认主题一直被当成深色，强调色文字和语义色都会算成暗底版本。
    const themeIsLight = relLum(normHex(themeColor || (skin && skin.bg0) || "#0b0e14")) > 0.35;
    if (accentColor) applyAccent(vars, accentColor, themeIsLight);
    Object.assign(vars, semanticColors(themeIsLight));
    // 原主题字色副本：不透明岛（代码块/思考框/表头/inline code/头像）用它复位自适应后的字色。
    vars["--theme-text"] = vars["--text"];
    vars["--theme-dim"] = vars["--dim"];
    vars["--theme-dim2"] = vars["--dim2"];
    vars["--theme-accent-text"] = vars["--accent-text"];
    const _bgAccent = normHex(vars["--accent"]) || "#4d6aff";
    vars["--accent-text-on-dark"] = accentTextFor(_bgAccent, false);
    vars["--accent-text-on-light"] = accentTextFor(_bgAccent, true);
    VARS.forEach((k) => setVar(k, vars[k]));
    // 记下这一套调色板：下次刷新由 theme-boot.js 在首屏先贴上去，避免闪黑
    try { localStorage.setItem("llama-palette", JSON.stringify(vars)); } catch (e) {}
    crossfade(imageUrl || "");
    const tint = $("tint");
    // 有自定义背景图时不再压暗：要的是图片本来的色彩
    if (tint) tint.style.opacity = imageUrl ? "0" : "1";
    const logo = $("brandLogo");
    if (logo && skin.logo) logo.src = LOGO_DIR + skin.logo;
    // 调色板里这几个本来就是 hex，直接交给外壳（外壳只认 #rrggbb）
    postTheme({
      caption: vars["--caption"],
      text: vars["--text"],
      border: vars["--border"],
      accent: vars["--accent"],
    });
  }

  let lastModel = "";
  function currentModel() {
    const sel = $("model");
    // 以前这里要求状态文字恰好是「已连接」才认模型 —— 打开设置/重连时状态一变，
    // 模型就变成空串，主题立刻落回默认黑、背景也被清掉。现在只认下拉框，
    // 下拉框为空时才用上次记住的模型。
    if (sel && sel.value) { lastModel = sel.value; return sel.value; }
    return lastModel;
  }

  // 每个模型卡的主题：{accent, image}。由面板在 state 里下发，绑定到 window.__themeCfg
  let lookCache = {};
  function roleOf(model) {
    const alias = window.__themeAlias || {};
    return (model && alias[model]) || model || "";
  }
  function themeFor(model) {
    const map = window.__themeCfg;
    // 注意：空对象也要覆盖缓存 —— 操作者把最后一个模型外观清掉时，接口会返回 {}
    if (map && typeof map === "object") lookCache = map;
    const hit = model && lookCache[roleOf(model)];
    return hit && typeof hit === "object" ? { ...hit, __role: roleOf(model) } : {};
  }

  function tick() {
    if (!ready) return;
    const skin = skinFor();
    if (!skin) return;
    const cfg = window.__skinCfg || {};
    const model = currentModel();
    const custom = themeFor(model);
    // 多模型常驻：全局主题色/强调色一律用设置里的默认值，模型卡只保留聊天背景。
    // 否则同时常驻多个模型时，界面会跟着「当前模型」变色，和「全局外观」的语义冲突。
    const poolOn = !!(window.poolCfg && window.poolCfg.enabled);
    // 主题色：模型卡（非常驻时）> 设置里的默认主题色 > 新账户默认（白）
    const themeColor = (poolOn ? "" : custom.theme) || cfg.accent || window.DEFAULT_THEME || "#ffffff";
    // 强调色：模型卡（非常驻时）> 设置里的默认强调色 > 新账户默认（蓝）
    const accentColor = (poolOn ? "" : custom.accent) || cfg.accentColor || window.DEFAULT_ACCENT || "#4d6aff";
    // 背景图单独走 URL（带内容 rev，浏览器可长期缓存）；custom.bg 是模型卡覆盖的 rev，不是图本身。
    // 优先级：模型卡背景（仅该模型自己的外观）> 设置里的全局默认背景 > 空（用主题渐变）。
    // 全局背景存放在面板同一个 model-themes sidecar 的保留键 __default__，出网只给 rev。
    // 设置弹窗的即时预览（上传但未保存）：直接用 data URL 铺图，不写 sidecar，也不进 state；
    // 关闭设置即丢弃，所以这里只覆盖「全局默认」这一档，模型卡背景仍然优先。
    const appearancePreview = window.__appearancePreview || null;
    const previewBg = appearancePreview && appearancePreview.backgroundDataUrl
      ? appearancePreview.backgroundDataUrl : "";
    const imageUrl = custom.bg
      ? "/api/model-background?role=" + encodeURIComponent(custom.__role || "") + "&rev=" + encodeURIComponent(custom.bg)
      : (previewBg || (cfg.background
        ? "/api/model-background?role=__default__&rev=" + encodeURIComponent(cfg.background)
        : ""));
    // 原生控件（<select>、滚动条、复选框）不吃 CSS 变量，只能靠 color-scheme
    const _hex = String(themeColor || "#ffffff").replace("#", "");
    const _rgb = [0, 2, 4].map((i) => parseInt(_hex.substr(i, 2), 16) || 0);
    const _lum = (0.299 * _rgb[0] + 0.587 * _rgb[1] + 0.114 * _rgb[2]) / 255;
    document.documentElement.style.colorScheme = _lum < 0.5 ? "dark" : "light";
    const brandName = $("brandName");
    if (brandName) {
      const label = skin.title || "TL Harness";
      brandName.textContent = label;
      brandName.title = model ? (label + " · " + model) : label;
    }
    // 有没有模型卡背景图只决定空态背景是「磨砂背景图」还是主题渐变；欢迎层的 class 由 syncWelcomeState 决定。
    window.__hasModelBackground = !!imageUrl;
    if (typeof window.syncWelcomeState === "function") window.syncWelcomeState();
    const key = themeColor + "|" + accentColor + "|" + imageUrl + "|" + (skin.caption || "");
    if (key === curKey) return;
    curKey = key;
    applySkin(skin, themeColor, imageUrl, accentColor);
  }

  function enableSkins() {
    ready = true;
    curKey = "";
    tick();
  }
  window.__enableSkins = enableSkins;

  async function boot() {
    layers = [$("bgA"), $("bgB")].filter(Boolean);
    await loadManifest();
    window.__skinRefresh = () => { curKey = ""; tick(); };
    window.__themeRefresh = () => { curKey = ""; tick(); };
    tick();
    setInterval(tick, 1500);
    const sel = $("model");
    if (sel) sel.addEventListener("change", () => { curKey = ""; tick(); });
  }

  boot();
})();
