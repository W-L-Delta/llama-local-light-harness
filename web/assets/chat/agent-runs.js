(function () {
// agent-runs.js —— 页面重载后接回服务端仍在跑的后台回合。
// 远程回合先占一个只读的忙碌占位（不放进 core 的本地 streams 表）；当前会话真正
// 订阅时再交给 agentSend({attach})，由它恢复实时气泡、停止按钮和队列收尾。

  const runsRemote = new Map();          // conv -> 仅占位的远程回合
  const runsAttaching = new Set();       // 正在执行 attach 的会话
  let runsSyncBusy = false;
  let runsSyncAgain = false;
  let runsLastSync = 0;

  function remoteRunForConv(id) { return runsRemote.get(String(id || "")) || null; }
  function remoteRunList() { return Array.from(runsRemote.values()); }

  function runEntry(raw) {
    return {
      convId: String(raw && raw.conv || ""),
      turnId: String(raw && raw.turn_id || ""),
      model: String(raw && raw.model || ""),
      startedAt: Number(raw && raw.started_at) || 0,
      // 服务端描述给了 since_seq 就带进 attach；没有时由 agentSend/agent-client 回退 since 计数
      sinceSeq: Math.max(0, Number(raw && (raw.since_seq || raw.sinceSeq)) || 0),
      remote: true, ctrl: null, follow: true,
    };
  }

  // 页面上已从 /api/sessions 画过这一轮已落库的部分（含中间工具轮）；重连会从 0 重放
  // 整个事件缓冲，所以先只保留到最新一条 user 行为止，避免同一段回答出现两次。
  function trimPersistedTurnTail(convId) {
    const thread = document.getElementById("thread");
    const st = window.state;
    if (!thread || !st || String(st.activeConv || "") !== String(convId)) return;
    const kids = Array.from(thread.children || []);
    let lastUser = -1;
    kids.forEach((el, i) => {
      if (el.classList && el.classList.contains("row") && el.classList.contains("user")) lastUser = i;
    });
    kids.forEach((el, i) => { if (i > lastUser) el.remove(); });
  }

  async function attachRun(entry) {
    const cid = String(entry && entry.convId || "");
    if (!cid || runsAttaching.has(cid)) return false;
    if (typeof window.localStreamForConv === "function" && window.localStreamForConv(cid)) return false;
    if (!window.state || String(window.state.activeConv || "") !== cid) return false;
    runsRemote.delete(cid);
    runsAttaching.add(cid);
    try {
      if (!Math.max(0, Number(entry && entry.sinceSeq) || 0)) trimPersistedTurnTail(cid);
      const ok = await window.agentSend({ attach: entry });
      if (!ok && !(window.localStreamForConv && window.localStreamForConv(cid))) {
        entry.sinceSeq = 0;   // 未接上：下次从头重放，和裁掉的已落库尾部保持一致
        runsRemote.set(cid, entry);
      }
      return !!ok;
    } catch (e) {
      entry.sinceSeq = 0;     // 流中途失败：保留的 DOM 已裁过，下次从 0 重放避免丢事件
      if (!(window.localStreamForConv && window.localStreamForConv(cid))) runsRemote.set(cid, entry);
      return false;
    } finally {
      runsAttaching.delete(cid);
      if (typeof window.renderConvs === "function") window.renderConvs();
      if (typeof window.refreshBusyUI === "function") window.refreshBusyUI();
    }
  }

  function ensureCurrentRun() {
    const st = window.state;
    if (!st || !st.activeConv) return;
    const cid = String(st.activeConv);
    if (typeof window.localStreamForConv === "function" && window.localStreamForConv(cid)) {
      runsRemote.delete(cid);
      return;
    }
    const entry = runsRemote.get(cid);
    if (entry && !runsAttaching.has(cid)) void attachRun(entry);
  }

  async function syncAgentRuns(opts) {
    if (!window.state || typeof window.apiPost !== "function") return;
    if (runsSyncBusy) { runsSyncAgain = true; return; }
    const force = !!(opts && opts.force);
    if (!force && Date.now() - runsLastSync < 1200) return;
    runsSyncBusy = true;
    try {
      const res = await window.apiPost("/api/agent/runs", {});
      const list = res && Array.isArray(res.runs) ? res.runs : [];
      const ids = new Set(list.map((r) => String(r && r.conv || "")));
      let gone = false, changed = false;
      for (const cid of Array.from(runsRemote.keys())) {
        if (!ids.has(cid)) { runsRemote.delete(cid); gone = changed = true; }
      }
      for (const raw of list) {
        const cid = String(raw && raw.conv || "");
        if (!cid) continue;
        if (typeof window.localStreamForConv === "function" && window.localStreamForConv(cid)) {
          runsRemote.delete(cid);
          continue;
        }
        if (runsAttaching.has(cid)) continue;
        const old = runsRemote.get(cid);
        if (old && old.turnId === String(raw.turn_id || "")) continue;
        runsRemote.set(cid, runEntry(raw));
        changed = true;
      }
      if (gone) {
        try { await window.loadState({ preserveActive: true }); } catch (e) { /* 下一拍再对账 */ }
        if (typeof window.renderConvs === "function") window.renderConvs();
        if (typeof window.renderChat === "function") window.renderChat({ noScroll: true });
        if (typeof window.refreshCtx === "function") window.refreshCtx();
      } else if (changed && typeof window.renderConvs === "function") {
        // 没有变化就不重建侧栏：空闲低频轮询不能每拍替换焦点所在的会话行。
        window.renderConvs();
      }
      if (typeof window.refreshBusyUI === "function") window.refreshBusyUI();
      ensureCurrentRun();
    } catch (e) {
      /* 面板暂时不可达：保留现有占位，下一拍再试 */
    } finally {
      runsSyncBusy = false;
      runsLastSync = Date.now();
      if (runsSyncAgain) { runsSyncAgain = false; setTimeout(() => { void syncAgentRuns({ force: true }); }, 0); }
    }
  }

  // 启动时调用一次：没有活跃回合但可能是「加载状态时刚好跑完」的竞态，再取一次会话。
  async function initAgentRuns() {
    if (runsSyncBusy) return;
    await syncAgentRuns({ force: true });
    if (!runsRemote.size && !runsAttaching.size) {
      try { await window.loadState({ preserveActive: true }); } catch (e) { /* 保留首屏数据 */ }
      if (typeof window.renderConvs === "function") window.renderConvs();
      if (typeof window.renderChat === "function") window.renderChat({ noScroll: true });
    }
    ensureCurrentRun();
  }

  function agentAfterRender() { ensureCurrentRun(); }

  setInterval(() => {
    if (document.visibilityState === "hidden") return;
    if (runsRemote.size || runsAttaching.size) void syncAgentRuns({ force: true });
  }, 2000);
  // 页面可见时无条件低频对账：别的窗口新开的回合、本地续传失败后服务端仍在跑的回合，
  // 没有本地占位也要能被发现/attach；隐藏时不轮询，有占位时仍由 2s 快轮询跟进。
  const RUNS_IDLE_POLL_MS = 4000;
  setInterval(() => {
    if (document.visibilityState === "hidden") return;
    if (runsRemote.size || runsAttaching.size) return;
    void syncAgentRuns({ force: true });
  }, RUNS_IDLE_POLL_MS);
  window.addEventListener("focus", () => {
    void syncAgentRuns({ force: true });
  });

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.remoteRunForConv = remoteRunForConv;
  window.remoteRunList = remoteRunList;
  window.syncAgentRuns = syncAgentRuns;
  window.initAgentRuns = initAgentRuns;
  window.agentAfterRender = agentAfterRender;
  window.attachAgentRun = attachRun;
})();
