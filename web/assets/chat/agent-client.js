(function () {
// agent-client.js —— 服务端控制面的浏览器客户端（阶段 2）
//
// 设计文档 §3.3：浏览器 POST /api/agent/stream，服务端逐帧回 SSE：
//     event: <type>\ndata: <json>\n\n
// 这个模块**只解码事件**，不组装 prompt、不推导权限、不写会话——那是服务端的事。
// 真正的渲染接线（把事件映射到气泡/工具卡片）在阶段 2 的下一个提交里做，
// 所以现在它还不被 send() 调用，默认行为不变。

  // 一帧 → {type, data}；坏帧返回 null（服务端不会发坏帧，但断流时可能留半截）
  function parseAgentFrame(block) {
    const text = String(block || "");
    if (!text.trim()) return null;
    let type = "";
    let data = null;
    for (const line of text.split("\n")) {
      if (line.startsWith("event:")) {
        type = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        const raw = line.slice(5).trim();
        try { data = JSON.parse(raw); } catch (e) { data = null; }
      }
    }
    if (!type && data && data.type) type = data.type;
    if (!type) return null;
    return { type: type, data: data || {} };
  }

  // 跨 chunk 的增量解码：按 "\n\n" 切帧，最后一段可能是半帧，留到下一次。
  // 注意不能按单个 "\n" 切：一帧里同时有 event: 与 data: 两行。
  function createAgentStreamReader(onEvent) {
    let buf = "";
    const emit = (block) => {
      const ev = parseAgentFrame(block);
      if (ev && typeof onEvent === "function") onEvent(ev);
    };
    return {
      push: function (text) {
        buf += String(text || "");
        const blocks = buf.split("\n\n");
        buf = blocks.pop();
        for (const block of blocks) emit(block);
      },
      close: function () {
        if (buf.trim()) emit(buf);
        buf = "";
      },
      /** 仅测试用：把解析出来的事件收集成数组 */
      pending: function () { return buf; },
    };
  }

  // 开关：服务端控制面是**可选**路径，默认关闭（老的浏览器控制面仍是默认）。
  function serverAgentEnabled(settings) {
    return !!(settings && settings.serverAgent);
  }

  // 跑一个回合。onEvent 收每个协议事件；返回 Promise（断流/取消时 reject）。
  async function streamAgentTurn(opts) {
    const o = opts || {};
    const body = { conv: String(o.conv || ""), prompt: String(o.prompt || "") };
    if (o.summaryUpTo) body.summary_up_to = Number(o.summaryUpTo) || 0;
    if (o.regen) body.regen = true;   // 重新生成：服务端把最后一轮丢掉重跑，浏览器不用改写会话
    // 工具描述用哪种语言：目录只有服务端一份，这里只告诉它界面语言
    if (window.I18N && typeof window.I18N.getLang === "function") body.lang = window.I18N.getLang();
    // 附件只传 id：图片由服务端编码（不再把 data URL 塞进请求体，也不塞进会话 JSON）
    if (o.attachments && o.attachments.length) body.attachments = o.attachments.slice();
    // 文本附件的正文进请求体，服务端拼成围栏（与旧路径逐字一致）
    if (o.files && o.files.length) body.files = o.files.slice();
    const resp = await fetch("/api/agent/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: o.signal,
    });
    if (!resp.ok || !resp.body) {
      let detail = "HTTP " + resp.status;
      try {
        const j = await resp.json();
        if (j && j.error) detail = j.error;
      } catch (e) { /* 保持 HTTP 状态码 */ }
      throw new Error(detail);
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    const parser = createAgentStreamReader(o.onEvent);
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      parser.push(dec.decode(chunk.value, { stream: true }));
    }
    parser.close();
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.parseAgentFrame = parseAgentFrame;
  window.createAgentStreamReader = createAgentStreamReader;
  window.serverAgentEnabled = serverAgentEnabled;
  window.streamAgentTurn = streamAgentTurn;
})();
