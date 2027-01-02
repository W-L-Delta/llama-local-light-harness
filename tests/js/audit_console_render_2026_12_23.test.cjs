// audit_console_render_2026_12_23.test.cjs —— 控制台前端审计行为回归：模型卡 / 新建卡 / 按需刷新 / i18n
//
// 用 node + vm + 最小 DOM stub 运行真实的控制台 classic 模块，覆盖：
//   FE-07 .m-pool/.m-del 点击不穿透到切卡
//   FE-09 renderTrustAuto / 新建卡 syncTrust 的慢回包不串卡
//   FE-10 saveEngram / engramClear / btnAutoMmproj 成功后刷新视图，并按请求 role 回写
//   FE-12 模型卡 / 改名 / 复制 / 删除的 Enter/Space 键盘路径
//   FE-13 I18N.apply 支持 data-i18n-aria-label，且控制台英文词表真的有对应词条
"use strict";

const {
  test, ok, flush, deferred, makeEnv, consoleSandbox, load,
  model, sampling, baseState, read, readUi, vm, mountToDoc, report,
} = require("../_audit_console_env.cjs");

(async () => {
  // ================================================================ FE-07 / FE-12
  await test("FE-07 点 .m-pool 文本/.m-del 不穿透切卡；checkbox 与改名仍正常", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a"), b: model("b") }, "a");
    const calls = { fill: 0, render: 0, trust: 0, reset: 0, tips: 0, pool: [], del: 0, confirm: 0, prompt: 0, save: 0 };
    const sandbox = consoleSandbox(env, {
      state,
      isFormDirty: () => true,
      confirm: () => { calls.confirm += 1; return true; },
      fillForm: () => { calls.fill += 1; },
      renderModels: () => { calls.render += 1; },
      renderTrust: () => { calls.trust += 1; },
      resetTrustDraft: () => { calls.reset += 1; },
      refreshTips: () => { calls.tips += 1; },
      refresh: () => {},
      setApplyNote: () => {},
      doSaveSettings: async () => { calls.save += 1; return true; },
      fetch: async (url, opts) => {
        if (url === "/api/pool") calls.pool.push(JSON.parse(opts.body));
        return { ok: true, json: async () => ({ ok: true }) };
      },
    });
    sandbox.prompt = () => { calls.prompt += 1; return null; };
    sandbox.confirm = () => { calls.confirm += 1; return true; };
    const ctx = load(sandbox, ["actions-pool.js"]);
    mountToDoc(env, env.get("modelList"));

    const cardB = env.make("div", { className: "model" });
    cardB.dataset.role = "b";
    env.mount(env.get("modelList"), cardB);
    const poolLabel = env.make("label", { className: "m-pool" });
    env.mount(cardB, poolLabel);
    const poolText = env.make("span", { textContent: "常驻" });
    env.mount(poolLabel, poolText);
    const poolInput = env.make("input");
    poolInput.type = "checkbox";
    poolInput.dataset.pool = "b";
    poolInput.checked = true;
    env.mount(poolLabel, poolInput);
    const del = env.make("span", { className: "m-del" });
    del.dataset.del = "b";
    env.mount(cardB, del);
    const rename = env.make("span", { className: "m-rename" });
    rename.dataset.rename = "b";
    env.mount(cardB, rename);
    // 模拟 render-card.js 的 document 级删卡监听
    env.doc.addEventListener("click", (e) => {
      if (e.target.closest("[data-del]")) calls.del += 1;
    });

    // 1) 点「常驻」文字（label 内的 span）：不切卡、不弹 dirty 确认
    await env.fire(poolText, "click");
    ok(state.selected === "a", "点 .m-pool 文本切卡了: " + state.selected);
    ok(calls.fill === 0 && calls.confirm === 0, "点 .m-pool 文本触发了切卡/确认");
    ok(calls.pool.length === 0, "点文字本身不应直接触发池配置（由 label 原生激活转发给 input）");

    // 2) 点 checkbox 本体：走池配置，不切卡
    await env.fire(poolInput, "click");
    await flush();
    ok(state.selected === "a", "勾选常驻不应切卡");
    ok(calls.fill === 0 && calls.confirm === 0, "勾选常驻不应触发切卡/确认");
    ok(calls.pool.length === 1 && calls.pool[0].models.includes("b"), "勾选常驻应提交池配置，实际: " + JSON.stringify(calls.pool));

    // 3) 点删除 ×：不切卡/不丢表单，删卡监听仍收到事件（冒泡未被切断）
    await env.fire(del, "click");
    await flush();
    ok(state.selected === "a", "点删除 × 切卡了: " + state.selected);
    ok(calls.fill === 0 && calls.confirm === 0, "点删除 × 触发了切卡/dirty 确认");
    ok(calls.del === 1, "删卡 document 监听应收到 click，实际: " + calls.del);

    // 4) 改名入口仍正常（prompt 被调用；取消时不切卡）
    await env.fire(rename, "click");
    ok(calls.prompt === 1, "点改名应弹 prompt，实际: " + calls.prompt);
    ok(state.selected === "a" && calls.fill === 0, "改名不应切卡");

    // 5) 正常点卡片本体：dirty 确认后切卡
    await env.fire(cardB, "click");
    ok(calls.confirm >= 1, "点卡片本体有未保存修改时应确认");
    ok(calls.save === 1, "确认保存后再切换应调用保存设置，实际: " + calls.save);
    ok(state.selected === "b", "点卡片本体应切到 b");
    ok(calls.fill === 1 && calls.trust === 1 && calls.reset === 1, "切卡应重绘表单/权限");
  });

  await test("FE-12 模型卡/改名/复制/删除可用 Enter 与 Space 键盘触发，且不误切卡", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a"), b: model("b") }, "a");
    const calls = { fill: 0, confirm: 0, prompt: 0, del: 0, copied: [], renameRole: "" };
    const sandbox = consoleSandbox(env, {
      state,
      isFormDirty: () => false,
      confirm: () => { calls.confirm += 1; return true; },
      fillForm: () => { calls.fill += 1; },
      renderModels: () => {},
      renderTrust: () => {},
      resetTrustDraft: () => {},
      refreshTips: () => {},
      refresh: () => {},
      setApplyNote: () => {},
      fetch: async () => ({ ok: true, json: async () => ({ ok: true }) }),
    });
    sandbox.prompt = (msg) => { calls.prompt += 1; return null; };
    sandbox.navigator = { clipboard: { writeText: async (t) => { calls.copied.push(t); } } };
    const ctx = load(sandbox, ["actions-pool.js"]);
    mountToDoc(env, env.get("modelList"));

    const cardB = env.make("div", { className: "model" });
    cardB.dataset.role = "b";
    env.mount(env.get("modelList"), cardB);
    const rename = env.make("span", { className: "m-rename" });
    rename.dataset.rename = "b";
    env.mount(cardB, rename);
    const copy = env.make("span", { className: "m-copy" });
    copy.dataset.copy = "b-alias";
    env.mount(cardB, copy);
    const del = env.make("span", { className: "m-del" });
    del.dataset.del = "b";
    env.mount(cardB, del);
    env.doc.addEventListener("click", (e) => {
      if (e.target.closest("[data-del]")) calls.del += 1;
    });

    // 卡片本身：Enter 切卡
    let ev = await env.fire(cardB, "keydown", { key: "Enter" });
    await flush();
    ok(ev.defaultPrevented, "卡片 Enter 应 preventDefault");
    ok(state.selected === "b", "卡片 Enter 应切到 b，实际: " + state.selected);
    ok(calls.fill === 1, "卡片 Enter 应触发 fillForm");

    // 卡片本身：Space 切回 a
    const cardA = env.make("div", { className: "model" });
    cardA.dataset.role = "a";
    env.mount(env.get("modelList"), cardA);
    ev = await env.fire(cardA, "keydown", { key: " " });
    await flush();
    ok(ev.defaultPrevented, "卡片 Space 应 preventDefault（避免页面滚动）");
    ok(state.selected === "a", "卡片 Space 应切到 a，实际: " + state.selected);

    // .m-rename Enter → 走 click 委托弹 prompt，不切卡
    const fillBefore = calls.fill;
    ev = await env.fire(rename, "keydown", { key: "Enter" });
    await flush();
    ok(ev.defaultPrevented, "改名 Enter 应 preventDefault");
    ok(calls.prompt === 1, ".m-rename Enter 应触发改名 prompt，实际: " + calls.prompt);
    ok(state.selected === "a" && calls.fill === fillBefore, ".m-rename Enter 不应切卡");

    // .m-copy Space → 复制模型 ID，不切卡
    ev = await env.fire(copy, "keydown", { key: " " });
    await flush();
    ok(ev.defaultPrevented, "复制 Space 应 preventDefault");
    ok(calls.copied.includes("b-alias"), ".m-copy Space 应复制模型 ID，实际: " + JSON.stringify(calls.copied));
    ok(state.selected === "a" && calls.fill === fillBefore, ".m-copy Space 不应切卡");

    // .m-del Enter → document 级删除监听收到；不切卡/不弹 dirty 确认
    ev = await env.fire(del, "keydown", { key: "Enter" });
    await flush();
    ok(ev.defaultPrevented, "删除 Enter 应 preventDefault");
    ok(calls.del === 1, ".m-del Enter 应触发删卡监听，实际: " + calls.del);
    ok(state.selected === "a" && calls.fill === fillBefore && calls.confirm === 0,
      ".m-del Enter 不应切卡或弹 dirty 确认");

    // 非 Enter/Space 键不拦截
    ev = await env.fire(cardB, "keydown", { key: "Tab" });
    ok(!ev.defaultPrevented, "Tab 不应被键盘处理拦截");
  });

  // ================================================================ FE-09
  await test("FE-09 renderTrustAuto 慢回包晚到不覆盖新角色的自动判定", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a"), b: model("b") }, "a");
    const pend = { a: deferred(), b: deferred() };
    const sandbox = consoleSandbox(env, {
      state,
      fetch: async (url) => {
        if (url.indexOf("model=a") >= 0) return pend.a.promise;
        if (url.indexOf("model=b") >= 0) return pend.b.promise;
        return { ok: true, json: async () => ({}) };
      },
    });
    const ctx = load(sandbox, ["trust.js"]);
    const auto = env.get("trustAuto");
    const pA = ctx.renderTrustAuto("a", state.data.models.a);
    state.selected = "b";
    const pB = ctx.renderTrustAuto("b", state.data.models.b);
    pend.b.resolve({ ok: true, json: async () => ({ level: "t3", label: "T3 熟练", reasons: ["r-b"] }) });
    await pB;
    await flush();
    const afterB = auto.title;
    ok(afterB.indexOf("T3 熟练") >= 0, "B 的自动判定应显示 T3 熟练: " + afterB);
    pend.a.resolve({ ok: true, json: async () => ({ level: "t1", label: "T1 谨慎", reasons: ["r-a"] }) });
    await pA;
    await flush();
    ok(auto.title === afterB, "A 的慢回包覆盖了 B 的自动判定: " + auto.title);
    ok(auto.title.indexOf("T3 熟练") >= 0 && auto.title.indexOf("T1 谨慎") < 0,
      "A 的旧判定文字不应出现");
  });

  await test("FE-09 新建卡 syncTrust 慢回包不覆盖后来文件对应的建议", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a") }, "a");
    const pend = { a: deferred(), b: deferred() };
    const suggestCalls = [];
    const sandbox = consoleSandbox(env, {
      state,
      T: (s, vars) => String(s).replace(/\{(\w+)\}/g,
        (m, k) => (vars && vars[k] !== undefined) ? String(vars[k]) : m),
      esc: (s) => String(s == null ? "" : s),
      TRUST_META: { t1: { label: "T1 谨慎", desc: "d" }, t2: { label: "T2 基础", desc: "d" },
        t3: { label: "T3 熟练", desc: "d" }, t4: { label: "T4 充裕", desc: "d" },
        custom: { label: "自定义", desc: "d" } },
      TRUST_RANK: { t1: 0, t2: 1, t3: 2, t4: 3, custom: 4 },
      fetch: async (url) => {
        if (url === "/api/models/scan") return { ok: true, json: async () => ({ files: [] }) };
        if (url.indexOf("/api/trust/suggest?file=") >= 0) {
          suggestCalls.push(url);
          if (url.indexOf("A.gguf") >= 0) return pend.a.promise;
          if (url.indexOf("B.gguf") >= 0) return pend.b.promise;
        }
        return { ok: true, json: async () => ({}) };
      },
    });
    const ctx = load(sandbox, ["render-card-trust.js", "render-card.js"]);
    // 预置文件选择（真实页面由 <select> 的默认项给出）
    env.get("nmPath").value = "A.gguf";
    env.get("nmFile").value = "A.gguf";
    await ctx.newModelCard();
    await flush(2);
    ok(suggestCalls.some((u) => u.indexOf("A.gguf") >= 0), "初始应为 A.gguf 请求自动判定，实际: " + JSON.stringify(suggestCalls));

    // 改成 B.gguf，触发 change → syncTrust(B)；B 先回包
    env.get("nmPath").value = "B.gguf";
    env.get("nmFile").value = "B.gguf";
    await env.fire(env.get("nmPath"), "change");
    pend.b.resolve({ ok: true, json: async () => ({ level: "t3", label: "T3 熟练", reasons: ["b"],
      tools_tier: "tier3", max_rounds: 50 }) });
    await flush(4);
    ok(env.get("nmTrust").value === "t3", "B 的回包应先设置信任等级为 t3，实际: " + env.get("nmTrust").value);
    ok(env.get("nmTrustAuto").title.indexOf("T3 熟练") >= 0, "B 的自动判定应显示 T3 熟练");
    ok(env.get("nmToolTier").value === "tier3", "B 的建议档位应设为 tier3");

    // A 的慢回包此时才到：不能覆盖 B
    pend.a.resolve({ ok: true, json: async () => ({ level: "t1", label: "T1 谨慎", reasons: ["a"],
      tools_tier: "tier1", max_rounds: 12 }) });
    await flush(4);
    ok(env.get("nmTrust").value === "t3", "A 的慢回包覆盖了 B 的信任等级: " + env.get("nmTrust").value);
    ok(env.get("nmTrustAuto").title.indexOf("T3 熟练") >= 0 && env.get("nmTrustAuto").title.indexOf("T1 谨慎") < 0,
      "A 的慢回包覆盖了 B 的自动判定文字: " + env.get("nmTrustAuto").title);
    ok(env.get("nmToolTier").value === "tier3", "A 的慢回包覆盖了 B 的建议档位: " + env.get("nmToolTier").value);
  });

  // ================================================================ FE-10
  await test("FE-10 btnAutoMmproj 成功后同步 #mmprojFile/#visionHint 并启用视觉", async () => {
    const env = makeEnv();
    const ma = model("a", { vision_ok: false, vision: false, mmproj: "", mmproj_size: 0 });
    const state = baseState({ a: ma }, "a");
    let refreshCalls = 0;
    let updated = false;
    const sandbox = consoleSandbox(env, {
      state,
      refresh: async () => {
        refreshCalls += 1;
        if (!updated) {
          updated = true;
          state.data.models.a = model("a", { vision_ok: true, vision: true, mmproj: "models/mmproj-a.gguf", mmproj_size: 100 });
        }
      },
      fetch: async (url) => {
        if (url === "/api/model-auto-mmproj") {
          return { ok: true, json: async () => ({ ok: true, mmproj: "models/mmproj-a.gguf" }) };
        }
        return { ok: true, json: async () => ({}) };
      },
      renderTrust: () => {},
      refreshTips: () => {},
      setApplyNote: () => {},
    });
    const ctx = load(sandbox, ["render-form.js", "actions.js"]);
    ctx.fillForm();
    ok(ctx.promptModel && ctx.promptModel.role === "a", "fillForm 后 promptModel 应指向 a");
    ok(env.get("mmprojFile").value === "", "初始投影输入为空");
    env.get("visionHint").textContent = "OLD";
    await env.fire(env.get("btnAutoMmproj"), "click");
    await flush();
    ok(refreshCalls === 1, "自动配对后应 refresh()");
    ok(env.get("mmprojFile").value === "models/mmproj-a.gguf", "#mmprojFile 未刷新: " + env.get("mmprojFile").value);
    ok(env.get("visionHint").textContent === "可用", "#visionHint 未刷新: " + env.get("visionHint").textContent);
    ok(env.get("visionHint").title === "投影文件：models/mmproj-a.gguf", "#visionHint.title 未刷新: " + env.get("visionHint").title);
    ok(env.get("vision").disabled === false, "找到投影后视觉开关应解除禁用");
  });

  await test("FE-10 saveEngram/engramClear 成功后刷新 #engramStatus（不串卡）", async () => {
    const env = makeEnv();
    const ma = model("a", { engram_mode: "ssd", engram_path_cfg: "models/e-old.gguf",
      engram_present: true, engram_external: true, engram_embedded: false,
      engram_path: "models/e-old.gguf", engram_size: 100 * 1024 * 1024, engram_quant: "Q8_0" });
    const mb = model("b", { engram_mode: "", engram_path_cfg: "" });
    const state = baseState({ a: ma, b: mb }, "a");
    const calls = { refresh: 0, posts: [] };
    const sandbox = consoleSandbox(env, {
      state,
      refresh: async () => {
        calls.refresh += 1;
        // 模拟 /api/state 重新计算 engram_*：保存后外置表生效
        state.data.models.a = model("a", {
          engram_mode: "ssd", engram_path_cfg: "models/e-new.gguf",
          engram_present: true, engram_external: true, engram_embedded: false,
          engram_path: "models/e-new.gguf", engram_size: 200 * 1024 * 1024, engram_quant: "Q8_0",
        });
      },
      fetch: async (url, opts) => {
        if (url === "/api/model/engram") {
          const body = JSON.parse(opts.body);
          calls.posts.push(body);
          return { ok: true, json: async () => ({ ok: true, role: body.model,
            engram_mode: body.mode, engram_path: body.path }) };
        }
        return { ok: true, json: async () => ({}) };
      },
      renderTrust: () => {},
      refreshTips: () => {},
      setApplyNote: () => {},
    });
    const ctx = load(sandbox, ["render-form.js", "actions.js"]);
    ctx.fillForm();
    env.get("engramMode").value = "ssd";
    env.get("engramPath").value = "models/e-new.gguf";
    env.get("engramStatus").textContent = "OLD-STATUS";
    await ctx.saveEngram("models/e-new.gguf");
    await flush();
    ok(calls.posts.length === 1 && calls.posts[0].model === "a", "保存 Engram 应写请求开始时的 role=a");
    ok(calls.refresh === 1, "保存 Engram 成功后应重新拉状态");
    ok(env.get("engramStatus").textContent.indexOf("外置") >= 0
      && env.get("engramStatus").textContent.indexOf("Q8_0") >= 0,
      "#engramStatus 未刷新为新状态: " + env.get("engramStatus").textContent);
    ok(ctx.promptModel && ctx.promptModel.role === "a", "保存后 promptModel 应保持当前 role");

    // 清空外置表
    calls.refresh = 0;
    state.data.models.a = model("a", {
      engram_mode: "ssd", engram_path_cfg: "models/e-new.gguf",
      engram_present: true, engram_external: true, engram_embedded: false,
      engram_path: "models/e-new.gguf", engram_size: 200 * 1024 * 1024, engram_quant: "Q8_0",
    });
    ctx.fillForm();
    const sandbox2 = sandbox;
    const oldFetch = sandbox2.fetch;
    sandbox2.fetch = async (url, opts) => {
      if (url === "/api/model/engram") {
        const body = JSON.parse(opts.body);
        calls.posts.push(body);
        return { ok: true, json: async () => ({ ok: true, role: body.model,
          engram_mode: body.mode, engram_path: body.path }) };
      }
      return { ok: true, json: async () => ({}) };
    };
    sandbox2.refresh = async () => {
      calls.refresh += 1;
      state.data.models.a = model("a", { engram_mode: "ssd", engram_path_cfg: "",
        engram_present: false, engram_external: false, engram_embedded: false,
        engram_path: "", engram_size: 0, engram_quant: "" });
    };
    await env.fire(env.get("engramClear"), "click");
    await flush();
    const clearPost = calls.posts[calls.posts.length - 1];
    ok(clearPost && clearPost.path === "", "清空外置表应 POST path=\"\"，实际: " + JSON.stringify(clearPost));
    ok(env.get("engramPath").value === "", "清空后输入应为空");
    ok(env.get("engramStatus").textContent.indexOf("未检测到 Engram 表") >= 0,
      "清空后 #engramStatus 未刷新: " + env.get("engramStatus").textContent);
    sandbox2.fetch = oldFetch;
  });

  await test("FE-10 切卡后返回的 Engram 回包不写到新卡、不重绘新卡状态", async () => {
    const env = makeEnv();
    const ma = model("a");
    const mb = model("b");
    const state = baseState({ a: ma, b: mb }, "a");
    const calls = { posts: [], refresh: 0 };
    const sandbox = consoleSandbox(env, {
      state,
      refresh: async () => {
        calls.refresh += 1;
        state.data = Object.assign({}, state.data, {
          models: {
            a: model("a", { engram_mode: "ssd", engram_path_cfg: "models/e-a.gguf",
              engram_present: true, engram_external: true }),
            b: model("b", { engram_mode: "", engram_path_cfg: "" }),
          },
        });
      },
      fetch: async (url, opts) => {
        if (url === "/api/model/engram") {
          const body = JSON.parse(opts.body);
          calls.posts.push(body);
          // 请求在飞时切到 B：真实页面里 state.data 也会被轮询替换
          state.selected = "b";
          state.data.models.b = model("b", { engram_mode: "", engram_path_cfg: "" });
          env.get("engramStatus").textContent = "B-STATUS";
          return { ok: true, json: async () => ({ ok: true, role: "a", engram_mode: "ssd", engram_path: "models/e-a.gguf" }) };
        }
        return { ok: true, json: async () => ({}) };
      },
      renderTrust: () => {},
      refreshTips: () => {},
      setApplyNote: () => {},
    });
    const ctx = load(sandbox, ["render-form.js", "actions.js"]);
    ctx.fillForm();
    env.get("engramMode").value = "ssd";
    env.get("engramPath").value = "models/e-a.gguf";
    await ctx.saveEngram("models/e-a.gguf");
    await flush();
    ok(calls.posts.length === 1 && calls.posts[0].model === "a", "应写请求开始时的 role=a");
    ok(calls.refresh === 1, "成功后应 refresh 一次");
    ok(state.data.models.b.engram_mode === "", "A 的 Engram 回包污染了 B 的 mode: " + state.data.models.b.engram_mode);
    ok(state.data.models.b.engram_path_cfg === "", "A 的 Engram 回包污染了 B 的 path");
    ok(env.get("engramStatus").textContent === "B-STATUS", "旧卡回包重绘了当前 B 卡的状态: " + env.get("engramStatus").textContent);
  });

  // ================================================================ FE-13
  await test("FE-13 I18N.apply 支持 data-i18n-aria-label（动态节点不覆盖；真实词表有译文）", async () => {
    const attrs = [];
    function el(a, cls) {
      const classes = new Set(cls || []);
      const obj = {
        _attrs: a,
        textContent: a["data-i18n"] || "",
        disabled: false,
        classList: { contains: (c) => classes.has(c) },
        hasAttribute: (n) => Object.prototype.hasOwnProperty.call(a, n),
        getAttribute: (n) => (Object.prototype.hasOwnProperty.call(a, n) ? a[n] : null),
        setAttribute(n, v) { a[n] = String(v); if (n === "aria-label") obj.ariaLabel = String(v); },
        ariaLabel: a["aria-label"] || "",
      };
      attrs.push(obj);
      return obj;
    }
    const ariaEl = el({ "data-i18n-aria-label": "说明", "aria-label": "说明" });
    const ariaDynamic = el({ "data-i18n-aria-label": "说明", "data-i18n-dynamic": "1", "aria-label": "说明" }, []);
    const staticText = el({ "data-i18n": "工具与信任" });
    const store = {};
    const documentStub = {
      addEventListener() {},
      dispatchEvent() {},
      documentElement: { lang: "" },
      body: {},
      querySelectorAll(sel) {
        const m = String(sel).match(/^\[([\w-]+)\]$/);
        if (!m) return [];
        return attrs.filter((e) => Object.prototype.hasOwnProperty.call(e._attrs, m[1]));
      },
    };
    const sandbox = {};
    sandbox.window = sandbox;
    Object.assign(sandbox, {
      document: documentStub,
      localStorage: {
        getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
        setItem: (k, v) => { store[k] = String(v); },
      },
      addEventListener() {},
      Headers: function () { this.set = () => {}; },
      URL,
      CustomEvent: function () {},
      console,
    });
    vm.createContext(sandbox);
    vm.runInContext(read("web/assets/i18n.js"), sandbox, { filename: "web/assets/i18n.js" });
    // 用真实控制台词表注册（i18n-en.js 是纯数据文件，挂到 window.UI_I18N_EN）
    vm.runInContext(readUi("i18n-en.js"), sandbox, { filename: "panel/assets/ui/i18n-en.js" });
    vm.runInContext(readUi("i18n-en-console.js"), sandbox, { filename: "panel/assets/ui/i18n-en-console.js" });
    sandbox.I18N.register(sandbox.UI_I18N_EN);
    sandbox.I18N.register(sandbox.UI_I18N_EN_CONSOLE);

    sandbox.I18N.setLang("en", { persist: false });
    ok(ariaEl.getAttribute("aria-label") === "Help", "英文下 aria-label 应译为 Help，实际: " + ariaEl.getAttribute("aria-label"));
    ok(ariaDynamic.getAttribute("aria-label") === "说明", "data-i18n-dynamic 节点不应被 apply 覆盖");
    ok(staticText.textContent === "Tools and trust", "静态文本仍应翻译");
    ok(sandbox.I18N.t("0 = 关闭") === "0 = off", "mirostat 选项缺英文");
    ok(sandbox.I18N.t("空=随机") === "Empty = random", "seed placeholder 缺英文");
    ok(sandbox.I18N.t("-1=不限") === "-1 = unlimited", "n_predict placeholder 缺英文");
    ok(sandbox.I18N.t("0=不限") === "0 = unlimited", "sThinkMax placeholder 缺英文");
    const title = "思考长度上限（token）：0 = 不限；启动参数 --reasoning-budget，改完需应用并重启";
    ok(sandbox.I18N.t(title).indexOf("Thinking token limit") === 0, "sThinkMax title 缺英文");
    sandbox.I18N.setLang("zh", { persist: false });
    ok(ariaEl.getAttribute("aria-label") === "说明", "切回中文应恢复 aria-label=说明");
  });
  // ================================================================ §6 newModelCard 对话框 + Esc
  await test("§6 新建模型卡：dialog 语义，Esc 关闭并撤掉 document 监听（非 Esc 不关）", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a") }, "a");
    let mask = null;
    let removed = false;
    env.doc.body.appendChild = (el) => {
      el.parentNode = env.doc.body; el.parentElement = env.doc.body;
      mask = el;
    };
    env.doc.removeEventListener = (type, fn) => {
      env.doc._listeners[type] = (env.doc._listeners[type] || []).filter((f) => f !== fn);
    };
    const sandbox = consoleSandbox(env, {
      state,
      T: (s, vars) => String(s).replace(/\{(\w+)\}/g,
        (m, k) => (vars && vars[k] !== undefined) ? String(vars[k]) : m),
      esc: (s) => String(s == null ? "" : s),
      TRUST_META: { t1: { label: "T1 谨慎", desc: "d" }, t2: { label: "T2 基础", desc: "d" },
        t3: { label: "T3 熟练", desc: "d" }, t4: { label: "T4 充裕", desc: "d" },
        custom: { label: "自定义", desc: "d" } },
      TRUST_RANK: { t1: 0, t2: 1, t3: 2, t4: 3, custom: 4 },
      fetch: async () => ({ ok: true, json: async () => ({ files: [] }) }),
    });
    const ctx = load(sandbox, ["render-card-trust.js", "render-card.js"]);
    await ctx.newModelCard();
    await flush(2);
    ok(!!mask, "newModelCard 应把弹窗 append 到 body");
    ok(mask.getAttribute("role") === "dialog", "弹窗应有 role=dialog");
    ok(mask.getAttribute("aria-modal") === "true", "弹窗应有 aria-modal=true");
    ok(mask.getAttribute("aria-labelledby") === "nmTitle", "弹窗应由标题 nmTitle 命名");
    ok(mask.innerHTML.indexOf('id="nmTitle"') >= 0, "标题应有 id=nmTitle");
    mask.remove = () => { removed = true; };
    const listeners = env.doc._listeners.keydown || [];
    ok(listeners.length >= 1, "应挂 document keydown 监听（Esc）");
    const onKey = listeners[listeners.length - 1];
    let prevented = false;
    onKey({ key: "Enter", isComposing: false, keyCode: 13, preventDefault() { prevented = true; } });
    ok(!prevented && !removed, "非 Esc 不能关闭弹窗");
    onKey({ key: "Escape", isComposing: false, keyCode: 27, preventDefault() { prevented = true; } });
    ok(prevented, "Esc 应 preventDefault 并关闭");
    ok(removed, "Esc 应关闭（移除）弹窗");
    ok(!(env.doc._listeners.keydown || []).includes(onKey), "关闭后应撤掉 document keydown 监听");
  });

  report();
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
