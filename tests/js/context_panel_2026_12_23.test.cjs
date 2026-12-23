// context_panel_2026_12_23.test.cjs —— 聊天页「上下文」面板：纯函数、加载/空/错误态、摘要回滚、
// 归档分页与不可信原文、Esc 分层与焦点还原。用真实 context-view.js / context-panel.js + 最小 DOM。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const { makeEnv, settle, reply, contextData, SUMMARY_META, HISTORY, ARCHIVES, allText } =
  require("../_context_panel_harness.cjs");
const PANEL_SRC = fs.readFileSync(path.join(__dirname, "..", "..", "web", "assets", "chat", "context-panel.js"), "utf8");

let passed = 0;
const failures = [];
async function check(name, fn) {
  try { await fn(); passed += 1; }
  catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}
const escKey = (doc, extra) => doc.dispatch("keydown", Object.assign({
  key: "Escape", preventDefault() {}, stopImmediatePropagation() {},
}, extra || {}));

(async function main() {
  await check("纯函数：时间（毫秒/秒）、数字、百分比、阈值、区间与截断", () => {
    const CV = makeEnv().env.ContextView;
    const d = new Date(1766500000000);
    const pad = (n) => (n < 10 ? "0" : "") + n;
    const want = d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
    assert.strictEqual(CV.formatTime(1766500000000), want);
    assert.strictEqual(CV.formatTime(1766500000), want, "Unix 秒也要能格式化（归档 created）");
    assert.strictEqual(CV.formatTime(0), "—");
    assert.strictEqual(CV.formatTime("garbage"), "—");
    assert.strictEqual(CV.formatInt(1234567), "1,234,567");
    assert.strictEqual(CV.formatInt(-1200), "-1,200");
    assert.strictEqual(CV.formatPercent(12345, 32768), "38%");
    assert.strictEqual(CV.formatPercent(1, 0), "—");
    assert.strictEqual(CV.formatThreshold(0.75), "75%");
    assert.strictEqual(CV.formatThreshold(75), "75%");
    assert.strictEqual(CV.formatRange(0, 8), "0 → 8");
    assert.strictEqual(CV.formatRange(undefined, 2), "—");
    assert.strictEqual(CV.needsCollapse("x".repeat(161), 160), true);
    assert.strictEqual(CV.needsCollapse("短", 160), false);
    assert.strictEqual(CV.clampText("x".repeat(200), 160).length, 161);
    assert.ok(CV.clampText("x".repeat(200), 160).endsWith("…"));
  });

  await check("纯函数：错误文本不泄漏堆栈；归档分页的 next_offset/eof 判定", () => {
    const CV = makeEnv().env.ContextView;
    assert.strictEqual(CV.extractError({ error: " 归档不存在或已过期 " }, 404), "归档不存在或已过期");
    assert.strictEqual(CV.extractError({}, 500), "HTTP 500");
    assert.strictEqual(CV.extractError(null, 0), "HTTP 0");
    assert.strictEqual(CV.normalizeError(new Error("回滚失败\n    at foo (bar.js:1)")), "回滚失败");
    assert.strictEqual(CV.normalizeError({ error: "后端错误" }), "后端错误");
    assert.strictEqual(CV.normalizeError("", "兜底"), "兜底");
    assert.strictEqual(CV.mergeArchiveText("ab", "cd"), "abcd");
    assert.strictEqual(CV.mergeArchiveText("", null), "");
    assert.strictEqual(CV.nextArchiveOffset({ eof: false, next_offset: 6000 }, 0), 6000);
    assert.strictEqual(CV.nextArchiveOffset({ eof: true, next_offset: 6000 }, 0), null, "eof 优先");
    assert.strictEqual(CV.nextArchiveOffset({ eof: false, next_offset: null }, 0), null);
    assert.strictEqual(CV.nextArchiveOffset({ eof: false, next_offset: 0 }, 0), null, "不前进视为结束");
    assert.strictEqual(CV.nextArchiveOffset({ eof: false, next_offset: 100 }, 6000), null, "回退 offset 不接受");
  });

  await check("纯函数：normalizeContext / summaryEntries / applyRollback", () => {
    const CV = makeEnv().env.ContextView;
    const d = CV.normalizeContext({ summaryMeta: SUMMARY_META, summaryHistory: HISTORY, archives: ARCHIVES, ctxUsed: "12", archiveEnabled: false, junk: 1 });
    assert.strictEqual(d.ctxUsed, 12);
    assert.strictEqual(d.archiveEnabled, false);
    assert.strictEqual(d.summaryHistory.length, 2);
    assert.strictEqual(CV.normalizeContext({}).archiveEnabled, null, "缺 archiveEnabled 时不显示开关状态");
    const entries = CV.summaryEntries(d);
    assert.strictEqual(entries.map((e) => e.id).join(","), "s_cur,s_1,s_2", "当前排最前，历史保持后端顺序");
    assert.strictEqual(entries[0].current, true);
    assert.strictEqual(entries[1].current, false);
    const dedup = CV.summaryEntries({ summaryMeta: SUMMARY_META, summaryHistory: [SUMMARY_META, HISTORY[0]] });
    assert.strictEqual(dedup.map((e) => e.id).join(","), "s_cur,s_1", "同 id 不重复展示");
    assert.strictEqual(CV.summaryEntries({}).length, 0);
    const merged = CV.applyRollback({ summary: "a", summaryUpTo: 8, summaryMeta: SUMMARY_META, summaryHistory: HISTORY }, {
      ok: true, summary: HISTORY[0].summary, summaryUpTo: 6, summaryMeta: HISTORY[0], summaryHistory: [HISTORY[1]],
    });
    assert.strictEqual(merged.summary, HISTORY[0].summary);
    assert.strictEqual(merged.summaryUpTo, 6);
    assert.strictEqual(merged.summaryMeta.id, "s_1");
    assert.strictEqual(merged.summaryHistory.map((h) => h.id).join(","), "s_2");
  });

  await check("打开：先加载态、role/aria、焦点进关闭钮；完成后概览/摘要/归档齐全；Esc 关闭并还原焦点", async () => {
    const { env, doc, entry, state } = makeEnv();
    state.routes = reply(200, contextData());
    entry.focus();
    entry.click();
    const mask = doc.getElementById("ctxPanelMask");
    assert.ok(mask, "打开后应有模态遮罩");
    assert.ok(allText(mask).includes("加载中…"), "打开先显示加载态");
    const box = doc.getElementById("ctxPanel");
    assert.strictEqual(box.getAttribute("role"), "dialog");
    assert.strictEqual(box.getAttribute("aria-modal"), "true");
    assert.strictEqual(box.getAttribute("aria-labelledby"), "ctxPanelTitle");
    assert.strictEqual(doc.activeElement, doc.getElementById("ctxPanelClose"), "焦点移入弹窗关闭钮");
    await settle();
    assert.strictEqual(state.calls.length, 1);
    assert.strictEqual(state.calls[0].url, "/api/agent/context?conv=c1");
    assert.strictEqual(state.calls[0].method, "GET");
    const text = allText(doc.body);
    for (const s of ["概览", "上下文占用", "~12,345 / 32,768 tokens（38%）", "阈值 75%", "保留最近 4 条消息",
      "模型：qwen3 · 语言：zh · 16 字", "当前摘要", "摘要历史", "当前", "自动（阈值触发）", "手动", "回滚到此条", "归档输出", "read_file", "ctx_aaaaaaaaaaaaaaaa"]) {
      assert.ok(text.includes(s), "缺少文案：" + s);
    }
    assert.ok(!text.includes("暂无摘要（较早对话尚未压缩）"));
    const cards = doc.querySelectorAll("[data-summary-id]");
    assert.strictEqual(cards.length, 3, "当前 + 两条历史");
    assert.strictEqual(cards[0].getAttribute("data-summary-id"), "s_cur");
    assert.ok(cards[0].classList.contains("is-current"));
    assert.strictEqual(doc.querySelectorAll("[data-rollback-id]").length, 2, "当前条不给回滚按钮");
    assert.strictEqual(doc.querySelectorAll("[data-archive-ref]").length, 2, "两条归档各有查看原文");
    const archiveRows = doc.querySelectorAll("[data-archive-row]");
    assert.deepStrictEqual(archiveRows.map((r) => r.getAttribute("data-archive-row")), ["ctx_aaaaaaaaaaaaaaaa", "ctx_bbbbbbbbbbbbbbbb"], "归档按服务端顺序（新→旧）");
    assert.ok(allText(archiveRows[0]).includes("60,000 字符") && allText(archiveRows[0]).includes("1,200 行"));
    let prevented = false;
    escKey(doc, { preventDefault() { prevented = true; } });
    assert.ok(prevented);
    assert.strictEqual(doc.getElementById("ctxPanelMask"), null, "Esc 关闭面板");
    assert.strictEqual(env.ContextPanel.isOpen(), false);
    assert.strictEqual(doc.activeElement, entry, "关闭后焦点回到入口");
  });

  await check("入口：#btnCtx title/aria 可译；#ctxPop 按钮先关浮层且关闭后焦点回 #mCtx；无会话只提示", async () => {
    const { doc, entry, ring, popBtn, state } = makeEnv();
    assert.strictEqual(entry.title, "查看摘要历史、回滚与归档原文");
    assert.strictEqual(entry.getAttribute("aria-label"), "上下文");
    assert.strictEqual(popBtn.getAttribute("aria-label"), "查看摘要历史、回滚与归档原文");
    state.routes = reply(200, contextData());
    popBtn.click();
    assert.strictEqual(state.closedPop, 1, "从明细浮层进入时先收起 #ctxPop");
    await settle();
    assert.ok(doc.getElementById("ctxPanelMask"));
    escKey(doc);
    assert.strictEqual(doc.activeElement, ring, "从浮层打开的面板关闭后回到占用环");
    const bad = makeEnv();
    bad.state.conv = null;
    bad.entry.click();
    assert.strictEqual(bad.doc.getElementById("ctxPanelMask"), null);
    assert.ok(bad.state.toast.includes("找不到这个会话"));
  });

  await check("空态：无摘要/无历史/无归档；归档关闭仍提示并展示已有列表", async () => {
    const { env, doc, entry, state } = makeEnv();
    state.routes = reply(200, { ok: true, conv: "c1", summary: "", summaryUpTo: 0, summaryMeta: null, summaryHistory: [], archives: [], ctxUsed: 0, ctxLimit: 0, sumThreshold: 0.75, sumKeep: 4, archiveEnabled: false });
    entry.click();
    await settle();
    const text = allText(doc.body);
    for (const s of ["暂无摘要（较早对话尚未压缩）", "暂无历史摘要", "暂无归档的工具输出",
      "归档当前已关闭；已有归档仍可查看原文。", "~0 / — tokens（—）"]) assert.ok(text.includes(s), "缺少空态：" + s);
    assert.strictEqual(doc.querySelectorAll("[data-rollback-id]").length, 0);
    assert.strictEqual(doc.querySelectorAll("[data-archive-ref]").length, 0);
    assert.strictEqual(env.ContextPanel.isOpen(), true);
    // 归档关闭但已有归档：仍列出并提示
    const a = makeEnv();
    a.state.routes = reply(200, contextData({ archiveEnabled: false, summaryHistory: [] }));
    a.entry.click();
    await settle();
    const t2 = allText(a.doc.body);
    assert.ok(t2.includes("归档当前已关闭；已有归档仍可查看原文。"));
    assert.strictEqual(a.doc.querySelectorAll("[data-archive-ref]").length, 2);
    assert.ok(t2.includes("暂无历史摘要"));
  });

  await check("错误态：HTTP 错误显示干净消息 + 重试；重试重新 GET；网络错误不泄漏堆栈", async () => {
    const { doc, entry, state } = makeEnv();
    let n = 0;
    state.routes = async () => {
      n += 1;
      return n === 1 ? { status: 500, body: { error: "数据库不可用" } } : { status: 200, body: contextData() };
    };
    entry.click();
    await settle();
    let text = allText(doc.body);
    assert.ok(text.includes("加载失败") && text.includes("数据库不可用"));
    assert.ok(!/at\s+\w+\s+\(/.test(text), "不能把堆栈展示出来");
    const retry = doc.querySelectorAll('[data-action="retry"]');
    assert.strictEqual(retry.length, 1);
    retry[0].click();
    await settle();
    assert.strictEqual(state.calls.length, 2);
    text = allText(doc.body);
    assert.ok(text.includes("当前摘要") && text.includes("归档输出"));
    assert.ok(!text.includes("数据库不可用"));
    const net = makeEnv();
    net.state.routes = async () => { throw new Error("Failed to fetch\n    at x (y.js:1)"); };
    net.entry.click();
    await settle();
    assert.ok(allText(net.doc.body).includes("Failed to fetch"));
    assert.ok(!allText(net.doc.body).includes("y.js:1"), "堆栈不能泄漏");
  });

  await check("刷新按钮：重取数据；刷新失败保留旧数据 + 错误条 + 重试", async () => {
    const { doc, entry, state } = makeEnv();
    let n = 0;
    state.routes = async () => {
      n += 1;
      if (n === 1) return { status: 200, body: contextData() };
      if (n === 2) return { status: 500, body: { error: "暂时不可用" } };
      return { status: 200, body: contextData({ ctxUsed: 20000 }) };
    };
    entry.click();
    await settle();
    doc.querySelector('[data-action="refresh"]').click();
    assert.ok(allText(doc.body).includes("加载中…"), "刷新时回到加载态");
    await settle();
    let text = allText(doc.body);
    assert.ok(text.includes("当前摘要") && text.includes("加载失败：暂时不可用"), "刷新失败保留原数据并提示");
    const retry = doc.querySelectorAll('[data-action="retry"]');
    assert.ok(retry.length >= 1);
    retry[0].click();
    await settle();
    text = allText(doc.body);
    assert.ok(text.includes("~20,000 / 32,768 tokens（61%）"), "重试后显示新数据");
    assert.strictEqual(state.calls.length, 3);
  });

  await check("摘要长文本折叠/展开，重绘后焦点仍在切换按钮", async () => {
    const { doc, entry, state } = makeEnv();
    const long = "很长的摘要内容".repeat(40);
    state.routes = reply(200, contextData({ summaryMeta: Object.assign({}, SUMMARY_META, { summary: long }), summaryHistory: [] }));
    entry.click();
    await settle();
    let txt = doc.querySelector("[data-summary-text]");
    assert.ok(txt.classList.contains("is-clamped"));
    let toggle = doc.querySelector("[data-expand-key]");
    assert.strictEqual(toggle.textContent, "展开全文");
    assert.strictEqual(toggle.getAttribute("aria-expanded"), "false");
    toggle.click();
    txt = doc.querySelector("[data-summary-text]");
    assert.ok(!txt.classList.contains("is-clamped"));
    assert.strictEqual(txt.textContent, long);
    toggle = doc.querySelector("[data-expand-key]");
    assert.strictEqual(toggle.textContent, "收起");
    assert.strictEqual(toggle.getAttribute("aria-expanded"), "true");
    assert.strictEqual(doc.activeElement, toggle, "展开/收起重绘后焦点回到切换钮");
    assert.ok(allText(doc.body).includes("暂无历史摘要"), "只有当前条时提示暂无历史");
  });

  await check("回滚：确认文案 → 请求在飞禁用防双击 → POST {conv,id} → 重新 GET 刷新 → toast/焦点", async () => {
    const { env, doc, entry, state } = makeEnv();
    let release = null;
    let contextCalls = 0;
    state.routes = async (url, init) => {
      if (url.startsWith("/api/agent/context")) {
        contextCalls += 1;
        if (contextCalls === 1) return { status: 200, body: contextData() };
        return { status: 200, body: contextData({ summary: HISTORY[0].summary, summaryUpTo: 6, summaryMeta: HISTORY[0], summaryHistory: [HISTORY[1]] }) };
      }
      if (url === "/api/agent/summary/rollback") {
        assert.strictEqual(init.method, "POST");
        await new Promise((resolve) => { release = resolve; });
        return { status: 200, body: { ok: true, conv: "c1", summary: HISTORY[0].summary, summaryUpTo: 6, summaryMeta: HISTORY[0], summaryHistory: [HISTORY[1]] } };
      }
      throw new Error("unexpected " + url);
    };
    entry.click();
    await settle();
    doc.querySelectorAll("[data-rollback-id]").find((b) => b.getAttribute("data-rollback-id") === "s_1").click();
    await settle();
    assert.strictEqual(state.confirm.length, 1);
    const dlg = state.confirm[0];
    assert.strictEqual(dlg.title, "回滚摘要？");
    assert.ok(dlg.body.includes("只恢复这条摘要与裁剪点"));
    assert.ok(dlg.body.includes("不会删除聊天记录"));
    assert.ok(dlg.body.includes("下一轮生效"));
    assert.strictEqual(dlg.ok, "回滚到此条");
    assert.strictEqual(state.calls.length, 2, "确认后先 POST，不提前 GET");
    assert.strictEqual(state.calls[1].method, "POST");
    assert.strictEqual(state.calls[1].url, "/api/agent/summary/rollback");
    assert.deepStrictEqual(JSON.parse(state.calls[1].body), { conv: "c1", id: "s_1" });
    assert.ok(allText(doc.body).includes("回滚中…"));
    const rbs = doc.querySelectorAll("[data-rollback-id]");
    assert.ok(rbs.length >= 1 && rbs.every((b) => b.disabled), "请求在飞时所有回滚按钮都禁用");
    rbs.forEach((b) => b.click());
    assert.strictEqual(state.calls.length, 2, "双击 / 再点不产生第二个 POST");
    assert.strictEqual(typeof release, "function", "POST 应已发出并挂起");
    release();
    await settle();
    await settle();
    assert.strictEqual(state.calls.length, 3, "成功后重新 GET context");
    assert.ok(state.calls[2].url.startsWith("/api/agent/context?conv=c1"));
    const cards = doc.querySelectorAll("[data-summary-id]");
    assert.deepStrictEqual(cards.map((c) => c.getAttribute("data-summary-id")), ["s_1", "s_2"], "面板按新数据重绘");
    assert.ok(cards[0].classList.contains("is-current"));
    assert.strictEqual(doc.querySelectorAll("[data-rollback-id]").length, 1);
    assert.ok(!allText(doc.body).includes("回滚中…"));
    assert.ok(state.toast.includes("已回滚摘要，下一轮生效"));
    assert.strictEqual(state.refreshCtx, 1);
    assert.strictEqual(doc.activeElement, doc.getElementById("ctxPanel"), "刷新后焦点仍在弹窗内");
  });

  await check("回滚：取消不发请求；409 失败 toast 并保留原数据；POST 成功但刷新失败保留已应用数据", async () => {
    const cancel = makeEnv();
    cancel.state.routes = reply(200, contextData());
    cancel.state.dialogResult = false;
    cancel.entry.click();
    await settle();
    cancel.doc.querySelector("[data-rollback-id]").click();
    await settle();
    assert.strictEqual(cancel.state.calls.length, 1, "取消后不 POST");
    assert.strictEqual(cancel.state.toast.length, 0);
    assert.strictEqual(cancel.doc.querySelectorAll("[data-summary-id]").length, 3);

    const fail = makeEnv();
    fail.state.routes = async (url) => {
      if (url.startsWith("/api/agent/context")) return { status: 200, body: contextData() };
      return { status: 409, body: { error: "摘要回滚写入失败：冲突" } };
    };
    fail.entry.click();
    await settle();
    fail.doc.querySelectorAll("[data-rollback-id]").find((b) => b.getAttribute("data-rollback-id") === "s_1").click();
    await settle();
    assert.strictEqual(fail.state.calls.length, 2);
    assert.ok(fail.state.toast.some((m) => m.includes("回滚失败：摘要回滚写入失败：冲突")));
    assert.strictEqual(fail.doc.querySelectorAll("[data-summary-id]").length, 3, "失败保留原数据");
    const rb = fail.doc.querySelectorAll("[data-rollback-id]").find((b) => b.getAttribute("data-rollback-id") === "s_1");
    assert.strictEqual(rb.disabled, false, "失败后按钮重新可用");
    assert.ok(!allText(fail.doc.body).includes("回滚中…"));

    const refreshFail = makeEnv();
    let reads = 0;
    refreshFail.state.routes = async (url) => {
      if (url.startsWith("/api/agent/context")) {
        reads += 1;
        if (reads === 1) return { status: 200, body: contextData() };
        return { status: 500, body: { error: "刷新读取失败" } };
      }
      return { status: 200, body: { ok: true, conv: "c1", summary: HISTORY[0].summary, summaryUpTo: 6, summaryMeta: HISTORY[0], summaryHistory: [HISTORY[1]] } };
    };
    refreshFail.entry.click();
    await settle();
    refreshFail.doc.querySelectorAll("[data-rollback-id]").find((b) => b.getAttribute("data-rollback-id") === "s_1").click();
    await settle();
    await settle();
    assert.ok(refreshFail.state.toast.some((m) => m.includes("回滚成功但刷新失败：刷新读取失败")));
    assert.deepStrictEqual(refreshFail.doc.querySelectorAll("[data-summary-id]").map((c) => c.getAttribute("data-summary-id")), ["s_1", "s_2"], "用回滚响应合并数据");
  });

  await check("归档原文：加载态 → 原文只作文本（不解析不执行）→ 加载更多追加 → 已到末尾 → 返回列表/焦点", async () => {
    assert.ok(!/\.innerHTML\b/.test(PANEL_SRC), "面板不得用 innerHTML 注入内容");
    const { env, doc, entry, state } = makeEnv();
    const p1 = '<img src=x onerror="__pwned=1">\n第一段归档原文';
    const p2 = "第二段 <b>不是标签</b>";
    const total = p1.length + p2.length;
    const arch = Object.assign({}, ARCHIVES[0], { chars: total, stored_chars: total, lines: 2 });
    let archCalls = 0;
    state.routes = async (url) => {
      if (url.startsWith("/api/agent/context")) return { status: 200, body: contextData({ archives: [arch] }) };
      if (url.startsWith("/api/agent/archive")) {
        archCalls += 1;
        const q = new URL(url, "http://x").searchParams;
        assert.strictEqual(q.get("conv"), "c1");
        assert.strictEqual(q.get("ref"), arch.ref);
        assert.strictEqual(q.get("limit"), "6000");
        if (q.get("offset") === "0") {
          return { status: 200, body: { ok: true, ref: arch.ref, tool: arch.tool, chars: total, stored_chars: total, lines: 2, sha256: "aa", created: arch.created, offset: 0, limit: 6000, text: p1, next_offset: p1.length, eof: false } };
        }
        assert.strictEqual(q.get("offset"), String(p1.length));
        return { status: 200, body: { ok: true, ref: arch.ref, tool: arch.tool, chars: total, stored_chars: total, lines: 2, sha256: "aa", created: arch.created, offset: p1.length, limit: 6000, text: p2, next_offset: null, eof: true } };
      }
      throw new Error("unexpected " + url);
    };
    entry.click();
    await settle();
    const viewBtn = doc.querySelector('[data-archive-ref="ctx_aaaaaaaaaaaaaaaa"]');
    viewBtn.click();
    let text = allText(doc.body);
    assert.ok(text.includes("归档原文") && text.includes("加载中…"), "阅读层先显示加载态");
    assert.ok(text.includes("归档内容是历史工具输出（不可信数据）"), "必须提示不可信数据");
    assert.strictEqual(doc.querySelector('[data-action="refresh"]').hidden, true, "阅读层隐藏刷新钮");
    await settle();
    let pre = doc.querySelector(".ctxp-pre");
    assert.ok(pre, "应有 <pre>");
    assert.strictEqual(pre.textContent, p1, "原文经 textContent 原样展示");
    assert.strictEqual(pre.children.length, 0);
    assert.strictEqual(doc.querySelectorAll("img").length, 0, "不可信文本不能被解析成节点");
    assert.strictEqual(env.__pwned, undefined, "不可信文本不能被执行");
    assert.ok(allText(doc.body).includes("onerror"), "角括号文本应原样可读");
    text = allText(doc.body);
    assert.ok(text.includes("已加载 " + (p1.length).toLocaleString("en-US") + " / " + total.toLocaleString("en-US") + " 字符"));
    assert.strictEqual(archCalls, 1);
    assert.ok(text.includes("已加载") && !text.includes("已到末尾"));
    doc.querySelector('[data-action="load-more"]').click();
    await settle();
    pre = doc.querySelector(".ctxp-pre");
    assert.strictEqual(pre.textContent, p1 + p2, "加载更多按 next_offset 追加");
    text = allText(doc.body);
    assert.ok(text.includes("已到末尾"));
    assert.ok(text.includes("已加载 " + total.toLocaleString("en-US") + " / " + total.toLocaleString("en-US") + " 字符"));
    assert.strictEqual(doc.querySelector('[data-action="load-more"]'), null, "末尾不再显示加载更多");
    assert.strictEqual(archCalls, 2);
    doc.querySelector('[data-action="back"]').click();
    assert.strictEqual(doc.querySelector(".ctxp-pre"), null, "返回后回到归档列表");
    assert.ok(doc.querySelector('[data-archive-ref="ctx_aaaaaaaaaaaaaaaa"]'));
    assert.strictEqual(doc.activeElement, doc.querySelector('[data-archive-ref="ctx_aaaaaaaaaaaaaaaa"]'), "返回列表后焦点回查看原文");
    // Esc 分层：先关阅读层，再关面板
    doc.querySelector('[data-archive-ref="ctx_aaaaaaaaaaaaaaaa"]').click();
    await settle();
    assert.ok(doc.querySelector(".ctxp-pre"));
    escKey(doc);
    assert.ok(doc.getElementById("ctxPanelMask"), "第一次 Esc 只关阅读层");
    assert.strictEqual(doc.querySelector(".ctxp-pre"), null);
    assert.ok(doc.querySelector('[data-archive-ref="ctx_aaaaaaaaaaaaaaaa"]'));
    escKey(doc);
    assert.strictEqual(doc.getElementById("ctxPanelMask"), null, "第二次 Esc 关闭面板");
    assert.strictEqual(doc.activeElement, entry);
  });

  await check("阅读层错误：保留错误信息 + 重试；重试成功显示原文；重试期间加载态", async () => {
    const { doc, entry, state } = makeEnv();
    let calls = 0;
    state.routes = async (url) => {
      if (url.startsWith("/api/agent/context")) return { status: 200, body: contextData({ archives: [ARCHIVES[0]] }) };
      calls += 1;
      if (calls === 1) return { status: 404, body: { error: "归档不存在或已过期" } };
      return { status: 200, body: { ok: true, ref: ARCHIVES[0].ref, tool: "read_file", chars: 20, stored_chars: 20, lines: 1, sha256: "aa", created: ARCHIVES[0].created, offset: 0, limit: 6000, text: "恢复后的归档原文", next_offset: null, eof: true } };
    };
    entry.click();
    await settle();
    doc.querySelector('[data-archive-ref="ctx_aaaaaaaaaaaaaaaa"]').click();
    await settle();
    let text = allText(doc.body);
    assert.ok(text.includes("原文加载失败：归档不存在或已过期"));
    assert.strictEqual(doc.querySelector('[data-action="load-more"]'), null, "出错时不显示加载更多");
    const retry = doc.querySelectorAll('[data-action="retry"]');
    assert.strictEqual(retry.length, 1);
    retry[0].click();
    assert.ok(allText(doc.body).includes("加载中…"), "重试先显示加载态");
    await settle();
    text = allText(doc.body);
    assert.ok(!text.includes("原文加载失败"));
    assert.strictEqual(doc.querySelector(".ctxp-pre").textContent, "恢复后的归档原文");
    assert.ok(text.includes("已到末尾"));
    assert.strictEqual(calls, 2);
  });

  await check("分层：上层 .dlg-mask 存在时 Esc 不关面板；移走后 Esc 正常关闭", async () => {
    const { doc, entry, state } = makeEnv();
    state.routes = reply(200, contextData());
    entry.click();
    await settle();
    const overlay = doc.createElement("div");
    overlay.className = "dlg-mask";
    doc.body.appendChild(overlay);
    escKey(doc);
    assert.ok(doc.getElementById("ctxPanelMask"), "确认框在上层时 Esc 不能关掉下面的面板");
    overlay.remove();
    escKey(doc);
    assert.strictEqual(doc.getElementById("ctxPanelMask"), null);
  });

  await check("旧会话：只有 summary/summaryUpTo、没有 summaryMeta 时仍显示「旧版摘要」且无回滚入口", async () => {
    const { doc, entry, state } = makeEnv();
    state.routes = reply(200, contextData({
      summaryMeta: null, summaryHistory: [], summary: "旧版摘要正文：约束仍在。", summaryUpTo: 5,
    }));
    entry.click();
    await settle();
    const text = allText(doc.body);
    assert.ok(text.includes("旧版摘要正文：约束仍在。"), "应显示旧摘要正文");
    assert.ok(text.includes("旧版摘要"), "来源应标为旧版摘要");
    assert.ok(text.includes("0 → 5"), "应显示旧 summaryUpTo 区间");
    const texts = doc.querySelectorAll("[data-summary-text]");
    assert.ok(texts.length >= 1 && texts[0].parentNode.classList.contains("is-current"), "旧摘要应作为当前条显示");
    assert.strictEqual(doc.querySelectorAll("#ctxPanelMask [data-rollback-id]").length, 0, "旧版摘要无回滚按钮");
    assert.ok(!text.includes("暂无摘要"), "有 summary 时不应显示空态");
  });

  await check("i18n：英文模式标题/分区/入口标题全英文；切回中文后重绘", async () => {
    const { doc, entry, state } = makeEnv();
    state.lang = "en";
    state.routes = reply(200, contextData());
    doc.dispatch("llama-langchange", {});
    assert.strictEqual(entry.title, "View summary history, rollback, and archived original output");
    assert.strictEqual(entry.getAttribute("aria-label"), "Context");
    entry.click();
    await settle();
    let text = allText(doc.body);
    for (const s of ["Context", "Overview", "Summary history", "Archived output", "Current summary",
      "Roll back to this", "View original", "Refresh", "Context usage"]) {
      assert.ok(text.includes(s), "英文缺少：" + s);
    }
    assert.ok(!text.includes("概览") && !text.includes("摘要历史"), "英文模式不应漏中文");
    state.lang = "zh";
    doc.dispatch("llama-langchange", {});
    text = allText(doc.body);
    assert.ok(text.includes("概览") && text.includes("摘要历史"), "切回中文立即重绘");
    assert.strictEqual(entry.title, "查看摘要历史、回滚与归档原文");
  });

  if (failures.length) {
    failures.forEach((f) => console.error("FAIL " + f));
    console.error("\n有断言失败（通过 " + passed + " 项）");
    process.exitCode = 1;
  } else {
    console.log("context_panel_2026_12_23: " + passed + " 项行为测试全部通过");
  }
})().catch((e) => {
  console.error("FAIL main: " + (e.stack || e.message));
  process.exitCode = 1;
});
