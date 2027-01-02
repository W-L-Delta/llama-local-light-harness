// resource-status.js —— 控制台「资源与并发」只读区
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 数据来自 /api/state.resources（ResourceGovernor 快照 + 只读 parallel 策略）；
// 本模块只读渲染，不写配置、不执行工具、不申请/释放租约。

  const RS_CLASS_LABELS = { read: "只读", write: "写", heavy: "重型" };
  const RS_SOURCE_LABELS = { tlh: "TLH", mcp: "MCP", custom: "自定义" };
  const RS_REASON_LABELS = {
    capacity: "容量不足", paused: "已暂停", closed: "已关闭", cancelled: "已取消",
    ahead: "前方有更高优先级", waiting: "等待中", admission_unavailable: "准入信息不足",
    ram: "内存", vram: "显存", disk: "磁盘",
  };
  let rsRefreshBusy = false;

  function rsNum(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  }

  function rsMs(ms) {
    const n = Number(ms);
    if (!Number.isFinite(n) || n < 0) return "—";
    if (n < 1000) return T("{n} 毫秒", { n: String(Math.round(n)) });
    return T("{n} 秒", { n: (n / 1000).toFixed(1) });
  }

  function rsAge(acquiredAt) {
    const n = Number(acquiredAt);
    if (!Number.isFinite(n) || n <= 0) return "—";
    const sec = Math.max(0, Math.floor(Date.now() / 1000 - n));
    if (sec < 60) return T("{n} 秒", { n: String(sec) });
    if (sec < 3600) return T("{n} 分钟", { n: String(Math.floor(sec / 60)) });
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    return T("{h} 小时 {m} 分", { h: String(h), m: String(m) });
  }

  function rsReason(reason) {
    const parts = String(reason || "").split("+").map((x) => x.trim()).filter(Boolean);
    if (!parts.length) return "—";
    return parts.map((part) => (RS_REASON_LABELS[part] ? T(RS_REASON_LABELS[part]) : part)).join(" + ");
  }

  function rsSetError(message) {
    const el = $("#resourceError");
    if (!el) return;
    el.textContent = message || "";
    el.hidden = !message;
    if (el.classList && typeof el.classList.toggle === "function") {
      el.classList.toggle("hidden", !message);
    }
  }

  function rsSetTable(body, emptyEl, rows, empty) {
    if (body) {
      body.innerHTML = rows;
      const table = body.closest ? body.closest("table") : null;
      if (table) table.hidden = !!empty;
    }
    if (emptyEl) {
      emptyEl.hidden = !empty;
      if (emptyEl.classList && typeof emptyEl.classList.toggle === "function") {
        emptyEl.classList.toggle("hidden", !empty);
      }
    }
  }

  function rsPoolsHtml(pools) {
    const keys = Object.keys(pools || {}).sort();
    const rows = keys.map((key) => {
      const pool = pools[key] && typeof pools[key] === "object" ? pools[key] : {};
      const capacity = rsNum(pool.capacity);
      const used = rsNum(pool.used);
      const available = pool.available !== null && pool.available !== undefined
        ? rsNum(pool.available) : Math.max(0, capacity - used);
      const waiting = pool.waiting !== null && pool.waiting !== undefined
        ? rsNum(pool.waiting) : (Array.isArray(pool.queue) ? pool.queue.length : 0);
      const leases = rsNum(pool.leases);
      const queue = Array.isArray(pool.queue) ? pool.queue.map((item) => String(item)) : [];
      const queueTitle = queue.length ? ' title="' + esc(queue.join(", ")) + '"' : "";
      return '<tr><td><code>' + esc(key) + '</code></td><td class="rs-num">' + esc(String(capacity))
        + '</td><td class="rs-num">' + esc(String(used))
        + '</td><td class="rs-num">' + esc(String(available))
        + '</td><td class="rs-num"' + queueTitle + '>' + esc(String(waiting))
        + '</td><td class="rs-num">' + esc(String(leases)) + '</td></tr>';
    });
    return { rows: rows.join(""), empty: rows.length === 0 };
  }

  function rsLeasesHtml(leases) {
    const list = Array.isArray(leases) ? leases : [];
    const rows = list.map((lease) => {
      const item = lease && typeof lease === "object" ? lease : {};
      const pool = item.bucket || item.pool || "—";
      const key = item.key ? (" / " + item.key) : "";
      return '<tr><td><code>' + esc(String(pool) + key) + '</code></td><td><code>'
        + esc(item.lease_id || "—") + '</code></td><td><code>' + esc(item.request_id || "—")
        + '</code></td><td>' + esc(item.turn_id || "—") + '</td><td>' + esc(item.agent_id || "—")
        + '</td><td>' + esc(item.priority_name || item.priority || "—") + '</td><td class="rs-num">'
        + esc(item.units !== undefined && item.units !== null ? String(item.units) : "—")
        + '</td><td>' + esc(rsAge(item.acquired_at)) + '</td><td>' + esc(rsMs(item.waited_ms))
        + '</td></tr>';
    });
    return { rows: rows.join(""), empty: rows.length === 0 };
  }

  function rsWaitingHtml(waiting) {
    const list = Array.isArray(waiting) ? waiting : [];
    const rows = list.map((entry) => {
      const item = entry && typeof entry === "object" ? entry : {};
      const pool = item.bucket || item.pool || "—";
      const key = item.key ? (" / " + item.key) : "";
      const position = item.position !== undefined && item.position !== null
        ? String(item.position) : "—";
      const timeout = item.timeout_ms !== undefined && item.timeout_ms !== null
        ? rsMs(item.timeout_ms) : "—";
      return '<tr><td class="rs-num">' + esc(position) + '</td><td><code>'
        + esc(String(pool) + key) + '</code></td><td><code>' + esc(item.request_id || "—")
        + '</code></td><td>' + esc(item.priority_name || item.priority || "—")
        + '</td><td>' + esc(rsReason(item.reason)) + '</td><td>' + esc(rsMs(item.waited_ms))
        + '</td><td>' + esc(timeout) + '</td><td>' + esc(item.turn_id || "—")
        + '</td><td>' + esc(item.agent_id || "—") + '</td></tr>';
    });
    return { rows: rows.join(""), empty: rows.length === 0 };
  }

  function rsPolicyHtml(resources) {
    const policy = resources && typeof resources === "object" ? resources.parallel : null;
    if (!policy || typeof policy !== "object" || !policy.trust_caps) {
      return '<div class="hint resource-policy-missing">'
        + esc(T("并发策略：后端未提供（旧版本或资源状态读取失败）")) + '</div>';
    }
    const trust = policy.trust_caps || {};
    const toolCaps = policy.tool_caps || {};
    const sourceCaps = policy.source_caps || {};
    const trustText = ["t1", "t2", "t3", "t4"]
      .map((key) => key.toUpperCase() + " " + String(rsNum(trust[key]))).join(" · ");
    const toolText = ["read", "write", "heavy"]
      .map((key) => T(RS_CLASS_LABELS[key] || key) + " " + String(rsNum(toolCaps[key]))).join(" · ");
    const sourceText = ["tlh", "mcp", "custom"]
      .map((key) => T(RS_SOURCE_LABELS[key] || key) + " " + String(rsNum(sourceCaps[key]))).join(" · ");
    const classes = (Array.isArray(policy.classes) ? policy.classes : []).map((key) => {
      const name = String(key || "");
      return T(RS_CLASS_LABELS[name] || name);
    }).join(" / ");
    return '<div class="resource-policy-grid">'
      + '<div><b>' + esc(T("信任档并发上限")) + '</b> <span>' + esc(trustText) + '</span></div>'
      + '<div><b>' + esc(T("每工具并发上限")) + '</b> <span>' + esc(toolText) + '</span></div>'
      + '<div><b>' + esc(T("每来源并发上限")) + '</b> <span>' + esc(sourceText) + '</span></div>'
      + '<div><b>' + esc(T("并发分类")) + '</b> <span>' + esc(classes || "—") + '</span></div>'
      + '<div class="hint">' + esc(T("并发槽位来自模型卡信任档与只读阈值；本区只读，不改变权限、审批或工具执行。")) + '</div>'
      + '</div>';
  }

  function renderResourceStatus(data) {
    const source = data && typeof data === "object" ? data
      : (typeof state !== "undefined" && state && state.data ? state.data : null);
    const resources = source && typeof source === "object" ? source.resources : null;
    const ok = !!(resources && typeof resources === "object");
    const pools = ok && resources.pools && typeof resources.pools === "object" ? resources.pools : {};
    const leases = ok && Array.isArray(resources.leases) ? resources.leases : [];
    const waiting = ok && Array.isArray(resources.waiting) ? resources.waiting : [];
    const summary = ok && resources.summary && typeof resources.summary === "object"
      ? resources.summary : {};
    const leaseCount = summary.leases !== undefined && summary.leases !== null
      ? rsNum(summary.leases) : leases.length;
    const waitingCount = summary.waiting !== undefined && summary.waiting !== null
      ? rsNum(summary.waiting) : waiting.length;

    const sumPools = $("#resourceSumPools");
    if (sumPools) sumPools.textContent = T("池：{n} 个", { n: String(Object.keys(pools).length) });
    const sumLeases = $("#resourceSumLeases");
    if (sumLeases) sumLeases.textContent = T("租约：{n}", { n: String(leaseCount) });
    const sumWaiting = $("#resourceSumWaiting");
    if (sumWaiting) sumWaiting.textContent = T("等待：{n}", { n: String(waitingCount) });

    const updated = $("#resourceUpdated");
    if (updated) {
      let time = "";
      try { time = new Date().toLocaleTimeString(); } catch (e) { time = ""; }
      updated.textContent = T("更新于 {time}", { time: time || "—" });
    }
    const hint = $("#resourceStatusHint");
    if (hint) {
      hint.textContent = ok
        ? T("只读视图：来自 /api/state.resources；默认折叠，展开或点「刷新」获取最新状态。")
        : T("资源状态不可用：后端未返回 resources（旧版本或状态读取失败）；可稍后点「刷新」重试。");
    }
    if (ok) rsSetError("");
    const policyEl = $("#resourcePolicy");
    if (policyEl) policyEl.innerHTML = rsPolicyHtml(ok ? resources : null);

    const poolView = rsPoolsHtml(pools);
    rsSetTable($("#resourcePools"), $("#resourcePoolsEmpty"), poolView.rows,
      poolView.empty || !ok);
    const leaseView = rsLeasesHtml(leases);
    rsSetTable($("#resourceLeases"), $("#resourceLeasesEmpty"), leaseView.rows,
      leaseView.empty || !ok);
    const waitingView = rsWaitingHtml(waiting);
    rsSetTable($("#resourceWaiting"), $("#resourceWaitingEmpty"), waitingView.rows,
      waitingView.empty || !ok);
    return true;
  }

  async function refreshResourceStatus() {
    const button = $("#resourceRefresh");
    if (rsRefreshBusy) return false;
    rsRefreshBusy = true;
    if (button) button.disabled = true;
    try {
      if (typeof api !== "function") throw new Error(T("刷新接口不可用"));
      const data = await api("/api/state");
      if (!data || typeof data !== "object") throw new Error(T("后端返回了非法状态"));
      if (typeof state !== "undefined" && state && typeof state === "object") state.data = data;
      rsSetError("");
      renderResourceStatus(data);
      return true;
    } catch (e) {
      const message = e && e.message ? e.message : String(e);
      rsSetError(T("资源状态刷新失败：{msg}", { msg: message }));
      return false;
    } finally {
      rsRefreshBusy = false;
      if (button) button.disabled = false;
    }
  }

  const rsRefreshEl = $("#resourceRefresh");
  if (rsRefreshEl && typeof rsRefreshEl.addEventListener === "function") {
    rsRefreshEl.addEventListener("click", function () {
      return refreshResourceStatus();
    });
  }
  const rsGroupEl = $("#resourceStatusGroup");
  if (rsGroupEl && typeof rsGroupEl.addEventListener === "function") {
    rsGroupEl.addEventListener("toggle", function () {
      if (!rsGroupEl.open) return false;
      renderResourceStatus();
      return refreshResourceStatus();
    });
  }

  window.renderResourceStatus = renderResourceStatus;
  window.refreshResourceStatus = refreshResourceStatus;
