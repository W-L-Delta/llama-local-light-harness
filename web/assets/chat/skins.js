(() => {
  const $ = (id) => document.getElementById(id);
  const LOGO_DIR = "/skins/";
  let manifest = null, curKey = "", curImage = "", active = 0, layers = [];
  let ready = false;

  function setVar(k, v) { if (v) document.documentElement.style.setProperty(k, v); }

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

  const VARS = ["--bg", "--bg0", "--bg1", "--panel", "--panel2", "--line", "--line2",
    "--text", "--dim", "--dim2", "--accent", "--accent-soft", "--user-bg", "--user-line",
    "--border", "--caption",
    "--field", "--hover", "--sunken", "--accent-fg", "--accent-text",
    "--accent-strong", "--accent-border", "--accent-faint",
    "--danger-bg", "--danger-line", "--danger-fg", "--stripe",
    "--red", "--amber", "--green",
    "--theme-text", "--theme-dim", "--theme-dim2", "--theme-accent-text",
    "--accent-text-on-dark", "--accent-text-on-light",
    "--code-bg", "--code-head", "--code-text",
    "--tok-kw", "--tok-control", "--tok-str", "--tok-com", "--tok-num", "--tok-hex",
    "--tok-fn", "--tok-type", "--tok-var", "--tok-key", "--tok-attr", "--tok-prop",
    "--tok-tag", "--tok-at", "--tok-sel"];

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
  function shade(hex, dl) {
    const c = hexToHsl(hex);
    return c ? hslToHex(c.h, c.s, c.l + dl) : hex;
  }
  function fade(hex, a) {
    const c = hexToHsl(hex);
    return c ? hsla(c.h, c.s, c.l, a) : hex;
  }

  function accentTextFor(accent, themeIsLight) {
    if (themeIsLight) return shade(accent, -46);
    const lifted = shade(accent, 46);
    return relLum(lifted) > 0.86 ? "#dbe6f5" : lifted;
  }

  function derivePalette(hex) {
    const base = normHex(hex);
    if (!base) return null;
    const light = relLum(base) > 0.35;                    // 浅底 → 深字
    const ink = light ? "#0f1115" : "#f7f9fc";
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
      "--accent-text": accentTextFor(accent, light),
      "--danger-bg": light ? "#fdecec" : "#3a1414",
      "--danger-line": light ? "#e8b4b4" : "#6b2a2a",
      "--danger-fg": light ? "#a01f1f" : "#ffb3b3",
      "--stripe": light ? "rgba(15,17,21,0.04)" : "rgba(255,255,255,0.05)",
      ...codePalette(light),
    };
  }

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

  function applyAccent(vars, hex, themeIsLight) {
    const c = hexToHsl(hex);
    if (!c) return;
    vars["--accent"] = hex;
    vars["--accent-soft"] = hsla(c.h, c.s, 45, themeIsLight ? 0.16 : 0.24);
    vars["--accent-strong"] = shade(hex, -8);
    vars["--accent-border"] = hsla(c.h, c.s, c.l, 0.45);
    vars["--accent-faint"] = hsla(c.h, c.s, c.l, 0.06);
    const onFillLight = relLum(hex) > 0.35;
    vars["--accent-fg"] = onFillLight ? "#0f1115" : "#ffffff";
    vars["--accent-text"] = accentTextFor(hex, themeIsLight);
  }

  function applySkin(skin, themeColor, imageUrl, accentColor) {
    if (!skin) return;
    const vars = (themeColor && derivePalette(themeColor)) || defaultVars(skin);
    const themeIsLight = relLum(normHex(themeColor || (skin && skin.bg0) || "#0b0e14")) > 0.35;
    if (accentColor) applyAccent(vars, accentColor, themeIsLight);
    Object.assign(vars, semanticColors(themeIsLight));
    vars["--theme-text"] = vars["--text"];
    vars["--theme-dim"] = vars["--dim"];
    vars["--theme-dim2"] = vars["--dim2"];
    vars["--theme-accent-text"] = vars["--accent-text"];
    const _bgAccent = normHex(vars["--accent"]) || "#4d6aff";
    vars["--accent-text-on-dark"] = accentTextFor(_bgAccent, false);
    vars["--accent-text-on-light"] = accentTextFor(_bgAccent, true);
    VARS.forEach((k) => setVar(k, vars[k]));
    try { localStorage.setItem("llama-palette", JSON.stringify(vars)); } catch (e) {}
    crossfade(imageUrl || "");
    const tint = $("tint");
    if (tint) tint.style.opacity = imageUrl ? "0" : "1";
    const logo = $("brandLogo");
    if (logo && skin.logo) logo.src = LOGO_DIR + skin.logo;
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
    if (sel && sel.value) { lastModel = sel.value; return sel.value; }
    return lastModel;
  }

  let lookCache = {};
  function roleOf(model) {
    const alias = window.__themeAlias || {};
    return (model && alias[model]) || model || "";
  }
  function themeFor(model) {
    const map = window.__themeCfg;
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
    const poolOn = !!(window.poolCfg && window.poolCfg.enabled);
    const themeColor = (poolOn ? "" : custom.theme) || cfg.accent || window.DEFAULT_THEME || "#ffffff";
    const accentColor = (poolOn ? "" : custom.accent) || cfg.accentColor || window.DEFAULT_ACCENT || "#4d6aff";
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
