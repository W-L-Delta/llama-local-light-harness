(function () {
// events-model.js —— 切换模型后的处理与「这个会话用过哪些模型」的判定
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // 切换模型后的统一处理：可载入性检查 → 询问「单纯切换 / AI 间对话」→ 生效
  async function handleModelChange(next) {
    if (busy) return false;              // 输出中改 modelId 会让这一轮后续请求串模型
    const c = conv();
    const inst = (poolCfg.instances || {})[roleOfAlias(next)] || null;
    const resident = !!(inst && inst.running);
    if (resident) {
      // 常驻实例：base 由 currentBase() 按会话模型现算，这里只换模型
      modelId = next;
      c.model = next;
      save(); renderHeader();
      toast(I18N.t("已切到常驻实例：{name}（端口 {port}）", { name: nameFor(next), port: inst.port }));
      connect();          // 立刻连到新实例，不用等 8 秒轮询
      return true;
    }
    const loadable = loadedIds.has(next);
    if (!loadable) {
      const go = await dialog({
        title: I18N.t("这个模型还没载入"),
        body: `<div class="dlg-tip">` +
               I18N.t("「{name}」目前不在显存里，只有已载入的模型能直接切换。", { name: esc(nameFor(next)) }) +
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
    save(); renderHeader();
    toast(I18N.t("本会话模型：{name}", { name: nameFor(next) }));
    return true;
  }

  // ---------------- 切换模型后的聊天方式 ----------------
  function roleOfAlias(alias) {
    const hit = (modelCatalog || []).find((m) => m.id === alias);
    return hit ? hit.role : "";
  }

  // 旧多模型「换模型继续」流程已移除，lastAssistantModel 不再需要（DC-06）。

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.handleModelChange = handleModelChange;
  window.roleOfAlias = roleOfAlias;
})();
