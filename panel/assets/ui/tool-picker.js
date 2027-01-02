// tool-picker.js —— 控制台「自定义模式」的独立工具选择浮窗（设计 §8.3/§8.5/§8.6）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 确认只把选择回调给 tool-surface.js 的草稿；不自动 POST，保存仍由 #tsSave 负责。
(function () {
  "use strict";

  const Core = window.TLToolPickerCore;
  if (!Core) return;

  const MODE_LABEL = { standard: "标准", office: "办公", code: "代码" };
  const TIER_LABEL = { tier1: "档 1", tier2: "档 2", tier3: "档 3" };
  let session = null;
  let context = null;
  let filters = { query: "", tab: "all" };
  let openedBy = null;
  let keyListener = null;
  let bodyOverflow = "";

  function q(id) {
    return document.getElementById(id);
  }

  function escHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function setText(id, text) {
    const el = q(id);
    if (el) el.textContent = text;
  }

  function setHidden(id, hidden) {
    const el = q(id);
    if (el) el.hidden = !!hidden;
  }

  function tierLabel(tier) {
    return T(TIER_LABEL[tier] || tier);
  }

  function sourceBadge(tool) {
    const mine = Core.isCustomTool(tool);
    return '<span class="ts-pick-badge' + (mine ? " mine" : "") + '">'
      + escHtml(T(mine ? "我的工具" : "内置")) + "</span>";
  }

  function tagText(tool) {
    const tags = Core.tagList(tool);
    if (!tags.length) return T("未归入用途包");
    return tags.map((item) => T("{mode} 档 {n}", {
      mode: T(MODE_LABEL[item.mode] || item.mode), n: String(item.tier),
    })).join(" · ");
  }

  function overlapReason(pair) {
    if (!pair || !pair.reason) return T("功能有交叉");
    return T(pair.reason);
  }

  function rowHtml(tool, overlaps, trustLimits) {
    const name = String(tool.name || "");
    const title = String(tool.display_name || name);
    const desc = String(tool.desc || tool.description || "");
    const picked = session.has(name);
    const group = String(tool.exclusive_group || "").trim();
    const meta = [];
    meta.push('<span class="ts-pick-tags">' + escHtml(tagText(tool)) + "</span>");
    if (trustLimits && Object.prototype.hasOwnProperty.call(trustLimits, name)) {
      const count = Number(trustLimits[name]);
      if (Number.isFinite(count)) {
        meta.push('<span class="ts-pick-trust">'
          + escHtml(T("当前免询问 {n} 次", { n: String(count) })) + "</span>");
      }
    }
    if (group) {
      meta.push('<span class="ts-pick-group">'
        + escHtml(T("互斥组：{group}", { group: group })) + "</span>");
    }
    const notes = overlaps.filter((pair) => pair.a === name || pair.b === name).map((pair) => {
      const other = pair.a === name ? pair.b : pair.a;
      return '<div class="ts-pick-overlap">' + escHtml(T("重叠：与 {other} — {reason}", {
        other: other, reason: overlapReason(pair),
      })) + "</div>";
    }).join("");
    let html = '<div class="ts-pick-row' + (picked ? " picked" : "") + '">'
      + '<label class="ts-pick-label">'
      + '<input type="checkbox" data-ts-pick="' + escHtml(name) + '"'
      + (picked ? " checked" : "") + ">"
      + '<span class="ts-pick-main"><span class="ts-pick-titleline">'
      + '<span class="ts-pick-title">' + escHtml(title) + "</span>";
    if (title !== name) html += '<code class="ts-pick-alias">' + escHtml(name) + "</code>";
    html += sourceBadge(tool) + "</span>";
    if (desc) html += '<span class="ts-pick-desc">' + escHtml(desc) + "</span>";
    html += '<span class="ts-pick-meta">' + meta.join("") + "</span>";
    html += notes;
    html += "</span></label></div>";
    return html;
  }

  function selectedSet() {
    return new Set(session ? session.selectedNames() : []);
  }

  function visibleTools() {
    return Core.filterTools(session.tools, {
      query: filters.query, tab: filters.tab, selected: selectedSet(),
    });
  }

  function renderList(focusName, focusSearchFallback) {
    if (!session) return;
    const box = q("tsToolPickerList");
    if (!box) return;
    const visible = visibleTools();
    const overlaps = session.overlaps();
    const trustLimits = (context && context.trustLimits) || {};
    const scrollTop = box.scrollTop || 0;
    if (!visible.length) {
      box.innerHTML = '<div class="hint ts-pick-empty">'
        + escHtml(T("没有匹配的工具")) + "</div>";
    } else {
      box.innerHTML = visible.map((tool) => rowHtml(tool, overlaps, trustLimits)).join("");
    }
    box.scrollTop = scrollTop;
    let focused = false;
    if (focusName) {
      const inputs = box.querySelectorAll("input[data-ts-pick]");
      for (let i = 0; i < inputs.length; i += 1) {
        if (inputs[i].getAttribute("data-ts-pick") === focusName) {
          focused = true;
          try { inputs[i].focus(); } catch (err) { /* 焦点恢复失败不影响选择 */ }
          break;
        }
      }
    }
    if (!focused && focusName && focusSearchFallback) {
      const search = q("tsToolPickerSearch");
      if (search) { try { search.focus(); } catch (err) { /* ignore */ } }
    }
    setText("tsToolPickerCount", T("显示 {m} / 共 {n} 个", {
      m: String(visible.length), n: String(session.tools.length),
    }));
  }

  function renderSides() {
    if (!session) return;
    const picked = new Set(session.selectedNames());
    const byName = new Map();
    session.tools.forEach((tool) => { byName.set(String(tool.name || ""), tool); });
    const chip = (name) => {
      const tool = byName.get(name);
      const title = tool ? String(tool.display_name || name) : name;
      return '<span class="ts-pick-chip" title="' + escHtml(name) + '">'
        + escHtml(title) + "</span>";
    };
    const selectedBox = q("tsToolPickerSelected");
    if (selectedBox) {
      selectedBox.innerHTML = picked.size
        ? session.selectedNames().map(chip).join("")
        : '<span class="hint">' + escHtml(T("尚未选择工具")) + "</span>";
    }
    const unselectedBox = q("tsToolPickerUnselected");
    if (unselectedBox) {
      const rest = session.tools.map((tool) => String(tool.name || ""))
        .filter((name) => !picked.has(name));
      unselectedBox.innerHTML = rest.length
        ? rest.map(chip).join("")
        : '<span class="hint">' + escHtml(T("全部已选")) + "</span>";
    }
  }

  function renderSummary() {
    if (!session) return;
    const est = session.estimate();
    const ref = session.reference();
    setText("tsToolPickerStats", T("已选 {n} 个工具", { n: String(est.count) }));
    setText("tsToolPickerEstimate", T(
      "schema ≈ {chars} 字符 · 估算 ≈ {tokens} token（字符数 ÷ 3.5 向上取整）",
      { chars: String(est.chars), tokens: String(est.tokens) }));
    setText("tsToolPickerTierHint", ref.available
      ? T("当前档位参考：{tier} · {n} 个工具 · schema ≈ {chars} 字符 · 估算 ≈ {tokens} token", {
        tier: tierLabel(ref.tier), n: String(ref.count),
        chars: String(ref.chars), tokens: String(ref.tokens),
      })
      : T("当前档位参考：{tier}（缺少档位清单）", { tier: tierLabel(ref.tier) }));

    const warn = Core.warningFor(est, ref);
    const warnEl = q("tsToolPickerWarn");
    if (warnEl) {
      if (!warn) {
        warnEl.hidden = true;
        warnEl.textContent = "";
      } else {
        warnEl.hidden = false;
        warnEl.textContent = warn.kind === "over"
          ? T("已选 {n} 个工具 / schema ≈ {chars} 字符，超出当前档位参考 {tier}（{refN} 个工具 / {refChars} 字符）；弱模型可能更难选择。仍可继续，不阻止保存。", {
            n: String(est.count), chars: String(est.chars), tier: tierLabel(warn.refTier),
            refN: String(warn.refCount), refChars: String(warn.refChars),
          })
          : T("已选 {n} 个工具（schema ≈ {chars} 字符），数量较多；弱模型可能更难选择。仍可继续，不阻止保存。", {
            n: String(est.count), chars: String(est.chars),
          });
      }
    }

    const overlaps = session.overlaps();
    const overlapsEl = q("tsToolPickerOverlaps");
    if (overlapsEl) {
      if (!overlaps.length) {
        overlapsEl.hidden = true;
        overlapsEl.innerHTML = "";
      } else {
        overlapsEl.hidden = false;
        overlapsEl.innerHTML = '<div class="ts-pick-ov-head">'
          + escHtml(T("重叠提醒（可同时选择，不阻止）")) + "</div>"
          + overlaps.map((pair) => '<div class="ts-pick-ov-row">'
            + "<code>" + escHtml(pair.a) + " ↔ " + escHtml(pair.b) + "</code>"
            + "<span>" + escHtml(overlapReason(pair)) + "</span></div>").join("");
      }
    }
    renderSides();
  }

  function syncTabs() {
    const tabs = q("tsToolPickerTabs");
    if (!tabs) return;
    tabs.querySelectorAll("[data-ts-pick-tab]").forEach((btn) => {
      const on = btn.getAttribute("data-ts-pick-tab") === filters.tab;
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function focusables() {
    const dialog = q("tsToolPicker");
    if (!dialog) return [];
    const nodes = Array.from(dialog.querySelectorAll(
      'button, input, [tabindex]:not([tabindex="-1"])'));
    return nodes.filter((el) => !el.disabled && !el.hidden
      && !(el.closest && el.closest("[hidden]")));
  }

  function trapFocus(event) {
    const list = focusables();
    if (!list.length) return;
    const first = list[0];
    const last = list[list.length - 1];
    const active = document.activeElement;
    const inside = list.indexOf(active) >= 0;
    if (event.shiftKey && (!inside || active === first)) {
      event.preventDefault();
      try { last.focus(); } catch (err) { /* ignore */ }
    } else if (!event.shiftKey && (!inside || active === last)) {
      event.preventDefault();
      try { first.focus(); } catch (err) { /* ignore */ }
    }
  }

  function cancel() {
    if (session) session.cancel();
    close(true);
  }

  function confirm() {
    if (!session) return;
    const names = session.confirm();
    const callback = context && context.onConfirm;
    close(true);
    if (typeof callback === "function") callback(names);
  }

  function clearSelection() {
    if (!session) return;
    session.clear();
    renderList("", false);
    renderSummary();
  }

  function importTier() {
    if (!session) return;
    session.importTier();
    renderList("", false);
    renderSummary();
  }

  function openMyTools() {
    close(false);
    const section = q("myToolsSection");
    if (!section) return;
    let node = section;
    while (node) {
      if (node.tagName === "DETAILS" && !node.open) node.open = true;
      node = node.parentElement;
    }
    const panel = q("myToolsPanel");
    const toggle = q("myToolsToggle");
    if (panel && panel.hidden && toggle) {
      if (typeof toggle.click === "function") toggle.click();
    }
    if (typeof section.scrollIntoView === "function") {
      try { section.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (err) { /* ignore */ }
    }
    const fresh = q("myToolsNew");
    if (fresh && typeof fresh.focus === "function") {
      try { fresh.focus(); } catch (err) { /* ignore */ }
    } else if (toggle && typeof toggle.focus === "function") {
      try { toggle.focus(); } catch (err) { /* ignore */ }
    }
  }

  function onDocumentKey(event) {
    if (!session) return;
    const intent = Core.keyIntent(event);
    if (intent === "cancel") {
      event.preventDefault();
      if (typeof event.stopPropagation === "function") event.stopPropagation();
      cancel();
      return;
    }
    if (intent === "focus") trapFocus(event);
  }

  function open(options) {
    const opts = options || {};
    const mask = q("tsToolPickerMask");
    if (!mask) return false;
    if (session) close(false);
    context = opts;
    session = Core.createSession({
      tools: opts.tools, selected: opts.selected, toolTiers: opts.toolTiers,
      mode: opts.mode, tier: opts.tier,
    });
    filters = { query: "", tab: "all" };
    const search = q("tsToolPickerSearch");
    if (search && "value" in search) search.value = "";
    syncTabs();
    mask.hidden = false;
    mask.setAttribute("aria-hidden", "false");
    openedBy = (document.activeElement && document.activeElement !== document.body)
      ? document.activeElement : null;
    if (document.body && document.body.style) {
      bodyOverflow = document.body.style.overflow || "";
      document.body.style.overflow = "hidden";
    }
    keyListener = onDocumentKey;
    document.addEventListener("keydown", keyListener, true);
    renderList();
    renderSummary();
    if (search && typeof search.focus === "function") {
      try { search.focus(); } catch (err) { /* ignore */ }
    } else {
      const dialog = q("tsToolPicker");
      if (dialog && typeof dialog.focus === "function") {
        try { dialog.focus(); } catch (err) { /* ignore */ }
      }
    }
    return true;
  }

  function close(restoreFocus) {
    const mask = q("tsToolPickerMask");
    if (!session && (!mask || mask.hidden)) return;
    session = null;
    context = null;
    if (keyListener) {
      document.removeEventListener("keydown", keyListener, true);
      keyListener = null;
    }
    if (mask) {
      mask.hidden = true;
      mask.setAttribute("aria-hidden", "true");
    }
    if (document.body && document.body.style) {
      document.body.style.overflow = bodyOverflow || "";
    }
    const target = openedBy;
    openedBy = null;
    if (restoreFocus !== false && target && typeof target.focus === "function"
      && target.isConnected !== false) {
      try { target.focus(); } catch (err) { /* ignore */ }
    }
  }

  function onListChange(event) {
    if (!session) return;
    const target = event.target;
    if (!target || typeof target.getAttribute !== "function") return;
    const name = target.getAttribute("data-ts-pick");
    if (!name) return;
    session.toggle(name, !!target.checked);
    renderList(name, true);
    renderSummary();
  }

  function onSearchInput(event) {
    if (!session) return;
    const target = event.target;
    filters.query = target && "value" in target ? String(target.value || "") : "";
    renderList();
  }

  function onTabClick(event) {
    if (!session) return;
    const target = event.target;
    const btn = target && typeof target.closest === "function"
      ? target.closest("[data-ts-pick-tab]") : null;
    if (!btn) return;
    filters.tab = btn.getAttribute("data-ts-pick-tab") || "all";
    syncTabs();
    renderList();
  }

  function bindClick(id, handler) {
    const el = q(id);
    if (el) el.addEventListener("click", handler);
  }

  function init() {
    const mask = q("tsToolPickerMask");
    if (!mask) return;
    mask.setAttribute("aria-hidden", "true");
    const search = q("tsToolPickerSearch");
    if (search) search.addEventListener("input", onSearchInput);
    const tabs = q("tsToolPickerTabs");
    if (tabs) tabs.addEventListener("click", onTabClick);
    const list = q("tsToolPickerList");
    if (list) list.addEventListener("change", onListChange);
    bindClick("tsToolPickerOk", confirm);
    bindClick("tsToolPickerCancel", cancel);
    bindClick("tsToolPickerClose", cancel);
    bindClick("tsToolPickerClear", clearSelection);
    bindClick("tsToolPickerImport", importTier);
    bindClick("tsToolPickerNew", openMyTools);
    mask.addEventListener("mousedown", (event) => {
      if (event.target === mask) cancel();
    });
    const dialog = q("tsToolPicker");
    if (dialog) {
      // 弹窗内的按键不再冒泡给背景的全局快捷键/其它表单。
      dialog.addEventListener("keydown", (event) => {
        if (event.key === "Escape" || event.key === "Esc") return;
        if (typeof event.stopPropagation === "function") event.stopPropagation();
      });
    }
    document.addEventListener("llama-langchange", () => {
      if (!session) return;
      syncTabs();
      renderList();
      renderSummary();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  window.TLToolPicker = {
    open: open,
    close: cancel,
    isOpen: function () { return !!session; },
    refresh: function () {
      if (!session) return;
      syncTabs();
      renderList();
      renderSummary();
    },
  };
})();
