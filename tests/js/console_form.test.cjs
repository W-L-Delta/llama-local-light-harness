// console_form.test.cjs —— 控制台表单（render-form.js / i18n.js）运行时测试。
//
// 背景（审计 2026-12-06 控制台 P2-5 / P2-6）：
//   5. 语言切换以前会调 fillForm()，按服务端状态重写全部输入，把操作者还没保存的
//      参数（ngl / ctx / 采样 / 提示词…）整份冲掉。现在只调 renderFormTextsFromState。
//   6. 保存失败（webRender / SearXNG / 自定义 API / 摘要…）以前只 alert，控件还停在
//      没写进去的新值上。现在统一从 state.data 回填该控件。
//
// 这两个文件是 classic script，这里用 vm + 最小 stub 把它们跑起来，直接调用
// fillForm / renderFormTextsFromState / revert* / saveWeb，验证控件值到底动没动。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const FORM_SRC = fs.readFileSync(
  path.join(__dirname, "..", "..", "panel", "assets", "ui", "render-form.js"), "utf8");
const I18N_SRC = fs.readFileSync(
  path.join(__dirname, "..", "..", "panel", "assets", "ui", "i18n.js"), "utf8");

// ---------------------------------------------------------------- 断言

const fails = [];
function check(cond, msg) {
  if (!cond) fails.push(msg);
}

// ---------------------------------------------------------------- 表单 stub

function makeFormSandbox() {
  const els = {};
  function el(key) {
    if (!els[key]) {
      els[key] = {
        id: key, value: "", checked: false, disabled: false, textContent: "", title: "",
        src: "", max: "", type: "text", dataset: {}, style: { setProperty() {} },
        addEventListener() {},
      };
    }
    return els[key];
  }
  function $(sel) {
    if (typeof sel !== "string") return null;
    if (sel.startsWith("#")) return el(sel.slice(1));
    return null;
  }
  const alerts = [];
  const lookCalls = [];
  const state = {
    selected: "base",
    data: {
      active: "base",
      settings: { threads: 8, flash_attn: true, vision: false },
      loaded: null,
      pool: {},
      chat: { summarize: true, sum_threshold: 0.75, sum_keep: 4 },
      web: { enabled: true, render: "auto", site_api: false, search_fallback: false,
        jina: true, use_system_proxy: false, searxng: "http://x", custom_api: "",
        engine: "bing", max_chars: 8000, engines: {} },
      sampling: {},
      models: {
        base: {
          role: "base", label: "Base", alias: "base-alias", section: "gpu",
          ngl: 33, ctx: 4096, parallel: 2, ctk: "q8_0", ctv: "q8_0",
          flash_attn: true, vision_ok: false, vision: false,
          mtp: false, mtp_model: "", mtp_ok: false, mtp_size: 0,
          sampling: { temp: "0.7", top_p: "0.9" }, max_tokens: 2048,
          system_prompt: "", display_name: "",
        },
      },
    },
  };

  const sandbox = {
    state,
    $,
    T: (s, vars) => String(s).replace(/\{(\w+)\}/g,
      (m, k) => (vars && vars[k] !== undefined) ? String(vars[k]) : m),
    esc: (s) => String(s === null || s === undefined ? "" : s),
    document: { activeElement: null },
    window: { TLSelect: { sync() {}, refreshAll() {} } },
    visionReasonText: () => "",
    currentAvatarUrl: () => "",
    refreshLook: (m) => lookCalls.push(m && m.role),
    alert: (msg) => alerts.push(msg),
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    setTimeout: (fn) => 0,
    clearTimeout() {},
    console,
  };
  vm.createContext(sandbox);
  vm.runInContext(FORM_SRC, sandbox, { filename: "render-form.js" });
  return { sandbox, el, alerts, lookCalls, state };
}

function run(sandbox, code) {
  return vm.runInContext(code, sandbox);
}

// ---------------------------------------------------------------- 场景

(async () => {
  // ---- P2-5：语言切换只重绘文案，控件里的「未保存编辑」不能被冲掉 ----
  {
    const { sandbox, el, state } = makeFormSandbox();
    // 先按服务端状态灌一遍，再模拟改了参数还没点应用
    run(sandbox, "fillForm();");
    el("ngl").value = "99";
    el("ctx").value = "32768";
    el("sTemp").value = "1.5";
    el("sModelPrompt").value = "用户正在写的提示词";
    el("sModelName").value = "用户改的名字";
    el("extraArgs").value = "--load-mode mmap";

    run(sandbox, "renderFormTextsFromState();");
    check(el("ngl").value === "99", "语言切换把 ngl 冲回服务端值了：" + el("ngl").value);
    check(el("ctx").value === "32768", "语言切换把 ctx 冲回服务端值了");
    check(el("sTemp").value === "1.5", "语言切换把采样参数冲掉了");
    check(el("sModelPrompt").value === "用户正在写的提示词", "语言切换把未保存的提示词冲掉了");
    check(el("sModelName").value === "用户改的名字", "语言切换把未保存的显示名冲掉了");
    check(el("extraArgs").value === "--load-mode mmap", "语言切换把额外参数冲掉了");
    // 文案还是要按当前 state 重绘
    check(el("sectHint").textContent === "写入 [gpu] 段", "文案没有重绘：" + el("sectHint").textContent);
    check(el("faLbl").textContent === "开启", "开启/关闭文案没有重绘");
    check(el("webLbl").textContent === "开启", "联网开关文案没有重绘");

    // 显式 fillForm 仍然要按服务端值回填（切模型卡 / 首次加载用）
    run(sandbox, "fillForm();");
    check(el("ngl").value === 33, "fillForm 应回填服务端 ngl");
    check(el("sModelPrompt").value === "", "fillForm 应回填服务端提示词");
    check(state.data.models.base.ngl === 33, "state 不应被表单改动");
  }

  // ---- P2-5：i18n 收到语言切换事件时不能调 fillForm ----
  {
    const calls = { fillForm: 0, texts: 0, refreshAll: 0 };
    const listeners = {};
    const win = {
      I18N: { register() {}, init() {}, t: (s) => s },
      UI_I18N_EN: {},
      UI_I18N_ADVICE: {},
      renderModels() {},
      fillForm() { calls.fillForm += 1; },
      renderFormTextsFromState() { calls.texts += 1; },
      renderStatus() {},
      renderTrust() {},
      refreshTips() {},
      renderLogs() {},
      TLSelect: { refreshAll() { calls.refreshAll += 1; } },
      console: { warn() {} },
    };
    const sandbox = {
      window: win,
      // 真实页面里 window 属性就是全局变量；这里补上 i18n.js 末尾那句用到的全局名
      I18N: win.I18N,
      UI_I18N_ADVICE: win.UI_I18N_ADVICE,
      document: {
        addEventListener(type, fn) { listeners[type] = fn; },
        getElementById() { return null; },
        dispatchEvent() {},
      },
      console,
    };
    vm.createContext(sandbox);
    vm.runInContext(I18N_SRC, sandbox, { filename: "i18n.js" });
    check(typeof listeners["llama-langchange"] === "function", "i18n.js 没监听语言切换事件");
    if (listeners["llama-langchange"]) listeners["llama-langchange"]();
    check(calls.fillForm === 0, "语言切换仍然调用了 fillForm()，会冲掉未保存参数");
    check(calls.texts === 1, "语言切换没有调用 renderFormTextsFromState()");
    check(calls.refreshAll === 1, "语言切换没有重建自绘下拉文案");
  }

  // ---- P2-6：摘要在保存失败时回填成服务端值 ----
  {
    const { sandbox, el, alerts, state } = makeFormSandbox();
    run(sandbox, "fillForm();");
    el("sumOn").checked = false;              // 刚点成关闭
    el("sumThreshold").value = "90";          // 刚改成 90
    sandbox.fetch = async () => ({ ok: false, json: async () => ({ error: "boom" }) });
    await run(sandbox, 'saveChatCfg({ summarize: false, sum_threshold: 0.9 });');
    check(el("sumOn").checked === true, "摘要开关保存失败后没回填");
    check(el("sumThreshold").value === 75, "摘要阈值保存失败后没回填：" + el("sumThreshold").value);
    check(el("sumOnLbl").textContent === "开启", "摘要文案没按服务端值刷新");
    check(alerts.length === 1 && /boom/.test(alerts[0]), "保存失败应弹错误提示");
  }

  // ---- P2-6：联网配置（渲染器 / SearXNG / 自定义 API）保存失败回填 ----
  {
    const { sandbox, el, alerts, state } = makeFormSandbox();
    run(sandbox, "fillForm();");
    el("webRender").value = "always";
    el("webSearxng").value = "http://new-searxng";
    el("webCustomApi").value = "https://api.example.com/?q={q}";
    el("webSiteApi").checked = true;
    sandbox.fetch = async () => ({ ok: false, json: async () => ({ error: "HTTP 500" }) });
    await run(sandbox, 'saveWeb({ render: "always" });');
    check(el("webRender").value === "auto", "渲染器保存失败后没回填：" + el("webRender").value);
    check(el("webSearxng").value === "http://x", "SearXNG 保存失败后没回填：" + el("webSearxng").value);
    check(el("webCustomApi").value === "", "自定义 API 保存失败后没回填");
    check(el("webSiteApi").checked === false, "站点接口保存失败后没回填");
    check(el("webLbl").textContent === "开启", "联网文案没按服务端值刷新");
    check(alerts.length === 1 && /HTTP 500/.test(alerts[0]), "保存失败应弹错误提示");

    // 成功路径：state 更新 + 文案刷新
    sandbox.fetch = async () => ({ ok: true, json: async () => ({
      enabled: false, render: "off", site_api: false, search_fallback: false,
      jina: true, use_system_proxy: false, searxng: "", custom_api: "",
    }) });
    await run(sandbox, 'saveWeb({ enabled: false });');
    check(state.data.web.enabled === false, "联网配置保存成功后没更新 state.data.web");
    check(el("webLbl").textContent === "关闭", "联网配置保存成功后文案没刷新");
  }

  // ---- P2-6：没有保存动作的 webEnabled 分支也要能按服务端值回填 ----
  {
    const { sandbox, el } = makeFormSandbox();
    run(sandbox, "fillForm();");
    el("webEnabled").checked = false;         // 点了关闭但保存失败
    run(sandbox, "revertWebFromState();");    // 失败分支调用的就是它
    check(el("webEnabled").checked === true, "revertWebFromState 应把联网开关回填成服务端值");
    check(el("webLbl").textContent === "开启", "回填后联网文案应按服务端值刷新");
  }

  // ---------------------------------------------------------------- 结果
  if (fails.length) {
    console.error("控制台表单测试失败：\n  " + fails.join("\n  "));
    process.exit(1);
  }
  console.log("控制台表单测试：全部通过");
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
