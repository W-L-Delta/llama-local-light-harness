(function () {
// agent-client.js —— 服务端控制面的浏览器客户端
//
// 浏览器 POST /api/agent/stream 启动（或重新连上）服务端后台回合，逐帧读 SSE。
// 页面刷新/网络抖动只断订阅；followAgentTurn 会用 /api/agent/attach 优先从最后收到的
// seq（since_seq）续订，缺 seq 时回退到已收到的事件数（since）。本模块只解码和传输，
// 不组装 prompt、不推导权限、不写会话。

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

  function eventSeq(ev) {
    const raw = ev && (ev.seq != null ? ev.seq : (ev.data && ev.data.seq));
    const n = Number(raw);
    return n > 0 && Math.floor(n) === n ? n : 0;
  }

  async function streamOnce(o, resume, cursor, turnId, onEvent) {
    let url = "/api/agent/stream";
    let body;
    if (resume) {
      url = "/api/agent/attach";
      body = { conv: String(o.conv || ""), turn_id: String(turnId || o.attach || "") };
      const seq = Math.max(0, Number(cursor && cursor.seq) || 0);
      if (seq > 0) body.since_seq = seq;
      else body.since = Math.max(0, Number(cursor && cursor.since) || 0);
    } else {
      body = { conv: String(o.conv || ""), prompt: String(o.prompt || "") };
      if (o.summaryUpTo) body.summary_up_to = Number(o.summaryUpTo) || 0;
      if (o.regen) body.regen = true;   // 重新生成：服务端把最后一轮丢掉重跑，浏览器不用改写会话
      // 工具描述用哪种语言：目录只有服务端一份，这里只告诉它界面语言
      if (window.I18N && typeof window.I18N.getLang === "function") body.lang = window.I18N.getLang();
      // 附件只传 id：图片由服务端编码（不再把 data URL 塞进请求体，也不塞进会话 JSON）
      if (o.attachments && o.attachments.length) body.attachments = o.attachments.slice();
      // 文本附件的正文进请求体，服务端拼成围栏（与旧路径逐字一致）
      if (o.files && o.files.length) body.files = o.files.slice();
    }
    const resp = await fetch(url, {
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
      const err = new Error(detail);
      err.status = resp.status;
      throw err;
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    const parser = createAgentStreamReader(onEvent);
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) break;
      parser.push(dec.decode(chunk.value, { stream: true }));
    }
    parser.close();
  }

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  // 跟随一个后台回合：正常结束前因网络/重载断了连接，就按最后 seq 续订（缺 seq 回退计数）。
  // 只有 turn.finished 才算完成；连续失败 4 次才向调用方报错。
  async function followAgentTurn(o) {
    let since = Math.max(0, Number(o.since) || 0);
    let lastSeq = Math.max(0, Number(o.sinceSeq) || 0);
    if (lastSeq > 0) since = lastSeq;
    let turnId = String(o.attach || "");
    let resume = !!turnId;
    let terminal = false;
    let failures = 0;
    const cursor = () => (lastSeq > 0 && lastSeq === since ? { seq: lastSeq } : { since: since });
    const deliver = (ev) => {
      since += 1;
      const seq = eventSeq(ev);
      if (seq > 0) lastSeq = seq;
      if (ev && ev.type === "turn.started" && ev.data && ev.data.turn_id) {
        turnId = String(ev.data.turn_id);
      }
      if (ev && ev.type === "turn.finished") terminal = true;
      if (typeof o.onEvent === "function") o.onEvent(ev);
    };
    for (;;) {
      const before = since;
      try {
        await streamOnce(o, resume, cursor(), turnId, deliver);
      } catch (err) {
        if (o.signal && o.signal.aborted) throw err;
        if (terminal) return;
        if (since > before) failures = 0;
        const status = Number(err && err.status) || 0;
        if (status && !(resume && status === 503)) throw err;
        if (failures >= 3) throw err;
        failures += 1;
        resume = true;
        await sleep(200 * failures);
        continue;
      }
      if (terminal) return;
      if (since > before) failures = 0;
      if (failures >= 3) throw new Error(window.I18N ? I18N.t("事件流提前结束") : "事件流提前结束");
      failures += 1;
      resume = true;
      await sleep(150 * failures);
    }
  }

  // 跑一个回合。onEvent 收每个协议事件；返回 Promise（断流/取消时 reject）。
  // follow=true（聊天页使用）会在连接意外中断后续订；调试/单测默认单次读取。
  async function streamAgentTurn(opts) {
    const o = opts || {};
    if (o.follow) return followAgentTurn(o);
    return streamOnce(o, !!o.attach,
      { since: Number(o.since) || 0, seq: Math.max(0, Number(o.sinceSeq) || 0) },
      String(o.attach || ""), o.onEvent);
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.parseAgentFrame = parseAgentFrame;
  window.createAgentStreamReader = createAgentStreamReader;
  window.streamAgentTurn = streamAgentTurn;
})();
