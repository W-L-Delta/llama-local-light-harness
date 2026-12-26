// 控制台场景：真 `/` 两栏布局、模块顺序、折叠默认值、MoE 字段搬移与自动保存。
import { captureScreenshot } from "./smoke-session.mjs";

export async function runConsoleRedesign(session, args) {
  const { cdp, sessionId, evaluate, waitFor, clientErrors } = session;
  // 真 / 控制台：两栏顺序、模块边界、折叠默认值、MoE 字段搬移、自动保存提示。
  // 默认 1500 宽；--width 1920 等可复现宽屏下开关网格从 3 列变 4 列导致的文字截断。
  const viewportWidth = Number(args.width) || 1500;
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: viewportWidth, height: 1000, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  if (!(await waitFor("typeof state !== 'undefined' && !!(state.data && state.data.models) && typeof fillForm === 'function' && !!document.getElementById('harnessGroup')", 30000))) {
    const diag = await evaluate(`JSON.stringify({ href: location.href, title: document.title, state: typeof state, data: !!(state.data), models: !!(state.data && state.data.models), fillForm: typeof fillForm, harness: !!document.getElementById("harnessGroup"), toast: (document.getElementById("toast") || {}).textContent || "" })`);
    throw new Error("控制台场景：页面没有就绪 " + diag + " errors=" + JSON.stringify(clientErrors.slice(0, 8)));
  }
  // --lang en 可检查英文界面下开关标签/flag 是否仍完整（默认 zh，不影响既有测试字串）。
  if (args.lang === "en") {
    await evaluate(`(async () => {
      if (window.I18N && window.I18N.setLang) {
        window.I18N.setLang("en", { persist: false });
        await new Promise((r) => setTimeout(r, 800));
      }
      return true;
    })()`);
  }
  const snap = await evaluate(`(() => {
    const box = (id) => {
      const el = document.getElementById(id);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { top: Math.round(r.top), left: Math.round(r.left), width: Math.round(r.width) };
    };
    const ids = ["modelsCard","statusGroup","permsGroup","lookCard","applyBar","paramsCard","filesCard","harnessGroup","diagGroup"];
    const order = ids.map((id) => ({ id, ...(box(id) || {}) }));
    const leftcol = box("modelsCard"), rightcol = box("paramsCard");
    const action = document.getElementById("applyBar");
    const harness = document.getElementById("harnessGroup");
    const summary = (id) => (document.getElementById(id) || {}).textContent || "";
    // 模拟非 MoE / MoE 两种能力，验证同一批节点被搬到正确位置，不复制 id。
    arrangeModelSpecificFields({ experts: 0 });
    const dense = {
      switchParent: document.getElementById("moeSwitchField").parentElement.id,
      numericParent: document.getElementById("moeNumericField").parentElement.id,
      advancedHidden: document.getElementById("advancedStartup").classList.contains("hidden"),
    };
    arrangeModelSpecificFields({ experts: 128 });
    const moe = {
      switchParent: document.getElementById("moeSwitchField").parentElement.id,
      numericParent: document.getElementById("moeNumericField").parentElement.id,
      advancedHidden: document.getElementById("advancedStartup").classList.contains("hidden"),
    };
    // 开关卡片文字必须完整显示（回归：「连续批... / --cont-batc...」曾被截断）：
    // 在 MoE 排列（7 个开关，含「专家全放内存」）下量每张卡与 label/flag 的 client/scroll 宽。
    const switchFieldsEl = document.getElementById("switchFields");
    const switchCells = Array.from(document.querySelectorAll("#switchFields .switch-cell")).map((el) => {
      const lbl = el.querySelector(".lbl");
      const k = el.querySelector(".k");
      const fits = (node) => !node || node.scrollWidth <= node.clientWidth + 1;
      const r = el.getBoundingClientRect();
      return {
        id: (el.querySelector("input") || {}).id || "",
        label: lbl ? lbl.textContent : "", flag: k ? k.textContent : "",
        width: Math.round(r.width), height: Math.round(r.height),
        lblFits: fits(lbl), kFits: fits(k),
        lblClient: lbl ? lbl.clientWidth : 0, lblScroll: lbl ? lbl.scrollWidth : 0,
        kClient: k ? k.clientWidth : 0, kScroll: k ? k.scrollWidth : 0,
        kDisplay: k ? getComputedStyle(k).display : "",
      };
    });
    const switchCols = getComputedStyle(switchFieldsEl).gridTemplateColumns.split(" ").filter(Boolean).length;
    const cur = state.data.models[state.selected] || {};
    arrangeModelSpecificFields(cur);
    const sw = document.querySelector("#paramSwitches .switch-grid");
    const fileRows = Array.from(document.querySelectorAll("#filesCard .file-item")).map((el) => el.id);
    const params = document.getElementById("paramsCard");
    const visibleInside = (sel, root) => Array.from(root.querySelectorAll(sel)).filter((el) => {
      const d = el.closest("details");
      return !d || d.open;
    }).length;
    return JSON.stringify({
      order, leftcol, rightcol,
      overflowX: document.documentElement.scrollWidth > window.innerWidth + 1,
      actionPosition: getComputedStyle(action).position,
      harnessOpen: harness.open,
      harnessSummary: summary("harnessSummary"),
      harnessNet: summary("harnessNet"), harnessRounds: summary("harnessRounds"),
      harnessSandbox: summary("harnessSandbox"),
      fileRows,
      visibleSwitches: visibleInside(".switch-cell", sw || params),
      visibleSamplerMain: visibleInside(".sampling-main input", params),
      dense, moe,
      switchCells, switchCols,
      selectedLabel: (document.getElementById("editModelName") || {}).textContent || "",
      primary: document.getElementById("btnApply").textContent.trim(),
      reg: document.getElementById("btnRecommend").textContent.trim(),
      thinkSaveBtn: !!document.getElementById("sThinkMaxSave"),
      thinkHint: (document.getElementById("thinkMaxHint") || {}).textContent || "",
      // 「询问」下拉必须在自定义档之外：标准档也要可见，自定义限额区才隐藏。
      trust: {
        level: (state.data.models[state.selected] || {}).trust || "",
        ask: (document.getElementById("trustAsk") || {}).value || "",
        askRowVisible: (() => {
          const r = document.getElementById("trustAskRow");
          if (!r) return false;
          const b = r.getBoundingClientRect();
          return b.width > 0 && b.height > 0;
        })(),
        customVisible: getComputedStyle(document.getElementById("trustCustom")).display !== "none",
      },
    });
  })()`);
  const behavior = JSON.parse(await evaluate(`(async () => {
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    // think_max_tok：拦截请求证明输入后自动 POST；不碰临时面板的配置。
    const realFetch = window.fetch;
    const calls = [];
    window.fetch = async (url, opts) => {
      if (String(url).includes("/api/model/request-params")) {
        calls.push(JSON.parse((opts && opts.body) || "{}"));
        return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      return realFetch(url, opts);
    };
    try {
      fillForm();
      const max = document.getElementById("sThinkMax");
      max.value = "321";
      max.dispatchEvent(new Event("input", { bubbles: true }));
      const dirtyWhileThinkAuto = isFormDirty();
      await sleep(1150);
      const autoHint = document.getElementById("thinkMaxHint").textContent;
      // 普通启动参数改动 → dirty；重新 fillForm 后恢复干净。
      fillForm();
      const ctx = document.getElementById("ctx");
      ctx.value = String((Number(ctx.value) || 0) + 1024);
      const dirtyAfterCtx = isFormDirty();
      const baselineReset = fillForm() === undefined && !isFormDirty();

      // 问号圈：点击固定显示完整说明，再点关闭。
      const dot = document.querySelector("#statusGroup .help-dot");
      dot.click();
      const tip = document.querySelector(".tip");
      const helpOpen = { expanded: dot.getAttribute("aria-expanded"), visible: !!(tip && !tip.hidden), text: tip ? tip.textContent : "" };
      dot.click();
      const helpClosed = { expanded: dot.getAttribute("aria-expanded"), hidden: !tip || tip.hidden };

      // 模型卡：去掉下方重复的别名行；上方「聊天显示名」走真实 /api/model-name，
      // 只改聊天页 display_name，卡面 label 不应变化。
      const base = state.data.models[state.selected];
      Object.assign(base, { empty: false, exists: true, label: "旧名字", display_name: "",
        file: base.file || "demo.gguf", size: base.size || 1024, bundle_size: base.bundle_size || 1024,
        weights_size: base.weights_size || 1024, ctx: base.ctx || 8192, ngl: base.ngl || 35 });
      renderModels();
      const beforeName = (document.querySelector(".model .m-name") || {}).textContent || "";
      const hadAliasRow = document.querySelectorAll(".model .m-alias").length;
      const oldPrompt = window.prompt;
      window.prompt = () => "新名字";
      try { document.querySelector(".model [data-rename]").click(); } finally { window.prompt = oldPrompt; }
      for (let i = 0; i < 25 && ((state.data.models[state.selected] || {}).display_name || "") !== "新名字"; i++) await sleep(100);
      // 临时 conf 没有真实模型文件：refresh 会把 empty 置回 true；重新标记 label 只为看刷新后的卡面。
      const refreshedBase = state.data.models[state.selected];
      refreshedBase.empty = false; refreshedBase.exists = true; refreshedBase.label = "旧名字";
      renderModels();
      const rename = { beforeName, afterName: (document.querySelector(".model .m-name") || {}).textContent || "",
        hadAliasRow, renameEntry: !!document.querySelector(".model [data-rename]"),
        copyEntry: !!document.querySelector(".model .m-copy"), serverName: state.data.models[state.selected].display_name || "",
        nameInput: (document.getElementById("sModelName") || {}).value || "" };

      // 预设档单独改「询问」：真实 select change → POST /api/trust（只带 model+ask）→
      // refresh 后卡上 trust_ask=risk、等级仍 standard；自定义限额区不出现。
      const trustRole = state.selected;
      const trustCalls = [];
      const wrappedFetch = window.fetch;
      window.fetch = async (url, opts) => {
        if (String(url) === "/api/trust") {
          trustCalls.push(JSON.parse((opts && opts.body) || "{}"));
        }
        return wrappedFetch(url, opts);
      };
      let trustAfter = null;
      try {
        const trustAsk = document.getElementById("trustAsk");
        trustAsk.value = "risk";
        trustAsk.dispatchEvent(new Event("input", { bubbles: true }));
        trustAsk.dispatchEvent(new Event("change", { bubbles: true }));
        for (let i = 0; i < 50; i++) {
          await sleep(100);
          const cur = state.data.models[state.selected] || {};
          if (cur.trust_ask === "risk") {
            trustAfter = {
              level: cur.trust, ask: cur.trust_ask, select: trustAsk.value,
              customVisible: getComputedStyle(document.getElementById("trustCustom")).display !== "none",
            };
            break;
          }
        }
      } finally {
        window.fetch = wrappedFetch;
      }
      const trustChange = { role: trustRole, calls: trustCalls, after: trustAfter };
      return JSON.stringify({ calls, dirtyWhileThinkAuto, autoHint, dirtyAfterCtx, baselineReset,
        help: { open: helpOpen, closed: helpClosed }, rename, trustChange });
    } finally {
      window.fetch = realFetch;
    }
  })()`));
  if (args.screenshot) await captureScreenshot(session, args.screenshot, { fullPage: true });
  const out = { ok: true, mode: "console-redesign", snapshot: JSON.parse(snap), behavior, errors: clientErrors.slice(0, 12) };
  console.log(JSON.stringify(out));
  return 0;
}
