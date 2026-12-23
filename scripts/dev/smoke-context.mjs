// 聊天页「上下文」面板场景：键盘入口、加载/摘要历史/归档、回滚确认与刷新、原文分页、
// 不可信文本只读展示、Esc 分层与焦点还原、背景点击、窄屏布局。
import { sleep } from "./smoke-lib.mjs";

async function key(cdp, sessionId, type, name, code, keyCode, modifiers = 0) {
  const params = {
    type, key: name, code, windowsVirtualKeyCode: keyCode,
    nativeVirtualKeyCode: keyCode, modifiers,
  };
  // CDP 的 keyDown 默认不带字符；原生 button 的 Enter 激活要靠 keypress（text）。
  if (name === "Enter" && type === "keyDown") {
    params.text = "\r";
    params.unmodifiedText = "\r";
  }
  await cdp.send("Input.dispatchKeyEvent", params, sessionId);
}

async function pressEscape(session) {
  const { cdp, sessionId } = session;
  await key(cdp, sessionId, "keyDown", "Escape", "Escape", 27);
  await key(cdp, sessionId, "keyUp", "Escape", "Escape", 27);
}

async function pressTab(session) {
  const { cdp, sessionId } = session;
  await key(cdp, sessionId, "keyDown", "Tab", "Tab", 9);
  await key(cdp, sessionId, "keyUp", "Tab", "Tab", 9);
}

export async function runContextPanelMode(session, args) {
  const { cdp, sessionId, evaluate, waitFor, clientErrors } = session;
  const js = async (expr) => JSON.parse(await evaluate("JSON.stringify(" + expr + ")"));
  const panelLoaded = () => waitFor(
    "(() => { const m=document.getElementById('ctxPanelMask'); return !!(m && m.querySelector('.ctxp-card') && !m.querySelector('.ctxp-loading')); })()",
    20000,
  );
  const panelClosed = () => waitFor("!document.getElementById('ctxPanelMask')", 8000);
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 1400, height: 900, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  if (!(await waitFor("!!(window.state && window.conv && window.conv() && window.ContextPanel && document.getElementById('btnCtx'))", 30000))) {
    throw new Error("上下文面板场景：聊天页或入口没就绪");
  }
  const out = { ok: true, mode: "context-panel" };

  out.entry = await js(`(() => {
    const b = document.getElementById('btnCtx');
    const p = document.getElementById('ctxPanelOpen');
    return { tag: b.tagName, text: b.textContent.trim(), title: b.title,
      aria: b.getAttribute('aria-label'), haspopup: b.getAttribute('aria-haspopup'),
      popTag: p.tagName, popText: p.textContent.trim(), popTitle: p.title,
      popAria: p.getAttribute('aria-label'), link: !!document.querySelector('link[href="/assets/chat-context.css"]') };
  })()`);

  // init.js 尾部会异步把焦点放回输入框；先等初始化完成，避免它把面板焦点抢走。
  await waitFor("document.activeElement && document.activeElement.id === 'input'", 30000);
  // 键盘 Enter 打开（原生 button 的 Enter 激活）
  await evaluate("document.getElementById('btnCtx').focus()");
  await key(cdp, sessionId, "keyDown", "Enter", "Enter", 13);
  await key(cdp, sessionId, "keyUp", "Enter", "Enter", 13);
  if (!(await panelLoaded())) throw new Error("上下文面板场景：键盘 Enter 没能打开 / 加载");
  out.focusOnOpen = await evaluate("document.activeElement && document.activeElement.id");
  out.initial = await js(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const box = document.getElementById('ctxPanel');
    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
    return {
      title: clean(document.getElementById('ctxPanelTitle').textContent),
      role: box.getAttribute('role'), modal: box.getAttribute('aria-modal'),
      labelledby: box.getAttribute('aria-labelledby'),
      summaryIds: Array.from(m.querySelectorAll('[data-summary-id]')).map((n) => n.getAttribute('data-summary-id')),
      currentId: (m.querySelector('.ctxp-card.is-current') || { getAttribute: () => null }).getAttribute('data-summary-id'),
      rollbackIds: Array.from(m.querySelectorAll('[data-rollback-id]')).map((n) => n.getAttribute('data-rollback-id')),
      rollbackEnabled: Array.from(m.querySelectorAll('[data-rollback-id]')).every((n) => !n.disabled),
      archiveRefs: Array.from(m.querySelectorAll('[data-archive-ref]')).map((n) => n.getAttribute('data-archive-ref')),
      archiveRows: Array.from(m.querySelectorAll('[data-archive-row]')).map((n) => clean(n.textContent)),
      summaryTexts: Array.from(m.querySelectorAll('[data-summary-text]')).map((n) => n.textContent),
      bodyOverflowY: getComputedStyle(m.querySelector('.ctxp-body')).overflowY,
      bodyText: clean(m.textContent).slice(0, 1200),
    };
  })()`);

  // Tab 焦点陷阱：从最后一个可聚焦按钮 Tab 应回到面板内
  await evaluate(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const closes = Array.from(m.querySelectorAll('[data-action="close"]'));
    (closes[closes.length - 1] || m.querySelector('#ctxPanelClose')).focus();
    return true;
  })()`);
  await pressTab(session);
  out.tabTrap = await js(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const a = document.activeElement;
    return { inside: !!a && m.contains(a), tag: a ? a.tagName : '', id: a ? (a.id || '') : '',
      action: a && a.getAttribute ? a.getAttribute('data-action') : null };
  })()`);

  // Esc 关闭 + 焦点还原
  await pressEscape(session);
  if (!(await panelClosed())) throw new Error("上下文面板场景：Esc 没关闭面板");
  out.afterFirstEsc = await js(`(() => ({
    activeId: document.activeElement && document.activeElement.id,
    panelGone: !document.getElementById('ctxPanelMask'),
  }))()`);

  // 从 #ctxPop 底部「摘要与归档…」进入：浮层收起；关闭后焦点回 #mCtx
  await evaluate("document.getElementById('mCtx').click()");
  if (!(await waitFor("document.getElementById('ctxPop') && !document.getElementById('ctxPop').hidden", 5000))) {
    throw new Error("上下文面板场景：#ctxPop 明细没有打开");
  }
  await evaluate("document.getElementById('ctxPanelOpen').click()");
  if (!(await panelLoaded())) throw new Error("上下文面板场景：#ctxPop 入口没能打开面板");
  out.viaPop = await js(`(() => ({
    popHidden: !!document.getElementById('ctxPop').hidden,
    panelOpen: !!document.getElementById('ctxPanelMask'),
  }))()`);
  await pressEscape(session);
  if (!(await panelClosed())) throw new Error("上下文面板场景：从浮层打开的面板 Esc 没关闭");
  out.afterPopEsc = await js(`(() => ({ activeId: document.activeElement && document.activeElement.id }))()`);

  // 重新打开，执行回滚：点第一条可选回滚 → 确认框 → 确认 → 服务端写入 → 面板 GET 刷新
  await evaluate("document.getElementById('btnCtx').click()");
  if (!(await panelLoaded())) throw new Error("上下文面板场景：再次打开失败");
  const clickedId = await evaluate(`(() => {
    const b = document.querySelector('#ctxPanelMask [data-rollback-id]');
    if (!b) return '';
    const id = b.getAttribute('data-rollback-id');
    b.click();
    return id;
  })()`);
  if (!clickedId) throw new Error("上下文面板场景：没有可回滚的历史摘要按钮");
  if (!(await waitFor("!!document.querySelector('.dlg-mask:not(#ctxPanelMask):not(#settingsMask) .dlg-tip')", 8000))) {
    throw new Error("上下文面板场景：回滚确认框没出现");
  }
  out.confirm = await js(`(() => {
    const masks = Array.from(document.querySelectorAll('.dlg-mask:not(#settingsMask)'));
    const d = masks[masks.length - 1];
    return { title: d.querySelector('.dlg-h').textContent.trim(),
      tip: d.querySelector('.dlg-tip').textContent.trim(),
      ok: d.querySelector('[data-yes]').textContent.trim(),
      cancel: d.querySelector('[data-no]').textContent.trim(),
      focusInside: d.contains(document.activeElement) };
  })()`);
  out.rollbackClick = clickedId;
  await evaluate(`(() => {
    const masks = Array.from(document.querySelectorAll('.dlg-mask:not(#settingsMask)'));
    masks[masks.length - 1].querySelector('[data-yes]').click();
    return true;
  })()`);
  const rolledBack = await waitFor(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const c = m && m.querySelector('.ctxp-card.is-current');
    return !!(c && c.getAttribute('data-summary-id') === ${JSON.stringify(clickedId)}
      && !m.querySelector('.ctxp-loading') && !document.querySelector('.dlg-mask:not(#ctxPanelMask):not(#settingsMask)'));
  })()`, 20000);
  if (!rolledBack) {
    const diag = await evaluate(`JSON.stringify({
      masks: document.querySelectorAll('.dlg-mask:not(#settingsMask)').length,
      maskInfo: Array.from(document.querySelectorAll('.dlg-mask:not(#settingsMask)')).map((m) => ({id: m.id, cls: String(m.className), text: String(m.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 160)})),
      toast: document.getElementById('toast').textContent,
      cards: Array.from(document.querySelectorAll('#ctxPanelMask [data-summary-id]')).map((n) => n.getAttribute('data-summary-id')),
      body: (document.getElementById('ctxPanelMask') || { textContent: '' }).textContent.slice(0, 400),
    })`);
    throw new Error("上下文面板场景：回滚后没有刷新到目标摘要：" + diag + " | 页面错误：" + clientErrors.slice(0, 3).join(" ; "));
  }
  await sleep(150);
  out.afterRollback = await js(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
    return {
      currentId: (m.querySelector('.ctxp-card.is-current') || { getAttribute: () => null }).getAttribute('data-summary-id'),
      summaryIds: Array.from(m.querySelectorAll('[data-summary-id]')).map((n) => n.getAttribute('data-summary-id')),
      rollbackIds: Array.from(m.querySelectorAll('[data-rollback-id]')).map((n) => n.getAttribute('data-rollback-id')),
      toast: clean(document.getElementById('toast').textContent),
      focusId: document.activeElement && document.activeElement.id,
      confirmGone: document.querySelectorAll('.dlg-mask:not(#settingsMask)').length === 1,
      currentText: clean((m.querySelector('.ctxp-card.is-current') || { textContent: '' }).textContent).slice(0, 300),
    };
  })()`);

  // 归档原文：分页加载、只当文本、不可信提示、不可执行
  const archiveRef = await evaluate(`(() => {
    const b = document.querySelector('#ctxPanelMask [data-archive-ref]');
    if (!b) return '';
    const ref = b.getAttribute('data-archive-ref');
    b.click();
    return ref;
  })()`);
  if (!archiveRef) throw new Error("上下文面板场景：没有归档「查看原文」入口");
  out.viewerLoadingText = await js(`(() => {
    const st = document.querySelector('#ctxPanelMask .ctxp-status');
    return st ? st.textContent.trim() : '';
  })()`);
  const firstPage = await waitFor("(() => { const p=document.querySelector('#ctxPanelMask .ctxp-pre'); return !!(p && p.textContent.length > 0); })()", 15000);
  if (!firstPage) throw new Error("上下文面板场景：归档原文第一页没有加载");
  const first = await js(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const p = m.querySelector('.ctxp-pre');
    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
    return {
      ref: ${JSON.stringify(archiveRef)},
      preLen: p.textContent.length,
      preSample: p.textContent.slice(0, 140),
      preEnd: p.textContent.slice(-100),
      preChildEls: p.querySelectorAll('*').length,
      imgCount: m.querySelectorAll('img').length,
      scriptCount: m.querySelectorAll('script').length,
      pwned: window.__ctxPwned === undefined ? 'undefined' : String(window.__ctxPwned),
      warning: clean(m.querySelector('.ctxp-warn') ? m.querySelector('.ctxp-warn').textContent : ''),
      loadedLine: clean(Array.from(m.querySelectorAll('.ctxp-viewer-line')).map((n) => n.textContent).join(' | ')),
      eof: clean(m.textContent).includes('已到末尾'),
      hasMore: !!m.querySelector('[data-action="load-more"]'),
      refreshHidden: !!m.querySelector('[data-action="refresh"]').hidden,
      backVisible: !!m.querySelector('[data-action="back"]'),
    };
  })()`);
  out.viewerFirst = first;
  await evaluate("document.querySelector('#ctxPanelMask [data-action=\"load-more\"]').click()");
  const allLoaded = await waitFor(`(() => {
    const p = document.querySelector('#ctxPanelMask .ctxp-pre');
    return !!(p && p.textContent.length > ${first.preLen} && !document.querySelector('#ctxPanelMask [data-action="load-more"]'));
  })()`, 15000);
  if (!allLoaded) throw new Error("上下文面板场景：加载更多没有追加到末尾");
  out.viewerAll = await js(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const p = m.querySelector('.ctxp-pre');
    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
    return {
      preLen: p.textContent.length,
      preText: p.textContent,
      preChildEls: p.querySelectorAll('*').length,
      imgCount: m.querySelectorAll('img').length,
      scriptCount: m.querySelectorAll('script').length,
      pwned: window.__ctxPwned === undefined ? 'undefined' : String(window.__ctxPwned),
      eof: clean(m.textContent).includes('已到末尾'),
      hasMore: !!m.querySelector('[data-action="load-more"]'),
      loadedText: clean(Array.from(m.querySelectorAll('.ctxp-viewer-line')).map((n) => n.textContent).join(' | ')),
    };
  })()`);

  // 返回列表：焦点回到该条「查看原文」
  await evaluate("document.querySelector('#ctxPanelMask [data-action=\"back\"]').click()");
  if (!(await waitFor("!!document.querySelector('#ctxPanelMask [data-archive-ref]') && !document.querySelector('#ctxPanelMask .ctxp-pre')", 5000))) {
    throw new Error("上下文面板场景：返回归档列表失败");
  }
  out.afterBack = await js(`(() => ({
    preGone: !document.querySelector('#ctxPanelMask .ctxp-pre'),
    focusRef: document.activeElement && document.activeElement.getAttribute
      ? document.activeElement.getAttribute('data-archive-ref') : null,
    archiveCount: document.querySelectorAll('#ctxPanelMask [data-archive-ref]').length,
  }))()`);

  // 阅读层 Esc 分层：第一次回列表，第二次关面板
  await evaluate(`(() => {
    const b = Array.from(document.querySelectorAll('#ctxPanelMask [data-archive-ref]'))
      .find((n) => n.getAttribute('data-archive-ref') === ${JSON.stringify(archiveRef)}) || document.querySelector('#ctxPanelMask [data-archive-ref]');
    b.click();
    return true;
  })()`);
  if (!(await waitFor("(() => { const p=document.querySelector('#ctxPanelMask .ctxp-pre'); return !!(p && p.textContent.length > 0); })()", 15000))) {
    throw new Error("上下文面板场景：再次打开阅读层失败");
  }
  await pressEscape(session);
  await sleep(200);
  out.layeredEsc = await js(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const a = document.activeElement;
    return {
      maskStillOpen: !!m,
      preGone: !document.querySelector('.ctxp-pre'),
      backToList: !!(m && m.querySelector('[data-archive-ref]')),
      focusRef: a && a.getAttribute ? a.getAttribute('data-archive-ref') : null,
    };
  })()`);
  await pressEscape(session);
  if (!(await panelClosed())) throw new Error("上下文面板场景：阅读层返回后 Esc 没关面板");
  out.afterSecondEsc = await js(`(() => ({ activeId: document.activeElement && document.activeElement.id }))()`);

  // 背景点击关闭（在遮罩本身 mousedown）
  await evaluate("document.getElementById('btnCtx').click()");
  if (!(await panelLoaded())) throw new Error("上下文面板场景：背景点击前打开失败");
  await evaluate(`(() => {
    const m = document.getElementById('ctxPanelMask');
    m.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    return true;
  })()`);
  if (!(await panelClosed())) throw new Error("上下文面板场景：点击背景没关闭面板");
  out.afterBackdrop = await js(`(() => ({ activeId: document.activeElement && document.activeElement.id }))()`);

  // 窄屏（390x800）：面板全宽/限高，内容可滚动
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 390, height: 800, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  await sleep(250);
  await evaluate("document.getElementById('btnCtx').click()");
  if (!(await panelLoaded())) throw new Error("上下文面板场景：窄屏打开失败");
  await sleep(250);
  out.mobile = await js(`(() => {
    const m = document.getElementById('ctxPanelMask');
    const box = document.getElementById('ctxPanel');
    const body = m.querySelector('.ctxp-body');
    const r = box.getBoundingClientRect();
    const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
    return {
      vw: window.innerWidth, vh: window.innerHeight,
      left: Math.round(r.left), top: Math.round(r.top), width: Math.round(r.width), height: Math.round(r.height),
      fitsWidth: r.left >= 0 && r.right <= window.innerWidth + 0.5,
      fitsHeight: r.top >= 0 && r.bottom <= window.innerHeight + 0.5,
      bodyOverflowY: getComputedStyle(body).overflowY,
      bodyScrollable: body.scrollHeight > body.clientHeight,
      bodyScrollHeight: body.scrollHeight, bodyClientHeight: body.clientHeight,
      text: clean(m.textContent).slice(0, 160),
    };
  })()`);
  await pressEscape(session);
  await panelClosed();
  out.mobile.focusAfterEsc = await evaluate("document.activeElement && document.activeElement.id");
  out.errors = clientErrors.slice(0, 8);
  console.log(JSON.stringify(out));
  return 0;
}
