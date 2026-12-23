// trust_ask_outside.test.cjs —— 新建模型卡弹窗的「询问」下拉不再只在自定义档出现。
// 用真实 render-card.js + render-card-trust.js 在最小 DOM 里跑：
//   预设档切换会同步该档默认 ask；预设档可单独改 ask；切到另一预设档回到其默认；
//   自定义档保留当前 ask 且可再改。
"use strict";

const {
  test, ok, flush, makeEnv, consoleSandbox, load, model, baseState, report,
} = require("../_audit_console_env.cjs");

(async () => {
  await test("新建模型卡：询问下拉随信任档同步默认值，且可单独覆盖", async () => {
    const env = makeEnv();
    const state = baseState({ a: model("a") }, "a");
    let mask = null;
    env.doc.body.appendChild = (el) => {
      el.parentNode = env.doc.body;
      el.parentElement = env.doc.body;
      mask = el;
    };
    const sandbox = consoleSandbox(env, {
      state,
      esc: (s) => String(s == null ? "" : s),
      TRUST_META: {
        conservative: { label: "保守", desc: "d", ask: "always" },
        standard: { label: "标准", desc: "d", ask: "kind" },
        lenient: { label: "宽松", desc: "d", ask: "risk" },
        custom: { label: "自定义", desc: "d", ask: "kind" },
      },
      TRUST_RANK: { conservative: 0, standard: 1, lenient: 2, custom: 1 },
      fetch: async (url) => {
        if (String(url).indexOf("/api/trust/suggest") === 0) {
          return { ok: true, json: async () => ({
            level: "standard", label: "标准", reasons: [], tools_tier: "tier2" }) };
        }
        return { ok: true, json: async () => ({ files: [] }) };
      },
    });
    const ctx = load(sandbox, ["render-card-trust.js", "render-card.js"]);
    await ctx.newModelCard();
    await flush(4);
    ok(!!mask, "弹窗应已创建");
    ok(mask.innerHTML.indexOf('id="nmTrustCustom"') < 0, "不应再有 custom-only 的询问容器");
    ok(mask.innerHTML.indexOf('id="nmTrustAsk"') >= 0, "询问下拉应始终出现在建卡弹窗");
    const trustEl = env.get("nmTrust");
    const askEl = env.get("nmTrustAsk");
    trustEl.value = "lenient";
    await env.fire(trustEl, "change");
    await flush(2);
    ok(askEl.value === "risk", "切宽松档应把询问默认同步为只问高危: " + askEl.value);
    // 用户在预设档单独改 ask：不被自动同步覆盖
    askEl.value = "always";
    await env.fire(askEl, "change");
    await flush(2);
    ok(askEl.value === "always", "预设档应保留用户改的询问策略: " + askEl.value);
    // 切到另一预设档：回到该档默认（标准 → 同类问一次）
    trustEl.value = "standard";
    await env.fire(trustEl, "change");
    await flush(2);
    ok(askEl.value === "kind", "切标准档应回到同类问一次: " + askEl.value);
    // 切自定义：保留当前询问策略，仍可再改
    trustEl.value = "custom";
    await env.fire(trustEl, "change");
    await flush(2);
    ok(askEl.value === "kind", "进入自定义应保留当前 ask: " + askEl.value);
    askEl.value = "never";
    await env.fire(askEl, "change");
    await flush(2);
    ok(askEl.value === "never", "自定义档应能改询问策略: " + askEl.value);
    mask.remove = () => {};
  });

  report();
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
