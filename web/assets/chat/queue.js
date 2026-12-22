(function () {
// queue.js —— 提前布置任务：AI 还在回答时先排队，本轮结束后按顺序自动发送
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // 被「停止 / 请求失败」暂停的状态存在 conv.queuePaused（随会话落盘），刷新后仍暂停；
  // 队列本身仍在，点 ▶ 可以继续。
  // 正在等待 send() 返回的队列发送：防止「立即发送」按钮和自动发送同时出队两条
  let queueSending = false;

  // 按会话 id 找会话。队列必须操作「排队时那个会话」：以前 queueAfterTurn 用当前
  // 选中的会话，操作者中途切走后会拿错会话的队列、甚至把 A 的排队消息发到 B。
  function convById(id) {
    const want = String(id || "");
    if (!want || !state || !Array.isArray(state.workspaces)) return null;
    for (const w of state.workspaces) {
      const hit = (w.convs || []).find((c) => c && c.id === want);
      if (hit) return hit;
    }
    return null;
  }
  function convForQueue(convId) {
    return convId ? convById(convId) : conv();
  }

  function queueList(convId) {
    const c = convForQueue(convId);
    return c && Array.isArray(c.queue) ? c.queue : [];
  }

  function queueCount(convId) { return queueList(convId).length; }

  function queuePaused(convId) {
    const c = convForQueue(convId);
    return !!(c && c.queuePaused);
  }

  function queueSetPaused(on, convId) {
    const c = convForQueue(convId);
    if (!c) return;
    c.queuePaused = !!on;
    save();
    renderQueue();
  }

  function queueEnqueue(text) {
    const c = conv();
    const body = String(text || "").trim();
    if (!c || !body) return false;
    c.queue = queueList().concat([{
      id: "q" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
      text: body.slice(0, 20000),
      at: Date.now(),
    }]);
    c.queuePaused = false;
    save();
    renderQueue();
    return true;
  }

  function queueRemove(id, convId) {
    const c = convForQueue(convId || (conv() && conv().id));
    if (!c) return;
    c.queue = queueList(c.id).filter((it) => it && it.id !== id);
    if (!c.queue.length) c.queuePaused = false;
    save();
    renderQueue();
  }

  function queueTakeNext(convId) {
    const c = convForQueue(convId);
    if (!c) return null;
    const list = queueList(c.id).slice();
    if (!list.length) return null;
    const item = list.shift();
    c.queue = list;
    if (!list.length) c.queuePaused = false;
    save();
    renderQueue();
    return item;
  }

  // 发送失败 / 早退：把条目放回队首（保留原 id），等点 ▶ 或下一轮再发。
  // 以前 queueTakeNext 先出队再 send，send 的早退路径会把它静默丢掉。
  function queueRestoreFront(convId, item) {
    const c = convForQueue(convId);
    if (!c || !item) return;
    const list = queueList(c.id);
    if (list.some((x) => x && x.id === item.id)) { renderQueue(); return; }
    c.queue = [item].concat(list);
    save();
    renderQueue();
  }

  // 现在就把下一条发出去（点 ▶，或上一轮正常结束后自动调用）。
  // 返回 Promise<boolean>：true = 这一轮真的开始了（条目已被消费）。
  async function queueStartNext(opts) {
    const convId = (opts && opts.convId) ? String(opts.convId)
      : ((conv() && conv().id) || "");
    if (queueSending) return false;
    if (typeof window.convBusy === "function" && window.convBusy(convId)) return false;
    if (!convId || !convById(convId)) return false;
    // 不在当前会话的队列不自动发：否则回答会跑到另一个会话里（串会话）
    if (!conv() || conv().id !== convId) return false;
    if (!modelId) {
      toast(I18N.t("模型还没连上，稍后再试"));
      return false;
    }
    const item = queueTakeNext(convId);
    if (!item) return false;
    queueSetPaused(false, convId);
    queueSending = true;
    try {
      // send 的早退（连不上模型 / 换模型弹窗被取消 / 准备失败）都会返回 false：
      // 这时条目要放回队列并暂停，不能静默消失。
      const started = await send({ text: item.text, fromQueue: true, convId });
      if (!started) {
        queueRestoreFront(convId, item);
        queueSetPaused(true, convId);
        toast(I18N.t("这条排队消息没有发出去，已放回队列"));
        return false;
      }
      return true;
    } catch (e) {
      // send 自己兜住了大部分错误；真抛出来时也不能把条目弄丢
      queueRestoreFront(convId, item);
      queueSetPaused(true, convId);
      toast(I18N.t("这条排队消息没有发出去，已放回队列"));
      return false;
    } finally {
      queueSending = false;
    }
  }

  // 本轮结束后的钩子：被停止/失败 → 暂停；正常结束 → 自动发下一条。
  // convId 必须是「刚结束的这一轮所属会话」：操作者中途切走后不能再按当前会话找队列。
  function queueAfterTurn(aborted, convId, failed) {
    const cid = String(convId || (conv() && conv().id) || "");
    if (!cid) return;
    if (!queueCount(cid)) return;
    if (aborted || failed) {
      queueSetPaused(true, cid);   // 停止/失败都不继续自动发下一条
      return;
    }
    if (queuePaused(cid)) return;
    // 已经切到别的会话：不自动发（回答会落在看不见的会话里），但要把目标会话的
    // 队列标成「已暂停」并持久化（queuePaused 是会话元数据，save() 会写全部会话；
    // 切回时 renderQueue 即可显示「已暂停」）。仍不自动发送，消息与顺序不变。
    if (!conv() || conv().id !== cid) {
      queueSetPaused(true, cid);
      return;
    }
    setTimeout(() => {
      const busyHere = typeof window.convBusy === "function" && window.convBusy(cid);
      if (!busyHere && queueCount(cid) && !queuePaused(cid) && conv() && conv().id === cid) {
        queueStartNext({ convId: cid }).catch(() => {});
      }
    }, 200);
  }

  function renderQueue() {
    const dock = $("queueDock");
    if (!dock) return;
    const list = queueList();
    if (!list.length) {
      dock.hidden = true;
      dock.innerHTML = "";
      return;
    }
    dock.hidden = false;
    const paused = queuePaused();
    const busyHere = typeof window.activeConvBusy === "function" && window.activeConvBusy();
    const head = '<div class="qhead">' +
      '<span class="qcount">' + esc(I18N.t("队列 {n} 条", { n: list.length })) + '</span>' +
      (paused ? '<span class="qpaused">' + esc(I18N.t("已暂停")) + '</span>' : '') +
      '<span class="spacer"></span>' +
      '<button type="button" class="qgo" title="' + esc(I18N.t("立即发送下一条")) + '"' +
      (busyHere ? " disabled" : "") + '>' + (busyHere ? "…" : "▶") + "</button></div>";
    const rows = list.map((it) =>
      '<div class="qrow" data-qid="' + esc(it.id) + '">' +
      '<span class="qtext" title="' + esc(it.text) + '">' + esc(it.text) + "</span>" +
      '<button type="button" class="qx" title="' + esc(I18N.t("移除")) + '">×</button></div>').join("");
    dock.innerHTML = head + '<div class="qlist">' + rows + "</div>";
    const go = dock.querySelector(".qgo");
    if (go) {
      go.addEventListener("click", () => {
        queueSetPaused(false);
        queueStartNext().catch(() => {});
      });
    }
    dock.querySelectorAll(".qx").forEach((btn) => {
      btn.addEventListener("click", () => {
        const row = btn.closest(".qrow");
        if (row) queueRemove(row.getAttribute("data-qid"));
      });
    });
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.queueEnqueue = queueEnqueue;
  window.queueRemove = queueRemove;
  window.queueStartNext = queueStartNext;
  window.queueAfterTurn = queueAfterTurn;
  window.queueCount = queueCount;
  window.queuePaused = queuePaused;
  window.queueSetPaused = queueSetPaused;
  window.queueRestoreFront = queueRestoreFront;
  window.convById = convById;
  window.renderQueue = renderQueue;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "queueSending", {
    get: () => queueSending, set: (v) => { queueSending = v; }, configurable: true,
  });
})();
