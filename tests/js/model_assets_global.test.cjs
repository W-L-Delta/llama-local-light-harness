"use strict";
const {
  vm, SRC, check, eq, baseState, listHandler, makeEnv, loadAssets,
  inputBy, fire, LORAS, SKILLS, report,
} = require("../_model_assets_env.cjs");

(async () => {
  // ---------------- 全局上传：逐项成功/重复/冲突/错误，且不自动勾选 ----------------
  {
    const state = baseState({ lora_enabled: [], skills_enabled: [] });
    const lists = { loras: LORAS, skills: SKILLS };
    let loraList = LORAS.slice();
    let skillList = SKILLS.slice();
    const env = await loadAssets({
      state, load: ["core", "card"],
      handler: listHandler(lists, async (url, body) => {
        if (url === "/api/loras/import") {
          loraList = LORAS.concat([{ id: "n1", name: "new.gguf", size: 1024, file_exists: true, base: "qwen3" }]);
          return {
            ok: false,
            results: [
              { ok: true, id: "n1", name: "new.gguf", duplicate: false },
              { ok: true, id: "n1", name: "dup.gguf", deduplicated: true },
              { ok: false, name: "conflict.gguf", code: "name_conflict", error: "同名冲突" },
              { ok: false, name: "bad.txt", code: "bad_ext", error: "不是 .gguf 文件" },
            ],
            items: loraList,
          };
        }
        if (url === "/api/loras/list") return { ok: true, items: loraList };
        if (url === "/api/skills/import") {
          skillList = SKILLS.concat([{ id: "ns", name: "New Skill", source: "user", body_chars: 12, file_exists: true }]);
          return {
            ok: true, imported: 1, failed: 1,
            results: [
              { ok: true, id: "ns", input: "C:\\tmp\\new-skill.md" },
              { ok: false, input: "C:\\tmp\\bad.txt", code: "bad_ext", error: "不是 .md 文件" },
            ],
            items: skillList,
          };
        }
        if (url === "/api/skills/list") return { ok: true, skills: skillList };
        return undefined;
      }),
    });
    const A = env.sandbox.ModelAssets;
    A.fillCard(state.data, state.data.models.a);
    check(await A.runImport("lora", ["a.gguf", "b.gguf", "c.gguf", "d.txt"]) === true, "导入请求应完成");
    const loraHtml = env.els.loraUploadList.innerHTML;
    for (const word of ["成功", "重复", "冲突", "错误", "同名冲突", "不是 .gguf 文件"]) {
      check(loraHtml.indexOf(word) >= 0, "逐项结果缺 " + word);
    }
    check(env.els.loraUploadStatus.textContent.indexOf("已加入全局 LoRA，未在任何模型卡启用") >= 0,
      "上传成功必须明确提示已加入全局且未在任何卡启用");
    check(env.els.loraGlobalList.innerHTML.indexOf("new.gguf") >= 0, "新 LoRA 应出现在全局清单");
    const newCb = inputBy(env, "loraCardList", "data-ms-lora", "n1");
    check(newCb && newCb.checked === false, "上传后新 LoRA 在模型卡上必须默认未勾选");

    check(await A.runImport("skill", ["C:\\tmp\\new-skill.md", "C:\\tmp\\bad.txt"]) === true, "技能导入应完成");
    check(env.els.skillUploadStatus.textContent.indexOf("已加入全局技能，未在任何模型卡启用") >= 0,
      "技能上传成功必须明确提示已加入全局且未在任何卡启用");
    check(env.els.skillUploadList.innerHTML.indexOf("new-skill.md") >= 0, "逐项结果应用输入文件名");
    check(env.els.skillUploadList.innerHTML.indexOf("不是 .md 文件") >= 0, "技能坏文件错误应可见");
    const newSkillCb = inputBy(env, "skillCardList", "data-ms-skill", "ns");
    check(newSkillCb && newSkillCb.checked === false, "上传后新技能必须默认未勾选");
check(env.els.skillGlobalList.innerHTML.indexOf("data-skill-del=\"ns\"") >= 0, "上传技能应可删除");

    // 全部失败：失败提示可见且不出现“已加入”状态
    const env2 = await loadAssets({
      state: baseState(), load: ["core", "card"],
      handler: listHandler({ loras: LORAS, skills: SKILLS }, async (url) => {
        if (url === "/api/loras/import") {
          return { ok: false, results: [{ ok: false, name: "bad.txt", code: "bad_ext", error: "不是 .gguf" }], loras: LORAS };
        }
        return undefined;
      }),
    });
    await env2.sandbox.ModelAssets.runImport("lora", ["bad.txt"]);
    check(env2.els.loraUploadStatus.textContent.indexOf("导入失败") >= 0, "没有成功项时应显示导入失败");
    check(env2.els.loraUploadStatus.textContent.indexOf("已加入") < 0, "全失败时不得提示已加入");
  }

  // ---------------- 删除：受影响模型卡二次确认 ----------------
  {
    const state = baseState();
    const lists = { loras: LORAS, skills: SKILLS };
    let loraList = LORAS.slice();
    const env = await loadAssets({
      state, load: ["core", "card"],
      handler: listHandler(lists, async (url, body) => {
        if (url === "/api/loras/delete") {
          if (!body.confirm) {
            return { ok: false, need_confirm: true,
              affected: [{ role: "a", label: "Card A" }, { role: "b", label: "Card B" }],
              message: "仍被模型卡启用" };
          }
          loraList = loraList.filter((l) => l.id !== "l1");
          return { ok: true };
        }
        if (url === "/api/loras/list") return { ok: true, loras: loraList };
        return undefined;
      }),
    });
    const A = env.sandbox.ModelAssets;
    A.fillCard(state.data, state.data.models.a);
    env.sandbox.refresh = async () => {};
    check(await A.deleteAsset("lora", "l1", "L1") === true, "确认后删除应成功");
    eq(env.confirms.length, 1, "有引用时必须先确认一次");
    check(env.confirms[0].indexOf("Card A") >= 0 && env.confirms[0].indexOf("Card B") >= 0
      && env.confirms[0].indexOf("仍被模型卡启用") >= 0, "确认框应列出受影响模型卡与后端消息");
    const dels = env.apiCalls.filter((c) => c.url === "/api/loras/delete");
    eq(dels[0].body, { id: "l1" }, "首次删除不应带 confirm");
    eq(dels[1].body, { id: "l1", confirm: true }, "确认后应带 confirm:true 重发");
    check(env.els.loraGlobalList.innerHTML.indexOf("L1") < 0, "删除后全局清单应刷新");
    check(inputBy(env, "loraCardList", "data-ms-lora", "l1") === null, "删除后卡片上的引用应消失");

    // 取消确认：不再发第二次请求
    let confirmCalls = 0;
    const env2 = await loadAssets({
      state: baseState(), load: ["core", "card"],
      confirmResult: false,
      handler: listHandler({ loras: LORAS, skills: SKILLS }, async (url, body) => {
        if (url === "/api/loras/delete") {
          if (!body.confirm) return { ok: false, need_confirm: true, affected: [{ role: "a", label: "Card A" }] };
          confirmCalls += 1;
          return { ok: true };
        }
        return undefined;
      }),
    });
    check(await env2.sandbox.ModelAssets.deleteAsset("lora", "l1", "L1") === false, "取消确认应返回 false");
    eq(confirmCalls, 0, "取消确认后不得发送 confirm:true");
  }

  // ---------------- 技能删除同样按受影响模型卡确认；预览兼容扁平回包 ----------------
  {
    const env = await loadAssets({
      state: baseState(), load: ["core", "card"],
      handler: listHandler({ loras: LORAS, skills: SKILLS }, async (url, body) => {
        if (url === "/api/skills/delete") {
          if (!body.confirm) {
            return { ok: false, need_confirm: true, affected: [{ role: "a", label: "Card A" }] };
          }
          return { ok: true, need_confirm: false, removed: true };
        }
        if (url === "/api/skills/get") {
          return { ok: true, id: "s2", name: "S2", source: "user", body: "FLAT BODY",
            body_chars: 9, file_exists: true };
        }
        return undefined;
      }),
    });
    const A = env.sandbox.ModelAssets;
    env.sandbox.refresh = async () => {};
    check(await A.deleteAsset("skill", "s2", "S2") === true, "确认后技能删除应成功");
    check(env.confirms.length === 1 && env.confirms[0].indexOf("Card A") >= 0,
      "技能删除确认框应列出受影响模型卡");
    const dels = env.apiCalls.filter((c) => c.url === "/api/skills/delete");
    eq(dels[0].body, { id: "s2" }, "技能首次删除不应带 confirm");
    eq(dels[1].body, { id: "s2", confirm: true }, "技能确认后应带 confirm:true 重发");
    check(await A.openSkillPreview("s2") === true, "扁平 skills/get 回包也应可预览");
    eq(env.els.skillPreviewBody.textContent, "FLAT BODY", "扁平回包的正文应填充预览框");
  }

  // ---------------- 全局清单展示：来源/大小/字数/缺失/parse_error；内置只读；预览正文 ----------------
  {
    const env = await loadAssets({
      state: baseState(), load: ["core", "card"],
      handler: listHandler({ loras: LORAS, skills: SKILLS }, async (url) => {
        if (url === "/api/skills/get") {
          return { ok: true, skill: { id: "s2", name: "S2", source: "user", body: "技能正文 BODY",
            body_chars: 9, description: "说明文字", parse_error: "bad frontmatter", file_exists: false } };
        }
        return undefined;
      }),
    });
    const A = env.sandbox.ModelAssets;
    const lg = env.els.loraGlobalList.innerHTML;
    check(lg.indexOf("L1") >= 0 && lg.indexOf("1.00 GB") >= 0 && lg.indexOf("基座：qwen3") >= 0,
      "全局 LoRA 应显示名称/大小/基座提示");
    check(lg.indexOf("文件缺失") >= 0, "全局 LoRA 缺失状态应可见");
    const sg = env.els.skillGlobalList.innerHTML;
  check(sg.indexOf("来源：内置") >= 0 && sg.indexOf("来源：上传项") >= 0, "技能应显示来源");
    check(sg.indexOf("正文 120 字") >= 0 && sg.indexOf("正文 80 字") >= 0, "技能应显示正文字数");
    check(sg.indexOf("解析警告") >= 0 && sg.indexOf("bad frontmatter") >= 0, "全局技能解析告警应可见");
    const builtinHtml = sg.slice(sg.indexOf("data-skill-row=\"s1\""), sg.indexOf("data-skill-row=\"s2\""));
    check(builtinHtml.indexOf("data-skill-del") < 0 && builtinHtml.indexOf("data-skill-preview") < 0,
      "内置技能不得有删除/预览按钮（只读）");
    const userHtml = sg.slice(sg.indexOf("data-skill-row=\"s2\""));
    check(userHtml.indexOf("data-skill-del=\"s2\"") >= 0 && userHtml.indexOf("data-skill-preview=\"s2\"") >= 0,
    "上传技能应可预览与删除");

    check(await A.openSkillPreview("s2") === true, "预览应成功读取正文");
    check(env.els.skillPreviewMask.hidden === false, "预览对话框应打开");
    eq(env.els.skillPreviewTitle.textContent, "S2", "预览标题应为技能名");
    eq(env.els.skillPreviewBody.textContent, "技能正文 BODY", "预览应显示正文");
    check(env.els.skillPreviewMeta.textContent.indexOf("正文 9 字") >= 0, "预览应显示正文字数");
    check(env.els.skillPreviewWarn.textContent.indexOf("解析警告") >= 0, "预览应显示 parse_error");
    A.closeSkillPreview();
    check(env.els.skillPreviewMask.hidden === true, "关闭后对话框应隐藏");
  }

  // ---------------- 上传入口调用 pickFiles(kind)，缺失选择器时可见报错 ----------------
  {
    const picked = [];
    const env = await loadAssets({
      state: baseState(), load: ["core", "card"],
      pickFiles: async (kind, startDir, title) => {
        picked.push([kind, title]);
        return { ok: true, canceled: false, paths: ["C:\\tmp\\x.gguf"], error: "" };
      },
      handler: listHandler({ loras: LORAS, skills: SKILLS }, async (url, body) => {
        if (url === "/api/loras/import") return { ok: true, results: [{ ok: true, id: "n9", name: "x.gguf" }], loras: LORAS };
        return undefined;
      }),
    });
    await env.sandbox.ModelAssets.uploadFiles("lora");
    check(picked.length === 1 && picked[0][0] === "lora", "LoRA 上传必须调用 pickFiles(\"lora\", ...)");
    check(env.apiCalls.some((c) => c.url === "/api/loras/import"
      && JSON.stringify(c.body) === JSON.stringify({ paths: ["C:\\tmp\\x.gguf"] })), "上传应把路径数组交给 import");

    const env2 = await loadAssets({
      state: baseState(), load: ["core", "card"],
      handler: listHandler({ loras: LORAS, skills: SKILLS }),
    });
    await env2.sandbox.ModelAssets.uploadFiles("skill");
    check(env2.els.skillUploadStatus.textContent.indexOf("多选文件选择框") >= 0,
      "缺少 pickFiles 时应显示可见错误");
  }


  report();
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exitCode = 1;
});
