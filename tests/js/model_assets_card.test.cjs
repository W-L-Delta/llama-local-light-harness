"use strict";
const {
  vm, SRC, check, eq, baseState, listHandler, makeEnv, loadAssets,
  inputBy, fire, LORAS, SKILLS, report,
} = require("../_model_assets_env.cjs");

(async () => {
  // ---------------- 卡片回填：checkbox / scale / 默认不勾选 / 缺失与解析告警 ----------------
  {
    const state = baseState({ lora_enabled: ["l1"], lora_scales: { l1: 0.5, l2: 0 }, skills_enabled: [] });
    const env = await loadAssets({
      state, load: ["core", "card"],
      handler: listHandler({ loras: LORAS, skills: SKILLS }),
    });
    const A = env.sandbox.ModelAssets;
    A.fillCard(state.data, state.data.models.a);
    const l1 = inputBy(env, "loraCardList", "data-ms-lora", "l1");
    const l2 = inputBy(env, "loraCardList", "data-ms-lora", "l2");
    check(l1 && l1.checked === true, "lora_enabled 里的 l1 应回填为已勾选");
    check(l2 && l2.checked === false, "未启用的 l2 必须默认不勾选");
    eq(inputBy(env, "loraCardList", "data-ms-scale", "l1").value, "0.50", "缩放应回填并保留两位小数");
    eq(inputBy(env, "loraCardList", "data-ms-scale", "l2").value, "0.00", "scale=0 不能被当成缺省 1.0");
    const s1 = inputBy(env, "skillCardList", "data-ms-skill", "s1");
    const s2 = inputBy(env, "skillCardList", "data-ms-skill", "s2");
    check(s1 && s1.checked === false, "内置技能默认不勾选");
check(s2 && s2.checked === false, "上传技能默认不勾选");
    const cardHtml = env.els.loraCardList.innerHTML + env.els.skillCardList.innerHTML;
    check(!/<button[^>]*>[^<]*(上传|删除|添加)[^<]*<\/button>/.test(env.els.loraCardList.innerHTML
      + env.els.skillCardList.innerHTML), "模型卡选择区不得出现上传/删除/添加按钮");
    check(cardHtml.indexOf("data-lora-del") < 0 && cardHtml.indexOf("data-skill-del") < 0
      && cardHtml.indexOf("data-skill-preview") < 0, "模型卡选择区不得带全局删除/预览入口");
    check(cardHtml.indexOf("min=\"0\"") >= 0 && cardHtml.indexOf("max=\"2\"") >= 0
      && cardHtml.indexOf("step=\"0.01\"") >= 0, "缩放输入应限制 0–2、步进 0.01");
    check(cardHtml.indexOf("文件缺失") >= 0, "缺失状态必须在卡片上可见");
    check(cardHtml.indexOf("解析警告") >= 0 && cardHtml.indexOf("bad frontmatter") >= 0, "parse_error 必须可见");
    check(env.els.loraCardSummary.textContent.indexOf("已启用 1 个 LoRA") >= 0, "卡片汇总应含启用数量");
    check(env.els.loraCardHint.textContent.indexOf("勾选随模型卡保存") >= 0, "默认提示应说明勾选需保存");

    // 取消勾选不丢 scale：切到 l2 已启用、l1 未启用的卡，l1 仍是 0.50
    state.data.models.a.lora_enabled = ["l2"];
    state.data.models.a.lora_scales = { l1: 0.5, l2: 0 };
    A.fillCard(state.data, state.data.models.a);
    eq(inputBy(env, "loraCardList", "data-ms-scale", "l1").value, "0.50", "取消勾选后仍保留已保存的缩放");
    check(inputBy(env, "loraCardList", "data-ms-lora", "l2").checked === true, "切卡/保存后勾选应按新状态回填");

    // applyFields 只收集启用集合
    const fields = A.applyFields();
    eq(fields, { lora_enabled: ["l2"], skills_enabled: [] }, "applyFields 应只返回启用集合");
    const cb = inputBy(env, "loraCardList", "data-ms-lora", "l1");
    cb.checked = true;
    const sc = inputBy(env, "skillCardList", "data-ms-skill", "s2");
    sc.checked = true;
    eq(A.applyFields(), { lora_enabled: ["l1", "l2"], skills_enabled: ["s2"] }, "手动勾选应反映到 applyFields");
    check(!Object.prototype.hasOwnProperty.call(A.applyFields(), "lora_scales"), "applyFields 不得带缩放");
  }

  // ---------------- 缩放自动保存：只发 model/id/scale；失败可见可重试 ----------------
  {
    const state = baseState({ lora_enabled: ["l1"] });
    const calls = [];
    let failScale = false;
    const env = await loadAssets({
      state, load: ["core", "card"],
      handler: listHandler({ loras: LORAS, skills: SKILLS }, async (url, body) => {
        if (url === "/api/model/lora-scale") {
          calls.push(body);
          if (failScale) throw new Error("模拟网络失败");
          return { ok: true, model: body.model, id: body.id, scale: body.scale };
        }
        return undefined;
      }),
    });
    const A = env.sandbox.ModelAssets;
    A.fillCard(state.data, state.data.models.a);
    const before = env.apiCalls.length;
    check(await A.saveLoraScale("a", "l1", "1.5") === true, "合法缩放应保存成功");
    eq(calls[0], { model: "a", id: "l1", scale: 1.5 }, "缩放请求只能包含 model/id/scale");
    eq(Object.keys(calls[0]).sort(), ["id", "model", "scale"], "缩放请求不得夹带勾选或其他表单字段");
    eq(env.sandbox.state.data.models.a.lora_scales.l1, 1.5, "成功后应更新本地 state 的该项缩放");
    eq((A.scaleStatus("a", "l1") || {}).kind, "ok", "成功后状态应为 ok");
    A.renderCard(state.data.models.a, state.data, { preserve: true });
    check(env.els.loraCardList.innerHTML.indexOf("已自动保存；下一条消息前生效（已加载时）") >= 0,
      "成功提示必须可见且带生效时序");
    check(env.els.loraCardHint.textContent.indexOf("勾选随模型卡保存") >= 0,
      "仅改缩放不应把勾选标成未保存");

    const n = calls.length;
    check(await A.saveLoraScale("a", "l1", "2.5") === false, "超出 0–2 的缩放不得保存");
    eq(calls.length, n, "非法缩放不得请求接口");
    eq((A.scaleStatus("a", "l1") || {}).kind, "invalid", "非法缩放状态应为 invalid");
    A.renderCard(state.data.models.a, state.data, { preserve: true });
    check(env.els.loraCardList.innerHTML.indexOf("缩放需为 0–2 的数字") >= 0, "校验失败提示应可见");
    check(/data-ms-scale-retry="l1"(?![^>]* hidden)/.test(env.els.loraCardList.innerHTML),
      "校验失败后重试按钮应可见");
    check(A.parseScale("0") === 0, "0 是合法缩放");
    check(A.parseScale("1.234") === 1.23, "缩放应保留两位小数");
    check(A.parseScale("") === null && A.parseScale("-0.1") === null, "空值/负值非法");

    failScale = true;
    const n2 = calls.length;
    check(await A.saveLoraScale("a", "l1", "1.2") === false, "接口失败应返回 false");
    eq(calls.length, n2 + 1, "失败时确实发出了缩放请求");
    eq((A.scaleStatus("a", "l1") || {}).kind, "err", "失败状态应为 err");
    A.renderCard(state.data.models.a, state.data, { preserve: true });
    check(env.els.loraCardList.innerHTML.indexOf("模拟网络失败") >= 0, "失败原因必须可见");
    check(/data-ms-scale-retry="l1"(?![^>]* hidden)/.test(env.els.loraCardList.innerHTML),
      "保存失败后应提供重试");
    failScale = false;
    check(await A.saveLoraScale("a", "l1", "1.2", { force: true }) === true, "重试应成功");
    eq(env.sandbox.state.data.models.a.lora_scales.l1, 1.2, "重试成功后写入保存值");
    check(env.apiCalls.length > before, "应确实调用过后端 API");

    // 勾选变更不自动保存（change 事件只更新提示/汇总）
    const beforeChange = env.apiCalls.length;
    const cb = inputBy(env, "loraCardList", "data-ms-lora", "l2");
    cb.checked = true;
    fire(env.els.loraCardList, "change", cb);
    eq(env.apiCalls.length, beforeChange, "勾选变化不得自动发起保存请求");
    check(env.els.loraCardHint.textContent.indexOf("勾选有未保存修改") >= 0,
      "勾选改变后应明确提示待保存");
    check(env.els.loraCardSummary.textContent.indexOf("已启用 2 个 LoRA") >= 0, "汇总应重算");
  }

  // ---------------- dirty：scale 排除、checkbox 纳入 ----------------
  {
    const controls = [
      { id: "msLoraCb__l1", type: "checkbox", checked: false, value: "", getAttribute() { return null; }, hasAttribute() { return false; } },
      { id: "msSkillCb__s1", type: "checkbox", checked: false, value: "", getAttribute() { return null; }, hasAttribute() { return false; } },
      { id: "msLoraScale__l1", type: "number", checked: false, value: "1.00", getAttribute() { return null; }, hasAttribute() { return false; } },
      { id: "sThinkMax", type: "text", checked: false, value: "0", getAttribute() { return null; }, hasAttribute() { return false; } },
    ];
    const env = makeEnv({
      state: baseState(),
    });
    env.sandbox.document.querySelectorAll = () => controls;
    env.sandbox.visionReasonText = () => "";
    env.sandbox.currentAvatarUrl = () => "";
    env.sandbox.refreshLook = () => {};
    vm.runInContext(SRC.form, env.sandbox, { filename: "render-form.js" });
    env.sandbox.fillForm();
    check(env.sandbox.isFormDirty() === false, "填表后基准应为干净");
    const scale = controls[2];
    scale.value = "1.75";
    check(env.sandbox.isFormDirty() === false, "只改缩放不得让表单变 dirty");
    controls[3].value = "9";
    check(env.sandbox.isFormDirty() === false, "sThinkMax 仍是自动保存项，不 dirty");
    controls[0].checked = true;
    check(env.sandbox.isFormDirty() === true, "LoRA 勾选变化必须纳入 dirty");
    controls[0].checked = false;
    controls[1].checked = true;
    check(env.sandbox.isFormDirty() === true, "Skill 勾选变化必须纳入 dirty");
    controls[1].checked = false;
    check(env.sandbox.isFormDirty() === false, "恢复勾选后应回到干净");
  }

  // ---------------- doApply payload：带启用集合、不带缩放；无模块时省略字段 ----------------
  {
    const state = baseState({ lora_enabled: ["l1"], skills_enabled: [] });
    const lists = { loras: LORAS, skills: SKILLS };
    const applyBodies = [];
    const env = await loadAssets({
      state, extra: ["form", "apply"],
      handler: listHandler(lists, async (url, body) => {
        if (url === "/api/apply") {
          applyBodies.push(body);
          return { ok: true, message: "" };
        }
        return undefined;
      }),
    });
    env.sandbox.visionReasonText = () => "";
    env.sandbox.currentAvatarUrl = () => "";
    env.sandbox.refreshLook = () => {};
    env.sandbox.refresh = async () => {};
    env.sandbox.renderStatus = () => {};
    env.sandbox.setApplyNote = () => {};
    env.sandbox.watchJob = () => {};
    const A = env.sandbox.ModelAssets;
    A.fillCard(state.data, state.data.models.a);
    inputBy(env, "loraCardList", "data-ms-lora", "l1").checked = true;
    inputBy(env, "loraCardList", "data-ms-lora", "l2").checked = true;
    inputBy(env, "skillCardList", "data-ms-skill", "s2").checked = true;
    await env.sandbox.doApply();
    check(applyBodies.length === 1, "doApply 应调用 /api/apply");
    eq(applyBodies[0].lora_enabled, ["l1", "l2"], "payload.lora_enabled 应来自当前勾选");
    eq(applyBodies[0].skills_enabled, ["s2"], "payload.skills_enabled 应来自当前勾选");
    check(!Object.prototype.hasOwnProperty.call(applyBodies[0], "lora_scales"), "payload 不得带 lora_scales");
    check(!Object.prototype.hasOwnProperty.call(applyBodies[0], "scale"), "payload 不得夹带缩放");
  }
  {
    const env = makeEnv({
      state: baseState(),
      load: ["form", "apply"],
      handler: async (url) => {
        if (url === "/api/apply") return { ok: true, message: "" };
        throw new Error("unexpected " + url);
      },
    });
    env.sandbox.visionReasonText = () => "";
    env.sandbox.currentAvatarUrl = () => "";
    env.sandbox.refreshLook = () => {};
    env.sandbox.refresh = async () => {};
    env.sandbox.renderStatus = () => {};
    env.sandbox.setApplyNote = () => {};
    env.sandbox.watchJob = () => {};
    await env.sandbox.doApply();
    const body = env.apiCalls.find((c) => c.url === "/api/apply").body;
    check(!Object.prototype.hasOwnProperty.call(body, "lora_enabled")
      && !Object.prototype.hasOwnProperty.call(body, "skills_enabled"),
      "没有 model-assets 模块时应省略字段，不能误清已保存选择");
  }


  report();
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exitCode = 1;
});
