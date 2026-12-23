(function () {
// context-view.js —— 「上下文」面板的纯展示辅助：时间/数字/区间/错误文本与视图模型。
// 不碰 DOM、不发请求；context-panel.js 负责渲染、交互与接口调用。

  function pad2(n) {
    return (n < 10 ? "0" : "") + n;
  }

  // 接受 Unix 毫秒（摘要 createdAt）或 Unix 秒（归档 created）；无效值显示破折号。
  function formatTime(value) {
    let n = Number(value);
    if (!isFinite(n) || n <= 0) return "—";
    if (n < 1e12) n *= 1000;
    const d = new Date(n);
    if (isNaN(d.getTime())) return "—";
    return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate())
      + " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }

  function formatInt(n) {
    const v = Number(n);
    if (!isFinite(v)) return "0";
    return String(Math.round(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function formatPercent(part, total) {
    const p = Number(part) || 0;
    const d = Number(total) || 0;
    if (d <= 0) return "—";
    return Math.round(Math.max(0, Math.min(1, p / d)) * 100) + "%";
  }

  // 摘要阈值配置是 0..1 的比例（0.75 → 75%）；已经写成百分数时原样取整。
  function formatThreshold(value) {
    const v = Number(value);
    if (!isFinite(v) || v <= 0) return "—";
    return Math.round(v <= 1 ? v * 100 : v) + "%";
  }

  function formatRange(from, upto) {
    const a = Number(from);
    const b = Number(upto);
    if (!isFinite(a) || !isFinite(b) || a < 0 || b < 0) return "—";
    return formatInt(a) + " → " + formatInt(b);
  }

  // 只取首行、截断、绝不带堆栈：网络错误与后端 error 都走这里。
  function normalizeError(err, fallback) {
    let msg = "";
    if (typeof err === "string") msg = err;
    else if (err && typeof err.message === "string") msg = err.message;
    else if (err && typeof err.error === "string") msg = err.error;
    msg = String(msg || "").split(/\r?\n/)[0].trim();
    if (!msg && fallback != null) msg = String(fallback);
    return msg.slice(0, 300);
  }

  function extractError(payload, status) {
    if (payload && typeof payload === "object" && typeof payload.error === "string") {
      const msg = payload.error.trim();
      if (msg) return msg.slice(0, 300);
    }
    return "HTTP " + (Number(status) || 0);
  }

  function mergeArchiveText(prev, chunk) {
    return String(prev || "") + String(chunk == null ? "" : chunk);
  }

  // 返回下一页 offset；eof、缺失/回退的 next_offset 一律视为结束。
  function nextArchiveOffset(page, prevOffset) {
    if (!page || page.eof === true) return null;
    const next = Number(page.next_offset);
    const prev = Number(prevOffset) || 0;
    if (!isFinite(next) || next <= prev) return null;
    return Math.floor(next);
  }

  function normalizeContext(raw) {
    const src = raw && typeof raw === "object" ? raw : {};
    const num = (v) => {
      const n = Number(v);
      return isFinite(n) ? n : 0;
    };
    const summaryText = typeof src.summary === "string" ? src.summary : "";
    const summaryUpTo = Math.max(0, Math.floor(num(src.summaryUpTo)));
    let meta = src.summaryMeta && typeof src.summaryMeta === "object" ? src.summaryMeta : null;
    // 旧会话只有 summary/summaryUpTo、没有 summaryMeta：合成一条只读的当前记录，
    // 让面板仍能看到旧摘要（无创建时间/模型、没有回滚入口），下次摘要后即被真实记录取代。
    if (!meta && summaryText.trim()) {
      meta = {
        id: "", from: 0, upto: summaryUpTo, summary: summaryText, createdAt: 0,
        model: "", lang: "", reason: "legacy", chars: summaryText.length, legacy: true,
      };
    }
    return {
      conv: typeof src.conv === "string" ? src.conv : "",
      summary: summaryText,
      summaryUpTo: summaryUpTo,
      summaryMeta: meta,
      summaryHistory: Array.isArray(src.summaryHistory)
        ? src.summaryHistory.filter((x) => x && typeof x === "object") : [],
      archives: Array.isArray(src.archives)
        ? src.archives.filter((x) => x && typeof x === "object" && x.ref) : [],
      ctxUsed: Math.max(0, num(src.ctxUsed)),
      ctxLimit: Math.max(0, num(src.ctxLimit)),
      sumThreshold: num(src.sumThreshold),
      sumKeep: Math.max(0, Math.floor(num(src.sumKeep))),
      archiveEnabled: typeof src.archiveEnabled === "boolean" ? src.archiveEnabled : null,
    };
  }

  // 当前摘要排最前并标 current；旧历史保持后端顺序（新的在前），同 id 去重。
  function summaryEntries(data) {
    const src = data && typeof data === "object" ? data : {};
    const out = [];
    const seen = {};
    const cur = src.summaryMeta && typeof src.summaryMeta === "object" ? src.summaryMeta : null;
    if (cur) {
      out.push(Object.assign({}, cur, { current: true, key: "cur:" + (cur.id || "meta") }));
      if (cur.id) seen["id:" + cur.id] = true;
    }
    const hist = Array.isArray(src.summaryHistory) ? src.summaryHistory : [];
    hist.forEach((item, i) => {
      if (!item || typeof item !== "object") return;
      if (item.id && seen["id:" + item.id]) return;
      out.push(Object.assign({}, item, { current: false, key: "hist:" + (item.id || i) }));
    });
    return out;
  }

  // 回滚响应合并进当前视图数据，GET 刷新失败时仍能显示服务端已确认的新摘要。
  function applyRollback(data, res) {
    const next = Object.assign({}, data || {});
    if (res && typeof res === "object") {
      if (typeof res.summary === "string") next.summary = res.summary;
      if (res.summaryUpTo != null) next.summaryUpTo = Math.max(0, Number(res.summaryUpTo) || 0);
      if (res.summaryMeta !== undefined) {
        next.summaryMeta = res.summaryMeta && typeof res.summaryMeta === "object" ? res.summaryMeta : null;
      }
      if (Array.isArray(res.summaryHistory)) next.summaryHistory = res.summaryHistory;
    }
    return next;
  }

  function needsCollapse(text, limit) {
    const max = Number(limit) > 0 ? Number(limit) : 160;
    return String(text == null ? "" : text).length > max;
  }

  function clampText(text, limit) {
    const max = Number(limit) > 0 ? Number(limit) : 160;
    const s = String(text == null ? "" : text);
    return s.length > max ? s.slice(0, max) + "…" : s;
  }

  const ContextView = {
    formatTime, formatInt, formatPercent, formatThreshold, formatRange,
    normalizeError, extractError, mergeArchiveText, nextArchiveOffset,
    normalizeContext, summaryEntries, applyRollback, needsCollapse, clampText,
  };

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.ContextView = ContextView;
})();
