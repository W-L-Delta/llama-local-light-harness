// audit_console_2026_12_23.test.cjs —— 控制台前端审计行为回归：表单 / 推荐 / 信任轮询
//
// 用 node + vm + 最小 DOM stub 运行真实的控制台 classic 模块，覆盖：
//   FE-01 fillForm 切卡清空高级采样（空值回落 ""，doApply payload 不再带上一张卡的值）
//   FE-04 信任自定义限额/工具等级轮询不重建 DOM（焦点节点身份不变）
//   FE-05 promote-base 成功后表单与 promptModel 指向新 role
//   模型卡点击/键盘、新建卡信任、Engram/投影刷新、i18n 见 audit_console_render_2026_12_23.test.cjs
"use strict";

const {
  test, ok, flush, deferred, makeEnv, consoleSandbox, load,
  model, sampling, baseState, read, readUi, vm, mountToDoc, report,
} = require("../_audit_console_env.cjs");

(async () => {
  await test("FE-01 切卡后高级采样输入按新卡空串清零（无残留）", async () => {
    const env = makeEnv();
    const ma = model("a", {
      sampling: sampling({ seed: "42", n_predict: "512", mirostat: "2",
        xtc_probability: "0.4", xtc_threshold: "0.2", dry_base: "2.5", typical_p: "0.8" }),
    });
    const mb = model("b", { sampling: sampling({ seed: "5", mirostat: "1", n_predict: "-1" }) });
    const state = baseState({ a: ma, b: mb }, "a");
    const sandbox = consoleSandbox(env, { state });
    const ctx = load(sandbox, ["render-form.js"]);

    ctx.fillForm();
    const advIds = ["sSeed", "sTypical", "sNPredict", "sXtcP", "sXtcT", "sMirostat",
      "sMirostatTau", "sMirostatEta", "sDryBase", "sDryAllowed", "sDryLastN"];
    ok(env.get("sSeed").value === "42", "卡 A 的 seed 应回填: " + env.get("sSeed").value);
    ok(env.get("sNPredict").value === "512", "卡 A 的 n_predict 应回填");
    ok(env.get("sMirostat").value === "2", "卡 A 的 mirostat 应回填");

    // 模拟在 A 上改过值还没应用
    env.get("sSeed").value = "7";
    env.get("sTemp").value = "0.777";
    state.selected = "b";
    ctx.fillForm();
    ok(env.get("sTypical").value === "", "B 的 typical_p 为空串时应清空，实际: " + env.get("sTypical").value);
    ok(env.get("sXtcP").value === "", "B 的 xtc_probability 为空串时应清空");
    ok(env.get("sXtcT").value === "", "B 的 xtc_threshold 为空串时应清空");
    ok(env.get("sDryBase").value === "", "B 的 dry_base 为空串时应清空");
    ok(env.get("sDryAllowed").value === "", "B 的 dry_allowed_length 为空串时应清空");
    ok(env.get("sDryLastN").value === "", "B 的 dry_penalty_last_n 为空串时应清空");
    ok(env.get("sMirostatTau").value === "", "B 的 mirostat_tau 为空串时应清空");
    ok(env.get("sMirostatEta").value === "", "B 的 mirostat_eta 为空串时应清空");
    ok(env.get("sSeed").value === "5", "B 自己的 seed 应回填");
    ok(env.get("sMirostat").value === "1", "B 自己的 mirostat 应回填");
    ok(env.get("sNPredict").value === "-1", "B 自己的 n_predict 应回填");
    for (const id of advIds) {
      ok(env.get(id).value !== "42" && env.get(id).value !== "512" && env.get(id).value !== "2",
        "切卡后 " + id + " 仍残留 A 的值: " + env.get(id).value);
    }

    // 切回 A：恢复 A 自己的值（不残留 B 的）
    state.selected = "a";
    ctx.fillForm();
    ok(env.get("sSeed").value === "42", "切回 A 应恢复 A 的 seed");
    ok(env.get("sNPredict").value === "512", "切回 A 应恢复 A 的 n_predict");
    ok(env.get("sMirostat").value === "2", "切回 A 应恢复 A 的 mirostat");
  });

  await test("FE-01 切到全空高级采样的卡后 doApply payload 不含上一张卡的值", async () => {
    const env = makeEnv();
    const ma = model("a", {
      sampling: sampling({ seed: "42", n_predict: "512", mirostat: "2", xtc_probability: "0.4" }),
    });
    const mb = model("b", { sampling: sampling() });
    const state = baseState({ a: ma, b: mb }, "a");
    const calls = { api: [] };
    const sandbox = consoleSandbox(env, {
      state,
      api: async (url, opts) => {
        calls.api.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
        return { ok: true, message: "" };
      },
      refresh: async () => {},
      confirm: () => true,
      renderStatus: () => {},
      setApplyNote: () => {},
      clearApplyNoteAfterJob: () => {},
    });
    const ctx = load(sandbox, ["render-form.js", "actions-apply.js"]);
    ctx.fillForm();
    state.selected = "b";
    ctx.fillForm();
    await ctx.doApply();
    const applied = calls.api.find((c) => c.url === "/api/apply");
    ok(applied, "doApply 应调用 /api/apply");
    ok(applied.body.model === "b", "apply model 应为 b");
    ok(applied.body.seed === "", "payload.seed 应是 B 的空串，实际: " + applied.body.seed);
    ok(applied.body.n_predict === "", "payload.n_predict 应是 B 的空串，实际: " + applied.body.n_predict);
    ok(applied.body.mirostat === "", "payload.mirostat 应是 B 的空串，实际: " + applied.body.mirostat);
    ok(applied.body.xtc_probability === "", "payload.xtc_probability 应是 B 的空串");
    ok(applied.body.seed !== "42" && applied.body.seed !== "7", "A 的 seed 泄漏进了 B 的 payload");
  });

  // ================================================================ FE-04
  await test("FE-04 轮询不重建信任限额输入：焦点节点身份不变、值留在草稿", async () => {
    const env = makeEnv();
    const trustButtons = ["conservative", "standard", "lenient", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.trust = v;
      env.mount(env.get("trustPills"), b);
      return b;
    });
    const tierButtons = ["tier1", "tier2", "tier3", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.tier = v;
      env.mount(env.get("tierPills"), b);
      return b;
    });
    env.docQueries["#trustPills button"] = trustButtons;
    env.docQueries["#tierPills button"] = tierButtons;

    const ma = model("a", { trust: "standard", trust_limits: {}, tools_tier: "tier2", tools_custom: [] });
    const mb = model("b", { trust: "custom",
      trust_limits: { list_dir: 3, read_file: 2 }, tools_tier: "custom", tools_custom: ["read_file"] });
    const state = baseState({ a: ma, b: mb }, "a");
    const sandbox = consoleSandbox(env, {
      state,
      fetch: async () => ({ ok: true, json: async () => ({ level: "standard", label: "标准", reasons: [], tools_tier: "tier2" }) }),
    });
    const ctx = load(sandbox, ["trust.js"]);

    // 点「自定义」→ 建限额输入并聚焦第一个框，模拟输入
    await env.fire(trustButtons[3], "click");
    await flush();
    const box = env.get("trustLimits");
    const first = box.querySelector('input[data-limit="list_dir"]');
    ok(first, "点自定义后应生成限额输入");
    ok(box._builds === 1, "首次进入自定义应构建一次限额输入，实际: " + box._builds);
    env.doc.activeElement = first;
    first.value = "7";
    await env.fire(box, "input");
    const writeInput = box.querySelector('input[data-limit="write_file"]');
    ok(writeInput, "应生成 write_file 限额输入");
    writeInput.value = "9";
    await env.fire(box, "input");

    // 模拟 2.5s 轮询若干次
    for (let i = 0; i < 3; i += 1) {
      ctx.renderTrust();
      await flush();
    }
    ok(box.querySelector('input[data-limit="list_dir"]') === first, "轮询重建了 #trustLimits 的 DOM（焦点会丢）");
    ok(box._builds === 1, "轮询不应重建 #trustLimits，实际构建次数: " + box._builds);
    ok(env.doc.activeElement === first, "轮询后 activeElement 不应离开正在编辑的输入");
    ok(first.value === "7", "正在编辑的输入值被轮询覆盖: " + first.value);
    ok(writeInput.value === "9", "草稿里其它输入值应保留: " + writeInput.value);

    // 切卡到 trust=custom 的 B：角色变了，必须重建并显示 B 的限额
    state.selected = "b";
    ctx.renderTrust();
    await flush();
    ok(box._builds === 2, "切到另一张自定义卡应重建限额输入，实际: " + box._builds);
    ok(box.querySelector('input[data-limit="list_dir"]').value === "3", "B 的 list_dir 限额应为 3");
    ok(box.querySelector('input[data-limit="write_file"]').value === "4", "B 未写的工具应回落 STANDARD_LIMITS 默认值（write_file=4）");
  });

  await test("FE-04 轮询不重建工具等级复选框：勾选与焦点在轮询后保留", async () => {
    const env = makeEnv();
    const trustButtons = ["conservative", "standard", "lenient", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.trust = v;
      env.mount(env.get("trustPills"), b);
      return b;
    });
    const tierButtons = ["tier1", "tier2", "tier3", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.tier = v;
      env.mount(env.get("tierPills"), b);
      return b;
    });
    env.docQueries["#trustPills button"] = trustButtons;
    env.docQueries["#tierPills button"] = tierButtons;
    const ma = model("a", { trust: "standard", tools_tier: "tier2", tools_custom: [] });
    const mb = model("b", { trust: "standard", tools_tier: "custom", tools_custom: ["read_file"] });
    const state = baseState({ a: ma, b: mb }, "a");
    const sandbox = consoleSandbox(env, {
      state,
      fetch: async () => ({ ok: true, json: async () => ({ level: "standard", label: "标准", reasons: [], tools_tier: "tier2" }) }),
    });
    const ctx = load(sandbox, ["trust.js"]);

    await env.fire(tierButtons[3], "click");
    await flush();
    const box = env.get("tierTools");
    ok(box._builds === 1, "点「自定义」工具等级应构建一次复选框，实际: " + box._builds);
    let cbs = box.querySelectorAll("input[data-tier-tool]");
    ok(cbs.length === 3, "应生成 3 个工具复选框，实际: " + cbs.length);
    const first = cbs[0];
    env.doc.activeElement = first;
    first.checked = true;
    await env.fire(box, "change");

    for (let i = 0; i < 3; i += 1) {
      ctx.renderTrust();
      await flush();
    }
    cbs = box.querySelectorAll("input[data-tier-tool]");
    ok(cbs[0] === first, "轮询重建了 #tierTools 的 DOM（焦点/勾选会丢）");
    ok(box._builds === 1, "轮询不应重建 #tierTools，实际构建次数: " + box._builds);
    ok(env.doc.activeElement === first, "轮询后 activeElement 不应离开工具复选框");
    ok(first.checked === true, "刚勾选的工具在轮询后丢了: " + first.checked);

    // 切到 tools_tier=custom 的 B：角色变了要重建，并按 B 的 tools_custom 勾选
    state.selected = "b";
    ctx.renderTrust();
    await flush();
    ok(box._builds === 2, "切卡应重建工具复选框，实际: " + box._builds);
    cbs = box.querySelectorAll("input[data-tier-tool]");
    ok(cbs[0].checked === true && cbs[1].checked === false && cbs[2].checked === false,
      "B 的工具清单应只有 read_file 被勾选");
  });

  await test("FE-04 已保存为自定义的卡直接改限额：草稿建立，轮询不丢非焦点字段", async () => {
    const env = makeEnv();
    const trustButtons = ["conservative", "standard", "lenient", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.trust = v;
      env.mount(env.get("trustPills"), b);
      return b;
    });
    const tierButtons = ["tier1", "tier2", "tier3", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.tier = v;
      env.mount(env.get("tierPills"), b);
      return b;
    });
    env.docQueries["#trustPills button"] = trustButtons;
    env.docQueries["#tierPills button"] = tierButtons;
    const ma = model("a", { trust: "custom", trust_limits: { list_dir: 10, write_file: 4 }, tools_tier: "tier2" });
    const state = baseState({ a: ma }, "a");
    const sandbox = consoleSandbox(env, {
      state,
      fetch: async () => ({ ok: true, json: async () => ({ level: "standard", label: "标准", reasons: [], tools_tier: "tier2" }) }),
    });
    const ctx = load(sandbox, ["trust.js"]);
    ctx.renderTrust();
    await flush();
    const box = env.get("trustLimits");
    ok(box._builds === 1, "已保存 custom 卡首次渲染应构建限额输入一次");
    const dirInput = box.querySelector('input[data-limit="list_dir"]');
    const writeInput = box.querySelector('input[data-limit="write_file"]');
    env.doc.activeElement = dirInput;
    dirInput.value = "7";
    writeInput.value = "9";
    await env.fire(box, "input");

    // 焦点移到别处（例如 Tab 到下一个字段后）：再轮询，两个改过的值都必须留在草稿里
    env.doc.activeElement = env.get("trustAsk");
    ctx.renderTrust();
    await flush();
    ok(box.querySelector('input[data-limit="list_dir"]') === dirInput, "轮询重建了限额输入");
    ok(dirInput.value === "7", "已改的 list_dir 被轮询覆盖回服务端旧值: " + dirInput.value);
    ok(writeInput.value === "9", "已改的 write_file 被轮询覆盖回服务端旧值: " + writeInput.value);
    ok(box._builds === 1, "轮询不应重建 #trustLimits");
  });

  // ================================================================ FE-05
  await test("FE-05 promote-base 成功后 promptModel/表单指向新 role，自动保存不再写 base", async () => {
    const env = makeEnv();
    const baseModel = model("base", {
      sampling: sampling({ seed: "42" }), system_prompt: "old prompt", display_name: "Old Base",
    });
    const state = baseState({ base: baseModel }, "base");
    state.data.active = "base";
    let refreshCalls = 0;
    let fillCalls = 0;
    const fetches = [];
    const newModel = model("newmodel", {
      label: "New", alias: "base-alias", section: "newmodel",
      system_prompt: "new prompt", display_name: "New Card Name", builtin: false,
    });
    const sandbox = consoleSandbox(env, {
      state,
      refresh: async () => {
        refreshCalls += 1;
        state.data = Object.assign({}, state.data, {
          active: "newmodel",
          models: {
            base: model("base", { exists: false, empty: true, file: "", mmproj: "",
              system_prompt: "", display_name: "", alias: "" }),
            newmodel: newModel,
          },
        });
        state.data.active = "newmodel";
      },
      api: async (url) => {
        ok(url === "/api/models/promote-base", "意外 api 调用: " + url);
        return { ok: true, role: "newmodel", alias: "base-alias" };
      },
      fetch: async (url, opts) => {
        fetches.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
        return { ok: true, json: async () => ({ ok: true }) };
      },
      navigator: { clipboard: { writeText: async () => {} } },
      renderModels: () => { fillCalls += 0; },
      renderTrust: () => {},
      resetTrustDraft: () => {},
      refreshTips: () => {},
      setApplyNote: () => {},
      isFormDirty: () => false,
    });
    const ctx = load(sandbox, ["render-form.js", "actions-pool.js"]);
    ctx.fillForm();
    ok(ctx.promptModel && ctx.promptModel.role === "base", "初始 promptModel 应指向 base");

    const modelList = env.get("modelList");
    mountToDoc(env, modelList);
    const promote = env.make("button");
    promote.dataset.promote = "base";
    env.mount(modelList, promote);
    await env.fire(promote, "click");
    await flush();

    ok(refreshCalls === 1, "promote 成功后应 await refresh()");
    ok(state.selected === "newmodel", "state.selected 应切到新 role");
    ok(ctx.promptModel && ctx.promptModel.role === "newmodel", "promptModel 应指向新卡，实际: " + (ctx.promptModel && ctx.promptModel.role));
    ok(env.get("sModelName").value === "New Card Name", "表单显示名应重填为新卡: " + env.get("sModelName").value);
    ok(env.get("sModelPrompt").value === "new prompt", "表单提示词应重填为新卡: " + env.get("sModelPrompt").value);
    ok(env.get("sSeed").value === "", "表单采样应重填为新卡");

    // 后续自动保存（提示词/显示名）必须写到新 role，而不是已清空的 base
    await ctx.savePrompt(true);
    await ctx.saveName(true);
    const promptPost = fetches.find((f) => f.url === "/api/model-prompt");
    const namePost = fetches.find((f) => f.url === "/api/model-name");
    ok(promptPost && promptPost.body.role === "newmodel", "保存提示词应写 newmodel，实际: " + (promptPost && promptPost.body.role));
    ok(namePost && namePost.body.role === "newmodel", "保存显示名应写 newmodel，实际: " + (namePost && namePost.body.role));
  });

  await test("FE-14 控制台切语言：rerenderDynamic 重拉沙箱状态并安全重绘 trustAuto（仅元素存在时）", async () => {
    const env = makeEnv();
    env.doc.getElementById = (id) => env.get(id);
    const calls = { sandbox: 0, trustAuto: [], trust: 0 };
    const state = baseState({ a: model("a") }, "a");
    env.get("trustAuto"); env.get("sandboxStatus"); env.get("modelList");
    const sandbox = consoleSandbox(env, {
      state,
      I18N: {
        lang: "zh", register() {}, init() {},
        t: (s, p) => (p ? String(s).replace(/\{(\w+)\}/g, (m, k) => (k in p ? String(p[k]) : m)) : String(s)),
      },
      renderModels: () => {}, renderFormTextsFromState: () => {}, renderStatus: () => {},
      renderTrust: () => { calls.trust += 1; },
      refreshTips: () => {}, rerenderRecommendIfOpen: () => {}, renderLogs: () => {},
      loadSandbox: () => { calls.sandbox += 1; },
      renderTrustAuto: (role, m) => { calls.trustAuto.push([role, m && m.role]); },
      TLSelect: undefined,
    });
    load(sandbox, ["i18n.js"]);
    const listeners = env.doc._listeners["llama-langchange"] || [];
    ok(listeners.length === 1, "i18n.js 应注册 llama-langchange 监听");
    listeners[0]();
    ok(calls.trust === 1, "renderTrust 应被调用");
    ok(calls.sandbox === 1, "语言切换后应重拉/重绘沙箱状态: " + calls.sandbox);
    ok(calls.trustAuto.length === 1 && calls.trustAuto[0][0] === "a" && calls.trustAuto[0][1] === "a",
      "应重绘当前角色 trustAuto: " + JSON.stringify(calls.trustAuto));

    // 元素不存在 / state 未就绪：安全跳过，不抛错
    const env2 = makeEnv();
    env2.doc.getElementById = () => null;
    const calls2 = { sandbox: 0, trustAuto: 0 };
    const sandbox2 = consoleSandbox(env2, {
      state: null,
      I18N: { lang: "zh", register() {}, init() {}, t: (s) => s },
      renderTrust: () => {}, loadSandbox: () => { calls2.sandbox += 1; },
      renderTrustAuto: () => { calls2.trustAuto += 1; },
    });
    load(sandbox2, ["i18n.js"]);
    (env2.doc._listeners["llama-langchange"] || [])[0]();
    ok(calls2.sandbox === 0 && calls2.trustAuto === 0, "元素不存在时不调用沙箱/信任重绘");
  });

  // ================================================================ 询问策略独立于信任等级
  await test("信任：预设档也能改「询问」（下拉在自定义档外），只 POST ask 不动等级/限额", async () => {
    const env = makeEnv();
    const trustButtons = ["conservative", "standard", "lenient", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.trust = v;
      env.mount(env.get("trustPills"), b);
      return b;
    });
    const tierButtons = ["tier1", "tier2", "tier3", "custom"].map((v) => {
      const b = env.make("button");
      b.dataset.tier = v;
      env.mount(env.get("tierPills"), b);
      return b;
    });
    env.docQueries["#trustPills button"] = trustButtons;
    env.docQueries["#tierPills button"] = tierButtons;

    const ma = model("a", { trust: "standard", trust_ask: "kind", trust_limits: {},
      tools_level: "write", tools_tier: "tier2", tools_custom: [] });
    const state = baseState({ a: ma }, "a");
    const calls = [];
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    const sandbox = consoleSandbox(env, {
      state,
      api: async (url, opts) => {
        const body = opts && opts.body ? JSON.parse(opts.body) : null;
        calls.push({ url, body });
        if (url === "/api/trust") {
          await gate;
          if (body && body.trust) ma.trust = body.trust;
          if (body && body.trust && !body.ask) {
            ma.trust_ask = { conservative: "always", standard: "kind", lenient: "risk" }[body.trust];
          }
          if (body && body.ask) ma.trust_ask = body.ask;
        }
        return { ok: true };
      },
      refresh: async () => {},
      fetch: async () => ({ ok: true, json: async () => ({
        level: "standard", label: "标准", reasons: [], tools_tier: "tier2" }) }),
    });
    const ctx = load(sandbox, ["trust.js"]);
    ctx.renderTrust();
    await flush();
    const askEl = env.get("trustAsk");
    ok(askEl.value === "kind", "标准档应显示默认「同类问一次」: " + askEl.value);
    ok(env.get("trustCustom").style.display === "none", "预设档不显示自定义限额区");

    askEl.value = "risk";
    const firing = env.fire(askEl, "change");
    await flush();
    ctx.renderTrust();   // 模拟 2.5s 轮询在保存回包前到达
    await flush();
    ok(askEl.value === "risk", "保存中的轮询把预设档询问下拉弹回旧值: " + askEl.value);
    ok(env.get("trustCustom").style.display === "none", "预设档改 ask 不应露出自定义限额区");
    release();
    await firing;
    await flush(6);
    const post = calls.find((c) => c.url === "/api/trust");
    ok(!!post, "改预设档询问策略应 POST /api/trust");
    ok(post.body.model === "a" && post.body.ask === "risk",
      "只发 ask=risk: " + JSON.stringify(post.body));
    ok(!("trust" in post.body) && !("limits" in post.body),
      "只改 ask 不应重写等级/限额: " + JSON.stringify(post.body));
    ok(ma.trust_ask === "risk" && askEl.value === "risk", "保存完成后卡与下拉都应是 risk");

    // 切到保守档：只发 trust，可带/不带 ask？这里不带，由服务端回落该档默认 always
    await env.fire(trustButtons[0], "click");
    await flush(6);
    ctx.renderTrust();
    await flush();
    const lastPost = calls[calls.length - 1];
    ok(lastPost.body.trust === "conservative" && !("ask" in lastPost.body),
      "切预设档应只发 trust（由后端回到该档默认 ask）: " + JSON.stringify(lastPost.body));
    ok(askEl.value === "always", "切保守后询问下拉应回到「每次都问」: " + askEl.value);
    ok(env.get("trustCustom").style.display === "none", "保守档仍不显示自定义限额区");

    // 点自定义：限额区才出现；询问策略沿用当前值，修改仍走草稿 + 保存
    await env.fire(trustButtons[3], "click");
    await flush(6);
    ok(env.get("trustCustom").style.display === "flex", "自定义档应显示限额区");
    ok(askEl.value === "always", "进入自定义应先沿用当前询问策略: " + askEl.value);
  });

  report();
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
