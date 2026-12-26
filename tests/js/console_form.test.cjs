// console_form.test.cjs —— 控制台表单（render-form.js / i18n.js）运行时测试。
//
// 背景：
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
          draft_type: "mtp", draft_block_size: 0, draft_threads: "",
          draft_threads_batch: "", draft_n_max: "2", draft_n_min: "",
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
    el("sModelPrompt").value = "正在写的提示词";
    el("sModelName").value = "改过的名字";
    el("extraArgs").value = "--load-mode mmap";

    run(sandbox, "renderFormTextsFromState();");
    check(el("ngl").value === "99", "语言切换把 ngl 冲回服务端值了：" + el("ngl").value);
    check(el("ctx").value === "32768", "语言切换把 ctx 冲回服务端值了");
    check(el("sTemp").value === "1.5", "语言切换把采样参数冲掉了");
    check(el("sModelPrompt").value === "正在写的提示词", "语言切换把未保存的提示词冲掉了");
    check(el("sModelName").value === "改过的名字", "语言切换把未保存的显示名冲掉了");
    check(el("extraArgs").value === "--load-mode mmap", "语言切换把额外参数冲掉了");
    // 文案还是要按当前 state 重绘
    check(el("sectHint").textContent === "写入 [gpu] 段", "文案没有重绘：" + el("sectHint").textContent);
    check(el("faLbl").textContent === "开启", "开启/关闭文案没有重绘");
    check(!FORM_SRC.includes('id="webEnabled"') && !FORM_SRC.includes('$("#webEnabled")'),
      "联网开关已移除，表单不应再读写 webEnabled");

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
    check(alerts.length === 1 && /HTTP 500/.test(alerts[0]), "保存失败应弹错误提示");

    // 成功路径：state 更新 + 文案刷新
    sandbox.fetch = async () => ({ ok: true, json: async () => ({
      enabled: false, render: "off", site_api: false, search_fallback: false,
      jina: true, use_system_proxy: false, searxng: "", custom_api: "",
    }) });
    await run(sandbox, 'saveWeb({ render: "off" });');
    check(state.data.web.render === "off", "联网配置保存成功后没更新 state.data.web");
  }

  // ---- 联网开关已移除：revertWebFromState 只回填仍存在的后端配置 ----
  {
    const { sandbox, el } = makeFormSandbox();
    run(sandbox, "fillForm();");
    el("webRender").value = "always";
    run(sandbox, "revertWebFromState();");
    check(el("webRender").value === "auto", "revertWebFromState 应回填渲染器");
  }

  // ---- 草稿头（MTP / DSpark）：fillForm 填类型/n_max，文案随 DOM 当前类型立即更新 ----
  {
    const { sandbox, el, state } = makeFormSandbox();
    run(sandbox, "fillForm();");
    check(el("draftType").value === "mtp", "fillForm 应回填草稿头类型 mtp：" + el("draftType").value);
    check(el("draftNMax").value === "2", "MTP 默认 n_max 应为 2：" + el("draftNMax").value);
    check(el("draftTypeHint").textContent.includes("--spec-type draft-mtp"),
      "MTP 类型提示不对：" + el("draftTypeHint").textContent);

    // 切到 DSpark（未保存）：提示按 DOM 当前值立即变；未勾选且无文件时提示为空
    el("draftType").value = "dspark";
    el("mtp").checked = false;
    run(sandbox, "renderFormTextsFromState();");
    check(el("draftTypeHint").textContent.includes("--spec-type draft-dspark"),
      "DSpark 类型提示不对：" + el("draftTypeHint").textContent);
    check(el("mtpHint").textContent === "", "DSpark 未勾选且无文件时提示应为空：" + el("mtpHint").textContent);
    el("mtp").checked = true;
    run(sandbox, "renderFormTextsFromState();");
    check(el("mtpHint").textContent === "DSpark 需要选择草稿头文件",
      "DSpark 无文件提示不对：" + el("mtpHint").textContent);
    check(el("ngl").value === 33, "类型切换文案重绘不应改动 ngl");

    // 有文件但不存在 → 通用「草稿头文件不存在」
    state.data.models.base.mtp_model = "C:\\models\\nope.gguf";
    state.data.models.base.mtp_ok = false;
    run(sandbox, "renderFormTextsFromState();");
    check(el("mtpHint").textContent === "草稿头文件不存在",
      "缺失草稿头提示不对：" + el("mtpHint").textContent);
  }

  // ---- 草稿头：DSpark 卡（带文件 + block size）回填与通用提示 ----
  {
    const { sandbox, el, state } = makeFormSandbox();
    Object.assign(state.data.models.base, {
      draft_type: "dspark", draft_block_size: 5, draft_n_max: "5",
      mtp: true, mtp_model: "C:\\models\\Qwen3.5-0.8B-DSpark.gguf", mtp_ok: true,
      mtp_size: 1024 ** 3,
    });
    run(sandbox, "fillForm();");
    check(el("draftType").value === "dspark", "fillForm 应回填 draft_type=dspark");
    check(el("draftNMax").value === "5", "fillForm 应回填卡上的 draft_n_max：" + el("draftNMax").value);
    check(el("mtpHint").textContent === "草稿头文件：Qwen3.5-0.8B-DSpark.gguf",
      "草稿头文件提示不对：" + el("mtpHint").textContent);
    check(el("mtpVramHint").textContent.includes("草稿头文件额外占约 1.00 GB 显存/内存；草稿头开启时一键推荐计入"),
      "草稿头显存提示不对：" + el("mtpVramHint").textContent);
    check(el("draftTypeHint").textContent.includes("draft_n_max 按草稿头 block size"),
      "DSpark 类型提示不对：" + el("draftTypeHint").textContent);
    // 类型切换 / 文件名自动识别 / dirty 标记的行为见 tests/js/draft_head_ui.test.cjs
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
