// i18n.js —— 控制台 i18n 逻辑：注册词表 + 语言切换后重渲染动态文案
// 说明：词条数据按主题拆到 ui/i18n-en.js（界面/外壳/模型卡/参数）、
//      ui/i18n-en-console.js（推荐/信任/沙箱/状态/日志/精调/改版）与
//      ui/i18n-advice.js（动作/提示长句），本文件不再内联词表。
//      静态 DOM 用 data-i18n / data-i18n-title / data-i18n-placeholder，
//      动态文案用 I18N.t("中文源")。语言跟随聊天设置（localStorage["llama-lang"]），
//      控制台不提供语言选择器；本页收到 storage 事件后由共享 i18n 自动切换。
(function () {
  "use strict";
  var I18N = window.I18N;
  if (!I18N) return;

  // 词条数据文件（ui.html 里先于本文件加载，纯数据挂在 window 上）
  I18N.register(window.UI_I18N_EN || {});
  I18N.register(window.UI_I18N_EN_CONSOLE || {});
  I18N.register(window.UI_I18N_EN_ASSETS || {});

  // ---- 语言初始化：本脚本在 body 末尾加载（DOM 已解析），先按 localStorage 定语言。
  //      共享 i18n 之后还会在 DOMContentLoaded 再 apply 一次，重复执行无害。
  I18N.init();

  // ---- 静态属性覆盖不到的默认文案（input 初值 / 空状态占位） ----
  var TEST_PROMPT_DEFAULTS = ["用一句话介绍你自己。", "Introduce yourself in one sentence."];

  function syncRuntimeDefaults() {
    var jobLog = document.getElementById("jobLog");
    if (jobLog && jobLog.classList.contains("empty")) jobLog.textContent = I18N.t("等待操作…");
    var testText = document.getElementById("testText");
    if (testText && testText.classList.contains("empty")) testText.textContent = I18N.t("结果会显示在这里");
    var testPrompt = document.getElementById("testPrompt");
    if (testPrompt) {
      // 只在还是默认提示语时跟着语言走，不覆盖自己改过的内容
      var cur = String(testPrompt.value || "").trim();
      if (!cur || TEST_PROMPT_DEFAULTS.indexOf(cur) >= 0) testPrompt.value = I18N.t("用一句话介绍你自己。");
    }
  }

  // ---- 语言切换后重渲染动态文案（共享 i18n 已经先 apply 了静态 DOM） ----
  function rerenderDynamic() {
    try {
      var box = document.getElementById("modelList");
      if (box) box.dataset.sig = "";        // 模型卡按文案缓存了签名，语言变了要强制重建
      if (typeof window.renderModels === "function") window.renderModels();
      // 只重绘文案：绝不能调 fillForm()——它会按服务端状态重写
      // 全部输入框，把操作者还没保存的参数（ngl / 采样 / 提示词…）整份冲掉。
      // renderFormTextsFromState 只更新 label / hint / 动态提示，不碰控件值。
      if (typeof window.renderFormTextsFromState === "function") window.renderFormTextsFromState();
      // LoRA / Skill 的全局清单与卡片选择文案由 model-assets-* 渲染；语言切换后按当前语言重绘。
      if (window.ModelAssets && typeof window.ModelAssets.refreshTexts === "function") window.ModelAssets.refreshTexts();
      // 自绘下拉的按钮文案是 <option> textContent 的快照，data-i18n 改了原生 option
      // 不会自动同步；这里重建按钮文案和已打开的菜单。
      if (window.TLSelect && typeof window.TLSelect.refreshAll === "function") window.TLSelect.refreshAll();
      if (typeof window.renderStatus === "function") window.renderStatus();
      if (typeof window.renderTrust === "function") window.renderTrust();
      // 「我的工具」列表/摘要/按钮文案由 my-tools.js 渲染，语言切换后按当前语言重绘。
      if (typeof window.refreshMyTools === "function") window.refreshMyTools();
      // 信任自动判定（#trustAuto）的文案来自服务端并在 renderTrustAuto 里按当前语言重绘；
      // 只在元素存在且 state 就绪时补一次安全调用（renderTrust 内部的调用保留，序号校验防旧回包）。
      if (typeof window.renderTrustAuto === "function" && document.getElementById("trustAuto")
          && typeof state !== "undefined" && state && state.selected) {
        var trustModels = (state.data && state.data.models) || {};
        window.renderTrustAuto(state.selected, trustModels[state.selected] || {});
      }
      // 沙箱卡动态文案（等级/降级说明）由沙箱模块的 T() 渲染；语言切换后重新拉一次状态并重绘。
      if (typeof window.loadSandbox === "function" && document.getElementById("sandboxStatus")) {
        window.loadSandbox();
      }
      if (typeof window.refreshTips === "function") window.refreshTips();
      if (typeof window.rerenderRecommendIfOpen === "function") window.rerenderRecommendIfOpen();
      if (typeof window.renderLogs === "function") window.renderLogs();
      syncRuntimeDefaults();
    } catch (e) {
      if (window.console && window.console.warn) window.console.warn("i18n: 重渲染动态文案失败", e);
    }
  }

  document.addEventListener("llama-langchange", rerenderDynamic);
  syncRuntimeDefaults();

})();

// 动作/提示长句与调参建议词条：保持拆分前的注册时机（在原 IIFE 之后，晚于 I18N.init）
I18N.register(window.UI_I18N_ADVICE || {});
