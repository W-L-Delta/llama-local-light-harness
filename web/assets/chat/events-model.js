(function () {
// events-model.js —— 切换模型后的处理与「这个会话用过哪些模型」的判定
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // 模型绑定要赶在第一次发送前落到服务端：后台流会让保存撞 409，flush 的
  // 冲突分支会保留本地选择并自动补存；这里最多等几拍，确保服务端 meta 也更新。
  async function persistModelChoice() {
    if (typeof window.flush !== "function") return;
    for (let i = 0; i < 4; i += 1) {
      try { if (typeof window.flush === "function") await window.flush(true); } catch (e) {}
      if (!window.dirty) return;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
  }

  // 切换模型后的统一处理：可载入性检查 → 询问「单纯切换 / AI 间对话」→ 生效
  async function handleModelChange(next) {
    // 只禁止改“当前正在输出的会话”的模型；别的会话在后台回答时，可以给当前
    // 空闲会话选另一个已加载模型，以便两个会话各用一个模型并发执行。
    if (typeof window.activeConvBusy === "function" && window.activeConvBusy()) return false;
    const c = conv();
    const inst = (poolCfg.instances || {})[roleOfAlias(next)] || null;
    const resident = !!(inst && inst.running);
    if (resident) {
      // 常驻实例：base 由 currentBase() 按会话模型现算，这里只换模型
      modelId = next;
      c.model = next;
      save();
      await persistModelChoice();
      renderHeader();
      toast(I18N.t("已切到常驻实例：{name}（端口 {port}）", { name: modelNameFor(next), port: inst.port }));
      connect();          // 立刻连到新实例，不用等 8 秒轮询
      return true;
    }
    const loadable = loadedIds.has(next);
    if (!loadable) {
      const go = await dialog({
        title: I18N.t("这个模型还没载入"),
        body: `<div class="dlg-tip">` +
               I18N.t("「{name}」目前不在显存里，只有已载入的模型能直接切换。", { name: esc(modelNameFor(next)) }) +
               `</div><div class="hintx">` +
               (poolCfg.enabled
                 ? I18N.t("想让它随时可用：去控制台「加载的模型」里给它勾上「常驻」。否则需要把当前模型切成它并重启服务（20~40 秒）。")
                 : I18N.t("需要打开控制台把当前模型切到它并重启服务（大约 20–40 秒，视模型大小而定）。")) +
               `</div>`,
        ok: I18N.t("打开控制台"),
        cancel: I18N.t("取消"),
        danger: false,
      });
      if (go) openConsole();
      return false;
    }

    modelId = next;
    c.model = next;
    save();
    await persistModelChoice();
    renderHeader();
    toast(I18N.t("本会话模型：{name}", { name: modelNameFor(next) }));
    return true;
  }

  // ---------------- 切换模型后的聊天方式 ----------------
  function roleOfAlias(alias) {
    const hit = (modelCatalog || []).find((m) => m.id === alias);
    return hit ? hit.role : "";
  }

  // 旧多模型「换模型继续」流程已移除，lastAssistantModel 不再需要。

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.handleModelChange = handleModelChange;
  window.roleOfAlias = roleOfAlias;
})();
