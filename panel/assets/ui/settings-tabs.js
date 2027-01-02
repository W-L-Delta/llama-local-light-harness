// settings-tabs.js —— 聊天设置弹窗四模块标签页（共享脚本，不在 web 体积预算内）。
// 只负责 DOM：生成标签、切换显示、保留各标签滚动位置；不读写设置、不发请求。
(function () {
  "use strict";

  var LABELS = {
    setPersonal: "个性化",
    setFiles: "文件选取",
    setDisplay: "显示设置",
    setHarness: "harness设置",
  };

  function init(root) {
    if (!root || root.querySelector(".set-tabs")) return;
    var grid = root.querySelector(".set-grid");
    if (!grid) return;
    var modules = Array.prototype.slice.call(grid.querySelectorAll(".set-mod"));
    if (!modules.length) return;
    var bar = document.createElement("div");
    bar.className = "set-tabs";
    bar.setAttribute("role", "tablist");
    bar.setAttribute("aria-label", "设置");
    bar.setAttribute("data-i18n-aria-label", "设置");
    var tabs = [];
    modules.forEach(function (panel) {
      var id = panel.id;
      if (!id) return;
      var tab = document.createElement("button");
      tab.type = "button";
      tab.className = "set-tab";
      tab.id = "setTab" + id.slice(3);
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", id);
      tab.setAttribute("data-set-tab", id);
      if (LABELS[id]) {
        tab.setAttribute("data-i18n", LABELS[id]);
        tab.textContent = LABELS[id];
      }
      bar.appendChild(tab);
      tabs.push(tab);
    });
    if (!tabs.length) return;
    grid.parentNode.insertBefore(bar, grid);
    root.classList.add("set-tabs-ready");
    modules.forEach(function (panel) {
      var index = tabs.findIndex(function (tab) { return tab.getAttribute("data-set-tab") === panel.id; });
      var tab = tabs[index];
      if (!tab) return;
      panel.setAttribute("role", "tabpanel");
      panel.setAttribute("aria-labelledby", tab.id);
    });
    var activeId = "";

    function show(id, focus) {
      var tab = tabs.find(function (item) { return item.getAttribute("data-set-tab") === id; });
      if (!tab) return;
      tabs.forEach(function (item) {
        var selected = item === tab;
        item.classList.toggle("is-active", selected);
        item.setAttribute("aria-selected", selected ? "true" : "false");
        item.tabIndex = selected ? 0 : -1;
      });
      modules.forEach(function (panel) {
        var selected = panel.id === id;
        if (!selected && panel.classList.contains("is-active")) {
          panel.dataset.tabScroll = String(panel.scrollTop || 0);
        }
        panel.classList.toggle("is-active", selected);
        panel.hidden = !selected;
        if (selected) panel.scrollTop = Number(panel.dataset.tabScroll || 0);
      });
      activeId = id;
      if (focus && tab.focus) tab.focus();
    }

    bar.addEventListener("click", function (ev) {
      var tab = ev.target && ev.target.closest ? ev.target.closest("[data-set-tab]") : null;
      if (tab) show(tab.getAttribute("data-set-tab"));
    });
    bar.addEventListener("keydown", function (ev) {
      if (["ArrowLeft", "ArrowRight", "Home", "End"].indexOf(ev.key) < 0) return;
      ev.preventDefault();
      var index = Math.max(0, tabs.findIndex(function (tab) { return tab.getAttribute("data-set-tab") === activeId; }));
      var next = index;
      if (ev.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
      else if (ev.key === "ArrowRight") next = (index + 1) % tabs.length;
      else if (ev.key === "Home") next = 0;
      else if (ev.key === "End") next = tabs.length - 1;
      show(tabs[next].getAttribute("data-set-tab"), true);
    });
    if (window.I18N) window.I18N.apply(bar);
    show(tabs[0].getAttribute("data-set-tab"), false);
  }

  window.TLHSettingsTabs = { init: init };
})();
