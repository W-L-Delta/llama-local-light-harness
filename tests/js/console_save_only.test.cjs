// console_save_only.test.cjs —— 控制台「保存设置」（只写配置、不重启）的行为回归
"use strict";

const {
  test, ok, makeEnv, consoleSandbox, load, model, baseState, report,
} = require("../_audit_console_env.cjs");

(async () => {
  await test("保存设置只发 save_only，不触发重启提示，成功返回 true 并提示待重启", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a", { ctx_train: 131072 }) }, "a");
    const calls = { api: [], notes: [] };
    const sandbox = consoleSandbox(env, {
      state,
      api: async (url, opts) => {
        calls.api.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
        return { ok: true };
      },
      refresh: async () => {},
      fillForm: () => {},
      setApplyNote: (v) => { calls.notes.push(v); },
      confirm: () => { throw new Error("常规保存选项不应弹确认框"); },
      renderStatus: () => {},
    });
    const ctx = load(sandbox, ["render-form.js", "actions-apply.js"]);
    ctx.fillForm();
    env.get("ngl").value = "40";
    const ret = await ctx.doSaveSettings();
    ok(ret === true, "保存成功应返回 true 供切卡流程判断");
    ok(calls.api.length === 1, "应只发一次 /api/apply");
    ok(calls.api[0].url === "/api/apply", "应走 /api/apply");
    ok(calls.api[0].body.save_only === true, "应带 save_only=true");
    ok(!calls.api[0].body.force, "普通保存不应强制覆盖");
    ok(calls.notes.indexOf("saved") >= 0, "成功后应设置 saved 提示");
  });

  await test("上下文超原生时保存设置也要确认；取消则不写配置", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a", { ctx_train: 131072 }) }, "a");
    const calls = { api: [], confirms: [] };
    const sandbox = consoleSandbox(env, {
      state,
      api: async (url, opts) => { calls.api.push(url); return { ok: true }; },
      refresh: async () => {},
      fillForm: () => {},
      confirm: (msg) => { calls.confirms.push(String(msg)); return false; },
      renderStatus: () => {},
    });
    const ctx = load(sandbox, ["render-form.js", "actions-apply.js"]);
    ctx.fillForm();
    env.get("ctx").value = "200000";
    const ret = await ctx.doSaveSettings();
    ok(!ret, "取消确认应返回 false");
    ok(calls.api.length === 0, "取消后不能写配置");
    ok(calls.confirms.length === 1, "应只弹一次确认");
    ok(calls.confirms[0].indexOf("超过模型原生上下文") >= 0, "确认框应带超限风险");
    ok(calls.confirms[0].indexOf("仍要保存这些设置吗") >= 0, "应明确询问是否保存");
  });

  await test("保存并重启仍走原路径且 payload 不带 save_only", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a", { ctx_train: 131072 }) }, "a");
    const calls = { api: [], confirms: [] };
    const sandbox = consoleSandbox(env, {
      state,
      api: async (url, opts) => {
        calls.api.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
        return { ok: true };
      },
      refresh: async () => {},
      fillForm: () => {},
      setApplyNote: () => {},
      confirm: (msg) => { calls.confirms.push(String(msg)); return true; },
      renderStatus: () => {},
      watchJob: () => {},
    });
    const ctx = load(sandbox, ["render-form.js", "actions-apply.js"]);
    ctx.fillForm();
    await ctx.doApply();
    ok(calls.api.length === 1, "应调用 /api/apply");
    ok(calls.api[0].body.save_only === undefined, "应用并重启不能带 save_only");
    ok(calls.confirms.some((m) => m.indexOf("将写入配置并重启服务") >= 0), "仍应提示重启");
  });

  report();
})();
