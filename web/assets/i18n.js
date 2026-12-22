// i18n.js —— 共享界面语言（简体中文 / English）
// 说明：聊天页与控制台共用；语言存在 localStorage，聊天设置保存后同步。
(function () {
  "use strict";
  const STORE_KEY = "llama-lang";
  const EN = Object.create(null);
  let lang = "zh";

  function normalize(v) {
    return String(v || "").toLowerCase().startsWith("en") ? "en" : "zh";
  }

  function readSaved() {
    try { return normalize(localStorage.getItem(STORE_KEY)); } catch (e) { return "zh"; }
  }

  function format(text, vars) {
    if (!vars) return text;
    return String(text).replace(/\{([A-Za-z0-9_]+)\}/g, (m, k) =>
      Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m);
  }

  function t(key, vars) {
    const source = String(key == null ? "" : key);
    const text = (lang === "en" && EN[source] != null) ? EN[source] : source;
    return format(text, vars);
  }

  function register(map) {
    for (const k of Object.keys(map || {})) EN[k] = map[k];
  }

  // 已被动态接管的节点不归 apply() 管：动态文案/标题由写入方按当前语言用 t() 生成，
  // 语言切换时 renderAll()/connect() 会重写（F-01）。忙碌中的控件（disabled / .busy）
  // 同理：例如「保存中…」「摘要中…」不该被 apply 重置回静态词。
  function isDynamic(el) {
    if (el.hasAttribute("data-i18n-dynamic")) return true;
    if (el.classList && el.classList.contains("busy")) return true;
    return el.disabled === true;
  }

  function apply(root) {
    const scope = root || document;
    scope.querySelectorAll("[data-i18n]").forEach((el) => {
      if (isDynamic(el)) return;
      el.textContent = t(el.getAttribute("data-i18n"));
    });
    scope.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      if (isDynamic(el)) return;
      el.setAttribute("placeholder", t(el.getAttribute("data-i18n-placeholder")));
    });
    scope.querySelectorAll("[data-i18n-title]").forEach((el) => {
      if (isDynamic(el)) return;
      el.setAttribute("title", t(el.getAttribute("data-i18n-title")));
    });
    // 读屏器读的是 aria-label；控制台问号圈等图标按钮的可见名在 aria-label 里，
    // 必须和 title/placeholder 一样随语言重译（chat 页没有该属性，不受影响）。
    scope.querySelectorAll("[data-i18n-aria-label]").forEach((el) => {
      if (isDynamic(el)) return;
      el.setAttribute("aria-label", t(el.getAttribute("data-i18n-aria-label")));
    });
    if (document.documentElement) document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
  }

  function setLang(next, opts) {
    const value = normalize(next);
    const changed = value !== lang;
    lang = value;
    if (!opts || opts.persist !== false) {
      try { localStorage.setItem(STORE_KEY, lang); } catch (e) {}
    }
    apply(document);
    if (changed) {
      document.dispatchEvent(new CustomEvent("llama-langchange", { detail: { lang } }));
      // 外壳的原生菜单栏不归网页管，得主动告诉它换语言（浏览器里没有这个对象，静默跳过）
      try {
        const wv = window.chrome && window.chrome.webview;
        if (wv) wv.postMessage(JSON.stringify({ type: "lang", value: lang }));
      } catch (e) {}
    }
    return lang;
  }

  // 聊天页语言以服务端 settings.language 为准，并写回 localStorage —— 控制台只读
  // localStorage，不写回的话换浏览器/清站点数据后会出现「聊天英文、控制台中文」（F-06）。
  // 服务端没存过语言时保留本机已选语言（此时不覆盖 localStorage）。
  function adoptServerLang(serverLang) {
    if (serverLang) return setLang(serverLang, { persist: true });
    const saved = readSaved();
    if (saved !== lang) return setLang(saved, { persist: false });
    return lang;
  }

  function init() {
    lang = readSaved();
    apply(document);
  }

  window.addEventListener("storage", (e) => {
    if (e.key === STORE_KEY && e.newValue) setLang(e.newValue, { persist: false });
  });

  // 给同源 /api/ 请求附带语言头；后端只用于翻译错误/提示字段。
  const nativeFetch = window.fetch ? window.fetch.bind(window) : null;
  if (nativeFetch) {
    window.fetch = function (input, init) {
      let requestUrl = "";
      try {
        requestUrl = (typeof input === "string") ? input : (input && input.url) || "";
        const u = new URL(requestUrl, location.href);
        if (!(u.origin === location.origin && u.pathname.startsWith("/api/"))) {
          return nativeFetch(input, init);
        }
        const opts = Object.assign({}, init || {});
        opts.headers = new Headers((init && init.headers) ||
          (typeof Request !== "undefined" && input instanceof Request ? input.headers : undefined));
        opts.headers.set("X-Llama-Lang", lang);
        return nativeFetch(input, opts);
      } catch (e) {
        return nativeFetch(input, init);
      }
    };
  }
  document.addEventListener("DOMContentLoaded", init);

  window.I18N = {
    t, register, apply, setLang, init, adoptServerLang,
    getLang: () => lang,
    isEnglish: () => lang === "en",
    STORE_KEY,
  };
})();
