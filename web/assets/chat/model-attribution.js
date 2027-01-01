(function () {
// model-attribution.js —— 历史 assistant 消息的模型归属（独立小模块，避免 render-msg.js 超 600 行）。
// 工具轮的中间 assistant（只有 reasoning / tool_calls）旧版服务端没有写 m.model；
// 不能拿 c.model（切过模型后可能是当前模型）或当前加载模型冒充，按同一 user 轮内
// 相邻 assistant 的 model 字段推定。最终回答通常带 m.model，向前/向后找都能归到同一轮真正模型。

  function assistantModelFor(convData, index) {
    const messages = (convData && convData.messages) || [];
    const m = messages[index];
    if (!m || m.role !== "assistant") return "";
    if (m.model) return m.model;
    for (let j = index + 1; j < messages.length; j += 1) {
      const x = messages[j];
      if (!x || x.role === "user") break;
      if (x.role === "assistant" && x.model) return x.model;
    }
    for (let j = index - 1; j >= 0; j -= 1) {
      const x = messages[j];
      if (!x || x.role === "user") break;
      if (x.role === "assistant" && x.model) return x.model;
    }
    return (convData && convData.model) || "";
  }

  // ---- 显式导出：其余模块和 Node 单测只依赖这个入口 ----
  window.assistantModelFor = assistantModelFor;
})();
