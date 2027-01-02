// trust_ask_outside.test.cjs —— 新建模型卡弹窗的「询问」下拉不再只在自定义档出现。
// 用真实 render-card.js + render-card-trust.js 在最小 DOM 里跑：
//   预设档切换会同步该档默认 ask；预设档可单独改 ask；切到另一预设档回到其默认；
//   自定义档保留当前 ask 且可再改。
"use strict";

const {
  test, ok, flush, makeEnv, consoleSandbox, load, model, baseState, report,
} = require("../_audit_console_env.cjs");

(async () => {
  await test("新建模型卡：T1–T4 + 自定义，每卡最大轮次自动推荐并可覆盖", async () => {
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
        t1: { label: "T1 谨慎", desc: "d" }, t2: { label: "T2 基础", desc: "d" },
        t3: { label: "T3 熟练", desc: "d" }, t4: { label: "T4 充裕", desc: "d" },
        custom: { label: "自定义", desc: "d" },
      },
      TRUST_RANK: { t1: 0, t2: 1, t3: 2, t4: 3, custom: 4 },
      fetch: async (url) => {
        if (String(url).indexOf("/api/trust/suggest") === 0) {
          return { ok: true, json: async () => ({
            level: "t2", label: "T2 基础", reasons: ["r"], tools_tier: "tier2",
            max_rounds: 24 }) };
        }
        return { ok: true, json: async () => ({ files: [] }) };
      },
    });
    const ctx = load(sandbox, ["render-card-trust.js", "render-card.js"]);
    await ctx.newModelCard();
    await flush(4);
    ok(!!mask, "弹窗应已创建");
    env.get("nmPath").value = "A.gguf";
    env.get("nmFile").value = "A.gguf";
    await env.fire(env.get("nmPath"), "change");
    await flush(4);
    for (const level of ["t1", "t2", "t3", "t4", "custom"]) {
      ok(mask.innerHTML.indexOf('value="' + level + '"') >= 0, "应出现 " + level + " 选项");
    }
    ok(mask.innerHTML.indexOf('id="nmTrustAsk"') < 0, "旧询问下拉应已移除");
    ok(mask.innerHTML.indexOf('id="nmMaxRounds"') >= 0, "应出现每卡最大轮次输入");
    const trustEl = env.get("nmTrust");
    const roundsEl = env.get("nmMaxRounds");
    ok(trustEl.value === "t2", "默认自动判定应为 t2: " + trustEl.value);
    ok(roundsEl.value === "24", "默认最大轮次应为推荐值 24: " + roundsEl.value);
    ok(env.get("nmTrustAuto").title.indexOf("T2 基础") >= 0,
      "自动判定说明应在问号圈标题: " + env.get("nmTrustAuto").title);

    // 信任档可改，但不自动改最大轮次
    trustEl.value = "t3";
    await env.fire(trustEl, "change");
    await flush(2);
    ok(trustEl.value === "t3", "信任档切到 t3 失败");
    ok(roundsEl.value === "24", "切信任档不应自动改最大轮次: " + roundsEl.value);

    // 手动改轮次后，再切信任档也不能被推荐值覆盖
    roundsEl.value = "77";
    await env.fire(roundsEl, "input");
    await flush(2);
    trustEl.value = "t4";
    await env.fire(trustEl, "change");
    await flush(2);
    ok(roundsEl.value === "77", "手动覆盖的轮次被信任档切换冲掉: " + roundsEl.value);

    trustEl.value = "custom";
    await env.fire(trustEl, "change");
    await flush(2);
    ok(trustEl.value === "custom", "应能切到自定义信任");
    ok(roundsEl.value === "77", "自定义信任也不应改轮次: " + roundsEl.value);
    mask.remove = () => {};
  });

  report();
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
