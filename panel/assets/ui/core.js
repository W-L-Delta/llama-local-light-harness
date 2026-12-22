// core.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  const $ = (s) => document.querySelector(s);
  const state = { data: null, selected: "base", jobTimer: null, pollTimer: null, logTimer: null, busy: false, modelsExpanded: null, applyNote: "" };

  // i18n：词表在 /assets/i18n.js（共享框架）+ /ui-assets/ui/i18n-en.js、i18n-en-console.js 与 i18n-advice.js
  // （控制台词条数据）；ui/i18n.js 只负责注册与动态文案重渲染。
  // 中文源文作 key；没有英文时回退中文。语言跟随聊天设置（localStorage）。
  const T = (s, vars) => (window.I18N ? window.I18N.t(s, vars) : String(s));

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

  const fmtGB = (bytes) => bytes ? (bytes / 1073741824).toFixed(2) + " GB" : "—";
  const fmtNum = (n) => (n === null || n === undefined) ? "—" : Number(n).toLocaleString("zh-CN");

  // 额外启动参数冲突（后端 core/extra_args.py 返回的 409）：统一成一句确认文案。
  // 注意说明「按额外启动参数传参」——launcher 把 extra_args 放最后，同名参数以它为准。
  function conflictLabel(c) {
    const raw = String((c && c.label) || "");
    if (raw.indexOf("采样 ") === 0) return T("采样 {key}", { key: raw.slice(3) });
    return T(raw);
  }

  function confirmExtraArgsConflicts(conflicts) {
    const rows = (conflicts || []).map((c) => T("{label}：卡片 {card} → 额外 {extra}", {
      label: conflictLabel(c), card: c.card || T("（开）"), extra: c.extra || T("（开）"),
    }));
    return confirm(T("额外启动参数与模型卡设置的参数冲突，将按额外启动参数传参（也可用于对照调参）：\n\n{list}\n\n继续保存并重启？",
      { list: rows.join("\n") }));
  }

  function toast(msg, isError) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.toggle("err", !!isError);
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3200);
  }

  async function api(path, opts) {
    const res = await fetch(path, opts);
    let body = {};
    try { body = await res.json(); } catch (e) { /* ignore */ }
    if (!res.ok) {
      // 带上状态码和响应体：/api/apply 的 409 冲突确认要用 body.conflicts
      const err = new Error(body.error || (res.status + " " + res.statusText));
      err.status = res.status;
      err.body = body;
      throw err;
    }
    return body;
  }

  function quantOf(file) {
    const m = String(file || "").match(/(IQ\d+_[A-Z]+|Q\d+_[A-Z]+(?:_[A-Z]+)?|Q\d+_\d|int8|fp16|F16)/i);
    return m ? m[1].toUpperCase() : "GGUF";
  }
