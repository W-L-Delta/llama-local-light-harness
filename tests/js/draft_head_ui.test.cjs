// draft_head_ui.test.cjs —— 草稿头（MTP / DSpark）控制台行为测试（node + vm + 最小 DOM）
//
// 运行：node tests/js/draft_head_ui.test.cjs
// 覆盖：类型切换文案、draft_n_max 默认（MTP 2 / DSpark block 或 7）、未手改才自动改、
//       文件名自动识别 dspark/mtp、手改类型后不再自动覆盖、fillForm 重置脏标记、
//       草稿头文件/显存提示与缺失文件提示。
"use strict";

const {
  test, ok, makeEnv, consoleSandbox, load, model, baseState, report,
} = require("../_audit_console_env.cjs");

function sandboxFor(state) {
  const env = makeEnv();
  const sandbox = consoleSandbox(env, {
    state,
    renderTrust: () => {},
    refreshTips: () => {},
    setApplyNote: () => {},
    refresh: async () => {},
  });
  const ctx = load(sandbox, ["render-form.js", "actions.js"]);
  ctx.fillForm();
  return { env, sandbox, ctx };
}

(async () => {
  await test("默认 MTP：fillForm 填类型/2；切 DSpark 文案立即更新且 n_max 默认 7", async () => {
    const state = baseState({ a: model("a") }, "a");
    const { env, sandbox, ctx } = sandboxFor(state);
    ok(env.get("draftType").value === "mtp", "fillForm 应回填 draft_type=mtp：" + env.get("draftType").value);
    ok(env.get("draftNMax").value === "2", "MTP 默认 n_max 应为 2：" + env.get("draftNMax").value);
    ok(env.get("draftTypeHint").textContent.indexOf("--spec-type draft-mtp") >= 0,
      "MTP 类型提示不对：" + env.get("draftTypeHint").textContent);
    ok(env.get("mtpHint").textContent === "", "MTP 未勾选且无文件时提示应为空");
    ok(env.get("mtpVramHint").textContent.indexOf("草稿头") >= 0,
      "无草稿文件时也应有通用显存提示：" + env.get("mtpVramHint").textContent);

    // 切到 DSpark（尚未保存）：提示按 DOM 当前类型立即可见
    env.get("mtp").checked = true;
    env.get("draftType").value = "dspark";
    await env.fire(env.get("draftType"), "change");
    ok(env.get("draftNMax").value === "7", "DSpark 无 block_size 时默认 n_max 应为 7：" + env.get("draftNMax").value);
    ok(env.get("draftTypeHint").textContent.indexOf("--spec-type draft-dspark") >= 0,
      "DSpark 类型提示不对：" + env.get("draftTypeHint").textContent);
    ok(env.get("mtpHint").textContent === "DSpark 需要选择草稿头文件",
      "DSpark 无文件提示不对：" + env.get("mtpHint").textContent);

    // 切回 MTP：未手改 n_max 时回到 2，文案回到内置 MTP 头
    env.get("draftType").value = "mtp";
    await env.fire(env.get("draftType"), "change");
    ok(env.get("draftNMax").value === "2", "切回 MTP 后 n_max 应为 2：" + env.get("draftNMax").value);
    ok(env.get("mtpHint").textContent === "使用模型内置 MTP 头",
      "MTP 无文件勾选提示不对：" + env.get("mtpHint").textContent);

    // 类型切换文案重绘不得改动其它输入值
    ok(env.get("ngl").value === 33, "类型切换不应改动 ngl：" + env.get("ngl").value);
    ok(String(sandbox.state.data.models.a.draft_type) === "mtp", "state 不应被表单改动");
  });

  await test("文件名自动识别：dspark 文件切 DSpark（按 block size 设 n_max），mtp 文件切 MTP", async () => {
    const state = baseState({ a: model("a") }, "a");
    const { env, ctx } = sandboxFor(state);
    state.data.models.a.draft_block_size = 5;
    env.get("mtpModel").value = "C:\\models\\Qwen3.5-0.8B-DSpark.gguf";
    await env.fire(env.get("mtpModel"), "input");
    ok(env.get("draftType").value === "dspark", "文件名含 dspark 应自动切 DSpark：" + env.get("draftType").value);
    ok(env.get("draftNMax").value === "5", "自动切 DSpark 后 n_max 应取 block_size 5：" + env.get("draftNMax").value);
    ok(env.get("draftTypeHint").textContent.indexOf("--spec-type draft-dspark") >= 0,
      "自动切类型后提示应立即更新：" + env.get("draftTypeHint").textContent);

    env.get("mtpModel").value = "C:\\models\\mtp-Qwen3.5-9B.gguf";
    await env.fire(env.get("mtpModel"), "input");
    ok(env.get("draftType").value === "mtp", "文件名含 mtp 应自动切回 MTP");
    ok(env.get("draftNMax").value === "2", "自动切 MTP 后 n_max 应为 2：" + env.get("draftNMax").value);

    // 手改类型后不再被文件名覆盖
    env.get("draftType").value = "mtp";
    await env.fire(env.get("draftType"), "change");
    env.get("mtpModel").value = "C:\\models\\Qwen3.5-0.8B-DSpark.gguf";
    await env.fire(env.get("mtpModel"), "input");
    ok(env.get("draftType").value === "mtp", "手改过类型后文件名不应自动覆盖");

    // fillForm 重新载入 = 重置手改标记，自动识别恢复
    ctx.fillForm();
    env.get("mtpModel").value = "C:\\models\\Qwen3.5-0.8B-DSpark.gguf";
    await env.fire(env.get("mtpModel"), "input");
    ok(env.get("draftType").value === "dspark", "fillForm 后自动识别应恢复");
  });

  await test("手改过 draft_n_max 后切类型保留手改值；fillForm 重置后恢复默认", async () => {
    const state = baseState({ a: model("a") }, "a");
    const { env, ctx } = sandboxFor(state);
    env.get("draftNMax").value = "9";
    await env.fire(env.get("draftNMax"), "input");
    env.get("draftType").value = "dspark";
    await env.fire(env.get("draftType"), "change");
    ok(env.get("draftNMax").value === "9", "手改过 n_max 后切类型不应覆盖：" + env.get("draftNMax").value);
    env.get("draftType").value = "mtp";
    await env.fire(env.get("draftType"), "change");
    ok(env.get("draftNMax").value === "9", "再切回 MTP 也应保留手改值：" + env.get("draftNMax").value);

    ctx.fillForm();
    ok(env.get("draftNMax").value === "2", "fillForm 应按服务端值重置 n_max：" + env.get("draftNMax").value);
    env.get("draftType").value = "dspark";
    await env.fire(env.get("draftType"), "change");
    ok(env.get("draftNMax").value === "7", "fillForm 重置后切类型应恢复自动默认：" + env.get("draftNMax").value);
  });

  await test("DSpark 卡回填：类型/block n_max/文件提示/显存提示；缺失文件与内置 MTP 提示", async () => {
    const ma = model("a", {
      draft_type: "dspark", draft_block_size: 5, draft_n_max: "5",
      mtp: true, mtp_model: "C:\\models\\Qwen3.5-0.8B-DSpark.gguf", mtp_ok: true,
      mtp_size: 1024 ** 3,
    });
    const state = baseState({ a: ma }, "a");
    const { env, ctx } = sandboxFor(state);
    ok(env.get("draftType").value === "dspark", "fillForm 应回填 draft_type=dspark");
    ok(env.get("draftNMax").value === "5", "fillForm 应回填卡上的 draft_n_max=5：" + env.get("draftNMax").value);
    ok(env.get("mtp").checked === true, "fillForm 应回填草稿头开关");
    ok(env.get("mtpHint").textContent === "草稿头文件：Qwen3.5-0.8B-DSpark.gguf",
      "草稿头文件提示不对：" + env.get("mtpHint").textContent);
    ok(env.get("draftTypeHint").textContent.indexOf("draft_n_max 按草稿头 block size") >= 0,
      "DSpark 类型提示不对：" + env.get("draftTypeHint").textContent);
    ok(env.get("mtpVramHint").textContent.indexOf("草稿头文件额外占约 1.00 GB 显存/内存") >= 0,
      "草稿头显存提示不对：" + env.get("mtpVramHint").textContent);
    ok(env.get("mtpVramHint").textContent.indexOf("草稿头开启时一键推荐计入") >= 0,
      "显存提示应说明推荐已计入：" + env.get("mtpVramHint").textContent);

    // 文件存在但 mtp_ok=false → 通用「草稿头文件不存在」
    state.data.models.a.mtp_ok = false;
    ctx.renderFormTextsFromState();
    ok(env.get("mtpHint").textContent === "草稿头文件不存在",
      "缺失草稿头提示不对：" + env.get("mtpHint").textContent);

    // MTP 内置头（无文件 + 勾选）
    state.data.models.a.draft_type = "mtp";
    state.data.models.a.mtp_model = "";
    state.data.models.a.mtp_ok = false;
    state.data.models.a.mtp = true;
    ctx.fillForm();
    ok(env.get("mtpHint").textContent === "使用模型内置 MTP 头",
      "内置 MTP 头提示不对：" + env.get("mtpHint").textContent);

    // 未勾选且无文件 → 空提示
    env.get("mtp").checked = false;
    ctx.renderFormTextsFromState();
    ok(env.get("mtpHint").textContent === "", "未勾选且无文件提示应为空：" + env.get("mtpHint").textContent);
  });

  await test("Eagle3：文件名识别、n_max 默认 3、提示与缺失文件", async () => {
    const state = baseState({ a: model("a") }, "a");
    const { env, ctx } = sandboxFor(state);
    env.get("mtpModel").value = "C:\\models\\eagle3-gpt-oss-20b-BF16.gguf";
    await env.fire(env.get("mtpModel"), "input");
    ok(env.get("draftType").value === "eagle3", "eagle3 文件名应自动切 Eagle3：" + env.get("draftType").value);
    ok(env.get("draftNMax").value === "3", "Eagle3 默认 n_max 应为 3：" + env.get("draftNMax").value);
    ok(env.get("draftTypeHint").textContent.indexOf("--spec-type draft-eagle3") >= 0,
      "Eagle3 类型提示不对：" + env.get("draftTypeHint").textContent);
    env.get("mtp").checked = true;
    env.get("mtpModel").value = "";
    ctx.renderFormTextsFromState();
    ok(env.get("mtpHint").textContent === "Eagle3 需要选择草稿头文件",
      "Eagle3 无文件提示不对：" + env.get("mtpHint").textContent);
    ctx.fillForm();
    env.get("draftType").value = "eagle3";
    await env.fire(env.get("draftType"), "change");
    ok(env.get("draftNMax").value === "3", "手动切到 Eagle3 后 n_max 应为 3");
  });

  report();
})();
