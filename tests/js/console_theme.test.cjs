// console_theme.test.cjs —— 控制台主题引擎（panel/assets/ui/theme.js）运行时测试。
//
// 背景（审计 2026-12-06 UI-02）：theme.js 的 FIELDS/vars 少了 --panel2 / --line2 /
// --dim2 三个别名，浅色主题靠 ui.css :root 的默认值还能看，深色主题下却继续用
// 「深色半透明」的浅色默认值：深色底上写深灰字，权限说明（自动判定 / 工具权限上限 /
// 只对这张卡生效）几乎不可见，边框也消失。
//
// theme.js 是 classic script，不导出内部函数，所以这里用 vm 造一个最小 DOM/网络环境
// 把它整个跑起来：先按默认白/蓝渲染一帧，再让 /api/sessions 返回指定主题色触发 apply，
// 然后检查 <html> 上实际写进去的 CSS 变量。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(
  path.join(__dirname, "..", "..", "panel", "assets", "ui", "theme.js"), "utf8");
const DARK_THEME = "#101418";
const DARK_ACCENT = "#4d6aff";

// ---------- 颜色工具（够用就行：只处理 theme.js 会产出的格式） ----------

function parseHex(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255, a: 1 };
}

function parseRgba(str) {
  const m = /^rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([\d.]+)\s*\)$/.exec(String(str || "").trim());
  if (!m) return null;
  return { r: Number(m[1]), g: Number(m[2]), b: Number(m[3]), a: Number(m[4]) };
}

function parseColor(str) {
  return parseHex(str) || parseRgba(str);
}

// 半透明色压在底色上的实际颜色（CSS 的 alpha 混合）
function over(color, bgHex) {
  const c = parseColor(color);
  const bg = parseHex(bgHex);
  if (!c || !bg) return null;
  if (c.a >= 1) return { r: c.r, g: c.g, b: c.b };
  const mix = (f, b) => Math.round(f * c.a + b * (1 - c.a));
  return { r: mix(c.r, bg.r), g: mix(c.g, bg.g), b: mix(c.b, bg.b) };
}

// WCAG 相对亮度
function relLum(rgb) {
  const w = [0.2126, 0.7152, 0.0722];
  const ch = [rgb.r, rgb.g, rgb.b].map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return ch[0] * w[0] + ch[1] * w[1] + ch[2] * w[2];
}

function contrastOn(fg, bgHex) {
  const fgRgb = over(fg, bgHex);
  const bgRgb = parseHex(bgHex);
  if (!fgRgb || !bgRgb) return 0;
  const a = relLum(fgRgb), b = relLum(bgRgb);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

function hslaLightness(str) {
  const m = /^hsla\(\s*[\d.]+\s*,\s*[\d.]+%\s*,\s*([\d.]+)%\s*,\s*([\d.]+)\s*\)$/
    .exec(String(str || "").trim());
  return m ? { l: Number(m[1]), a: Number(m[2]) } : null;
}

// ---------- 用 vm 跑 theme.js ----------

function runTheme(settings) {
  const props = Object.create(null);
  const rootStyle = {
    setProperty(key, value) { props[key] = String(value); },
    removeProperty(key) { delete props[key]; },
    colorScheme: "",
  };
  const win = { chrome: null };
  const sandbox = {
    window: win,
    document: { documentElement: { style: rootStyle }, addEventListener() {} },
    localStorage: { getItem() { return null; }, setItem() {} },
    // 模拟 /api/sessions：返回聊天设置里的「默认主题色 / 强调色」
    fetch() {
      return Promise.resolve({
        ok: true,
        json() { return Promise.resolve({ data: { settings: settings } }); },
      });
    },
    setInterval() { return 0; },
    clearInterval() {},
    setTimeout,
    clearTimeout,
    console,
  };
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox, { filename: "theme.js" });
  return { props, win, rootStyle };
}

async function themeVars(settings) {
  const ctx = runTheme(settings);
  // IIFE 结尾本身会 apply 默认白/蓝一帧；这里再触发一次 settings 读取，等异步 load 跑完
  ctx.win.__consoleThemeRefresh();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  return ctx;
}

// ---------- 断言 ----------

const fails = [];
function check(cond, msg) {
  if (!cond) fails.push(msg);
}

(async () => {
  const light = await themeVars({});
  const dark = await themeVars({ accent: DARK_THEME, accentColor: DARK_ACCENT });

  for (const name of ["--panel2", "--line2", "--dim2", "--banner-bg", "--banner-line", "--banner-fg"]) {
    check(light.props[name], "浅色主题没有生成 " + name);
    check(dark.props[name], "深色主题没有生成 " + name);
  }
  check(light.rootStyle.colorScheme === "light", "默认白主题 colorScheme 应为 light");
  check(dark.rootStyle.colorScheme === "dark", "深色主题 colorScheme 应为 dark");

  // 明暗两套别名的取值必须真的跟着主题翻转（旧 bug：深色主题仍是深色半透明）
  check(light.props["--line2"] === "rgba(15,17,21,0.24)",
    "浅色 --line2 应沿用 skins.js 的 rgba(15,17,21,0.24)，实际：" + light.props["--line2"]);
  check(dark.props["--line2"] === "rgba(247,249,252,0.24)",
    "深色 --line2 必须翻成浅色半透明，实际：" + dark.props["--line2"]);
  check(light.props["--dim2"] === "rgba(15,17,21,0.52)",
    "浅色 --dim2 应沿用 skins.js 的 rgba(15,17,21,0.52)，实际：" + light.props["--dim2"]);
  check(dark.props["--dim2"] === "rgba(247,249,252,0.52)",
    "深色 --dim2 必须翻成浅色半透明（权限说明可读），实际：" + dark.props["--dim2"]);

  const lp = hslaLightness(light.props["--panel2"]);
  const dp = hslaLightness(dark.props["--panel2"]);
  check(lp && dp, "--panel2 应该是 hsla() 半透明色");
  if (lp && dp) {
    check(lp.a === 0.82 && dp.a === 0.82, "--panel2 的透明度应与 --panel-2 一致（0.82）");
    check(dp.l < lp.l, "深色主题 --panel2 明度应比浅色主题低（跟着背景变深）");
  }

  // 深色主题下「权限说明」用的 --dim2 压在背景上必须仍然可读（WCAG 对比度 ≥ 4.5）
  const dimContrast = contrastOn(dark.props["--dim2"], dark.props["--bg"]);
  check(dimContrast >= 4.5,
    "深色主题下 --dim2 文字对比度只有 " + dimContrast.toFixed(2) + "，权限说明会看不清");
  const lightDimContrast = contrastOn(light.props["--dim2"], light.props["--bg"]);
  check(lightDimContrast >= 3, "浅色主题下 --dim2 文字对比度过低：" + lightDimContrast.toFixed(2));

  // 配置警告横幅（UI-03）：两种主题的文字对比度都要够
  const lightBannerContrast = contrastOn(light.props["--banner-fg"], light.props["--bg"]);
  const darkBannerContrast = contrastOn(dark.props["--banner-fg"], dark.props["--bg"]);
  check(lightBannerContrast >= 4.5,
    "浅色主题 #confBanner 文字对比度只有 " + lightBannerContrast.toFixed(2));
  check(darkBannerContrast >= 4.5,
    "深色主题 #confBanner 文字对比度只有 " + darkBannerContrast.toFixed(2));

  if (fails.length) {
    console.error("控制台主题测试失败：\n  " + fails.join("\n  "));
    process.exit(1);
  }
  console.log("控制台主题测试：全部通过");
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
