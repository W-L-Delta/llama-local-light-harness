(function () {
// core.js —— 对话页核心：状态/流登记/主题外观/网络/基础工具（markdown、弹窗已拆到独立模块）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的显式 import 图。

  const $ = (id) => document.getElementById(id);
  const CACHE_KEY = "llama-chat-cache-v3";
  // 新账户 / 「恢复默认」的默认外观：白色主题 + 蓝色强调色。
// 空串是「未设置」的哨兵值，真正渲染时由 skins.js / 设置弹窗回落到这两个常量。
const DEFAULT_THEME = "#ffffff";
const DEFAULT_ACCENT = "#4d6aff";

const DEF_SETTINGS = { base: "http://127.0.0.1:8080",
                         system: "", temp: 0.7, topp: 0.8, showSpaces: true, textOutline: false, skin: "auto", accent: "", accentColor: "", background: "", trustSig: "", userName: "", userAvatar: "", rootWorkspace: "", language: "zh", scrollAfterReply: "bottom", stream: true,   // bottom=滚到回答最底 / top=滚到回答开头；stream=流式传输；textOutline=背景图文字淡轮廓
                         // buildSystem 显式接管（高级）：开启后完全替换内置组装，保存时会弹警告
                         sysOverride: false, sysOverrideText: "" };

  const uid = () => Math.random().toString(36).slice(2, 10);
  let state = null, modelId = "", ctrl = null;
  // 会话级流：多条会话可以同时有模型在回答；单实例和“同一模型”由前端准入规则拦截。
  const streams = new Map();
  function findConv(id) {
    const want = String(id || "");
    if (!want || !state || !Array.isArray(state.workspaces)) return null;
    for (const w of state.workspaces) {
      const hit = (w.convs || []).find((c) => c && String(c.id) === want);
      if (hit) return hit;
    }
    return null;
  }
  function localStreamForConv(id) { return streams.get(String(id || "")) || null; }
  function streamForConv(id) {
    return localStreamForConv(id)
      || (typeof window.remoteRunForConv === "function" ? window.remoteRunForConv(id) : null)
      || null;
  }
  function convBusy(id) { return !!streamForConv(id); }
  function activeConvId() {
    try {
      const c = window.conv && window.conv();
      return c ? String(c.id) : "";
    } catch (e) { return ""; }
  }
  function activeStream() {
    const id = activeConvId();
    return id ? streamForConv(id) : null;
  }
  function activeConvBusy() { return !!activeStream(); }
  function anyStreaming() { return streams.size > 0; }
  function syncStreamMirror() {
    const s = activeStream();
    ctrl = s ? s.ctrl : null;
    streamingConv = s ? s.convId : null;
  }
  function loadedModelIds() {
    const set = new Set();
    const cfg = window.poolCfg || {};
    if (cfg.enabled) {
      // 常驻模式下“加载好了”以实例真的在跑为准；/v1/models 只覆盖当前一个端口，
      // 不能拿它当全局已加载集合。
      Object.keys(cfg.instances || {}).forEach((role) => {
        const inst = cfg.instances[role];
        if (!inst || !inst.running) return;
        const hit = (window.modelCatalog || []).find((m) => m && m.role === role);
        if (hit && hit.id) set.add(String(hit.id));
      });
      return set;
    }
    if (window.loadedIds && typeof window.loadedIds.forEach === "function") {
      window.loadedIds.forEach((id) => { if (id) set.add(String(id)); });
    }
    return set;
  }
  // 一个模型能同时回答几个会话 = 卡上的并行槽（-np / --parallel）；上限对齐服务端 SSE 8 路。
  function modelParallel(alias) {
    const hit = (window.modelCatalog || []).find((m) => m && String(m.id) === String(alias));
    const n = Number(hit && hit.parallel) || 1;
    return Math.max(1, Math.min(8, n));
  }
  function canStartTurn(convId) {
    const cid = String(convId || activeConvId());
    const c = findConv(cid);
    if (!c) return { ok: false, reason: "no-conv", message: I18N.t("找不到这个会话") };
    const target = String(c.model || window.modelId || "");
    if (!target) return { ok: false, reason: "no-model", message: I18N.t("模型还没选") };
    if (convBusy(cid)) return { ok: false, reason: "busy", message: I18N.t("这个会话正在回答") };
    const others = Array.from(streams.values())
      .concat(typeof window.remoteRunList === "function" ? window.remoteRunList() : [])
      .filter((s) => String(s.convId) !== cid);
    if (!others.length) return { ok: true, model: target };
    const loaded = loadedModelIds();
    const slots = modelParallel(target);
    const sameBusy = others.filter((s) => String(s.model || "") === target).length;
    if (loaded.has(target)) {
      // 同一模型：并行槽 > 1 时允许另一个会话同时用它回答；只有占满槽位才拦。
      if (sameBusy >= slots) {
        const message = slots > 1
          ? I18N.t("这个模型的并发槽已满（{n} 个会话正在回答）：请等一个会话结束，或到控制台把「并发槽」调大后再发。", { n: slots })
          : I18N.t("这个模型正在另一个会话回答：请等它结束或换一个已加载的模型再发；打字不受影响。");
        return { ok: false, reason: "model-full", message };
      }
      return { ok: true, model: target };
    }
    if (loaded.size <= 1) {
      return { ok: false, reason: "single-model",
        message: I18N.t("当前只有一个模型在加载：可以先打字，但不能在另一个会话同时发送；请等它回答完，或在控制台再加载一个模型。") };
    }
    return { ok: false, reason: "not-loaded",
      message: I18N.t("所选模型还没加载：可以先打字，但另一个会话还在回答时不能发送。") };
  }
  function registerStream(convId, entry) {
    const key = String(convId || "");
    if (!key || !entry) return null;
    const item = Object.assign({ convId: key, follow: true }, entry);
    streams.set(key, item);
    syncStreamMirror();
    try { if (typeof window.refreshBusyUI === "function") window.refreshBusyUI(); } catch (e) {}
    try { if (typeof window.renderConvs === "function") window.renderConvs(); } catch (e) {}
    return item;
  }
  function unregisterStream(convId, ownerCtrl) {
    const key = String(convId || "");
    const cur = streams.get(key);
    if (!cur) return;
    if (ownerCtrl && cur.ctrl !== ownerCtrl) return;
    streams.delete(key);
    syncStreamMirror();
    try { if (typeof window.discardThreadCache === "function") window.discardThreadCache(key); } catch (e) {}
    try { if (typeof window.refreshBusyUI === "function") window.refreshBusyUI(); } catch (e) {}
    try { if (typeof window.renderConvs === "function") window.renderConvs(); } catch (e) {}
  }
  // 服务地址在运行期算：单实例＝面板报告的 server.base，常驻＝本会话模型所在实例的端口。
  // 以前把 base 存进 settings 并落盘，换个端口/关掉常驻后就成了死地址。
  let panelBase = DEF_SETTINGS.base;
let accentCustom = false;      // 默认主题色是否手选过
let accentColorCustom = false; // 默认强调色是否手选过

function currentAccent() {
  const v = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
  return /^#[0-9a-f]{6}$/i.test(v) ? v : "#4c8dff";
}

// 把外观设置交给皮肤引擎（它在另一个 script 作用域里）
function syncSkinCfg() {
  const st = state && state.settings ? state.settings : {};
  // skinCfg = 设置里的默认主题色；themeCfg = 每个模型卡自己的主题色/背景
  // accent = 默认主题色；accentColor = 默认强调色
  // accent = 默认主题色；accentColor = 默认强调色；background = 全局默认聊天背景的 rev（空=无）
  window.__skinCfg = { accent: st.accent || "", accentColor: st.accentColor || "", background: st.background || "" };
  // 聊天页的 state 是「会话文档」，不含模型外观；只有带 modelLook 时才覆盖
  if (state && state.modelLook) window.__themeCfg = state.modelLook;
  if (typeof window.__skinRefresh === "function") window.__skinRefresh();
  if (typeof window.__themeRefresh === "function") window.__themeRefresh();
}

// 模型卡主题色/背景在面板 sidecar 里，单独拉一次（很小的 JSON）
async function loadModelLook() {
  try {
    const look = await apiGet("/api/model-look");
    if (look && typeof look === "object" && look.entries) {
      // 新形状：{entries: {role: {theme,accent,bg}}, aliases: {id/alias: role}}
      window.__themeCfg = look.entries;
      window.__themeAlias = look.aliases || {};
    } else if (look && typeof look === "object") {
      window.__themeCfg = look;          // 旧形状兜底
      window.__themeAlias = {};
    }
  } catch (e) { /* 面板没起来就先不套自定义主题 */ }
  if (typeof window.__themeRefresh === "function") window.__themeRefresh();
}
  let streamingConv = null;   // 正在流式输出的会话 id
  let saveTimer = null, dirty = false;

  // ---------------- 工具 ----------------
  function toast(text) {
    const t = $("toast");
    t.textContent = text; t.classList.add("on");
    clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 2200);
  }
  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  // ---- 键盘可访问性（P2-13）----
  // 会话/工作区/权限菜单这些「伪按钮」是 div/span：只有 click 的话键盘操作者根本到不了。
  // 统一用这个绑定：Tab 能聚焦（调用方加 tabindex/role），Enter/Space 等同点击。
  function isActivateKey(e) {
    return e.key === "Enter" || e.key === " " || e.key === "Spacebar"
      || e.keyCode === 13 || e.keyCode === 32;
  }
  function bindActivate(el, fn) {
    if (!el) return;
    el.addEventListener("click", (ev) => fn(ev));
    el.addEventListener("keydown", (ev) => {
      // 子元素（行内的重命名/删除）自己的键盘事件不在这里重复触发
      if (ev.target !== el || !isActivateKey(ev)) return;
      ev.preventDefault();
      fn(ev);
    });
  }
  // ---- 数学公式：$...$ 行内，$$...$$ 块级 ----
  const MATH_ENTITIES = { "&lt;": "<", "&gt;": ">", "&amp;": "&", "&quot;": '"', "&#39;": "'" };
  function unescMath(t) {
    return t.replace(/&lt;|&gt;|&amp;|&quot;|&#39;/g, (m) => MATH_ENTITIES[m]);
  }
  function renderMath(tex, display) {
    if (!window.katex) return null;
    try {
      return window.katex.renderToString(unescMath(tex), {
        displayMode: !!display, throwOnError: false, strict: false,
      });
    } catch (e) { return null; }
  }
  function stashMath(h, stash) {
    // 块级优先，避免 $$..$$ 被行内规则先吃掉
    h = h.replace(/\$\$([\s\S]+?)\$\$/g, (all, tex) => {
      const html = renderMath(tex, true);
      return html ? stash(html) : all;
    });
    // 行内：开头 $ 后不是数字/空白，结尾 $ 前不是空白，结尾后不跟数字（避开 $5 这种金额）
    // 行内：$ 后不能是空白、$ 前不能是空白；结尾后不跟数字（避开 $5 这种金额）。
    // 注意：不能要求开头不是数字，否则 "$1 + x + \frac{...}$" 这种公式会被漏掉，
    // 所以改成在回调里排除「纯金额」的情况。
    // 旧 WebKit 兼容（P2-14）：这里原来用正则后顾断言（lookbehind），Safari 16.4 之前的
    // WebKit / 老 WebKitGTK 在解析期就会抛 SyntaxError，整个脚本不执行。改成等价的
    // 「正文至少一个字符、且最后一个字符不是空白」的前瞻写法，不依赖后顾断言。
    h = h.replace(/(^|[^\\$])\$(?!\s)([^$\n]*?[^$\n\s])\$(?!\d)/g,
      (all, pre, tex) => {
        if (/^\d[\d.,]*\s*$/.test(tex)) return all;   // $5 / $1,200 当金额，不渲染
        if (/^[A-Za-z_][A-Za-z0-9_]*:?$/.test(tex)) return all;   // $PATH: 这类环境变量
        const html = renderMath(tex, false);
        return html ? pre + stash(html) : all;
      });
    return h;
  }

  // 思考过程块的 HTML（Markdown + 公式）
  function buildThink(text) {
    return '<details class="think"><summary>' + esc(I18N.t("思考过程（{n} 字）", { n: text.length })) + '</summary><div class="body">'
      + md(text) + '</div></details>';
  }

  // 模型经常直接输出裸 LaTeX（没有 $ 包裹），这里按"片段像不像公式"自动补 $
  // 规则收紧：只认白名单宏，且排除路径 / URL / $VAR / snake_case，避免把
  // C:\Users\a_b\model.gguf、q4_K_M、export PATH=$PATH:$HOME/bin 当成公式
  const LATEX_CMD = /\\\\?(frac|sum|int|iint|oint|sqrt|cdot|cdots|ldots|infty|alpha|beta|gamma|delta|theta|lambda|mu|pi|sigma|omega|phi|partial|nabla|times|div|leq|geq|neq|approx|equiv|rightarrow|leftarrow|Rightarrow|left|right|begin|end|lim|log|ln|sin|cos|tan|exp|quad|qquad|mathbb|mathbf|mathrm|text|overline|underline|hat|vec|prod|binom)\b/;

  function looksLikePath(seg) {
    if (/^[A-Za-z]:[\\/]/.test(seg)) return true;              // C:\ 或 C:/
    if (/[\\/][A-Za-z0-9_.-]+[\\/]/.test(seg)) return true;    // a\b\c 或 /a/b
    if (/\\\\[A-Za-z]+\\\\/.test(seg)) return true;            // \Users\
    if (/^(https?|ftp|file):/i.test(seg)) return true;
    if (/\$[A-Za-z_{]/.test(seg)) return true;                 // $HOME / ${x}
    if (/=[A-Za-z]:[\\/]/.test(seg)) return true;              // PATH=C:\...
    return false;
  }

  function autoWrapBareMath(h, stash) {
    if (!window.katex) return h;
    const CJK = /[\u3400-\u9fff\u3000-\u303f\uff01-\uff60]/;
    const tryWrap = (seg) => {
      if (!seg || seg.indexOf("\u0000") >= 0) return seg;
      if (/\*\*|__|\]\s*\(|<|&|`/.test(seg)) return seg;
      if (looksLikePath(seg)) return seg;
      const cmd = LATEX_CMD.test(seg);
      const snake = /[A-Za-z0-9]_[A-Za-z0-9]/.test(seg);       // q4_K_M / n_ctx
      const hasCaret = typeof window.looksLikeCaretMath === "function"
        ? window.looksLikeCaretMath(seg) : /\^/.test(seg);
      const caret = hasCaret && !snake && seg.length <= 24;
      if (!cmd && !caret) return seg;
      const html = renderMath(seg, false);
      return html ? stash(html) : seg;
    };
    return h.split("\n").map((line) => {
      if (!line.trim() || line.indexOf("\u0000") >= 0) return line;
      // 整行都是公式：没有中文、不像路径、含强力命令或等号
      const strong = /\\\\(frac|sum|int|sqrt|lim|begin)\b/.test(line);
      if (!CJK.test(line) && !looksLikePath(line) && (strong || (LATEX_CMD.test(line) && /=/.test(line)))) {
        const html = renderMath(line.trim(), true);
        if (html) return stash(html);
      }
      const parts = line.split(/([\u3400-\u9fff\u3000-\u303f\uff01-\uff60]+)/);
      return parts.map((seg, idx) => (idx % 2 === 1 ? seg : tryWrap(seg))).join("");
    }).join("\n");
  }

  // 行内代码：跳过反斜杠转义的反引号，支持多个反引号围栏；代码内容仍是已转义的 HTML。
  function protectCodeSpans(h, stash) {
    let out = "";
    for (let i = 0; i < h.length;) {
      if (h[i] === "\\" && i + 1 < h.length) { out += h[i] + h[i + 1]; i += 2; continue; }
      if (h[i] === "`") {
        let run = 1;
        while (h[i + run] === "`") run++;
        const close = h.indexOf("`".repeat(run), i + run);
        const inner = close > i ? h.slice(i + run, close) : "";
        if (close > i && inner.indexOf("\n") < 0) {
          out += stash("<code>" + inner + "</code>");
          i = close + run;
          continue;
        }
      }
      out += h[i]; i++;
    }
    return out;
  }

  // 反斜杠转义（CommonMark 的 ASCII 标点）：先换成占位，避免被强调/表格/列表规则误吃。
  function protectEscapes(h, stash) {
    h = h.replace(/\\(&lt;|&gt;|&amp;|&quot;|&#39;)/g, (_, ent) => stash(ent));
    h = h.replace(/\\([\\`*_{}\[\]()#+\-.!|~>$])/g, (_, ch) => stash(esc(ch)));
    return h;
  }

  // 行内强调：递归处理粗体里的斜体/行内代码占位；下划线强调遵守词内不解析。
  const WORDISH_RE = /[A-Za-z0-9\u00c0-\u024f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]/;
  const wordish = (ch) => !!ch && WORDISH_RE.test(ch);
  function inlineFormat(t, depth) {
    const d = depth || 0;
    if (d > 8) return t;
    const fmt = (s) => inlineFormat(s, d + 1);
    t = t.replace(/\*\*\*(?!\s)([\s\S]*?[^\s*])\*\*\*/g,
      (_, c) => "<strong><em>" + fmt(c) + "</em></strong>");
    t = t.replace(/(^|[^\w_])___(?!\s)([\s\S]*?[^\s_])___(?![\w_])/g,
      (_, pre, c) => pre + "<strong><em>" + fmt(c) + "</em></strong>");
    t = t.replace(/\*\*(?!\s)([\s\S]*?[^\s*])\*\*/g,
      (_, c) => "<strong>" + fmt(c) + "</strong>");
    t = t.replace(/(^|[^\w_])__(?!\s)([\s\S]*?[^\s_])__(?!\w)/g,
      (_, pre, c) => pre + "<strong>" + fmt(c) + "</strong>");
    t = t.replace(/~~(?!\s)([\s\S]*?[^\s~])~~/g,
      (_, c) => "<del>" + fmt(c) + "</del>");
    t = t.replace(/(^|[^\w*])\*(?!\s)([^*\n]*?[^\s*])\*(?!\*)/g,
      (_, pre, c) => pre + "<em>" + fmt(c) + "</em>");
    // 单下划线只当强调：内容首尾必须是文字/数字/汉字。否则颜文字里的
    // `(・_・)、(⊙_⊙)` 会被跨格配成斜体（渲染测试 X-06 的第二处误伤）。
    t = t.replace(/(^|[^\w_])(_)([^_\n]+)_(?![\w_])/g,
      (m, pre, _open, c) => (wordish(c[0]) && wordish(c[c.length - 1])
        ? pre + "<em>" + fmt(c) + "</em>" : m));
    return t;
  }

  function md(s, opts) {
    // 统一换行：CRLF 和单独的 CR 都归一成 LF，
    // 否则块级正则（如标题的 (.*)$）不命中，而段落循环又不消费该行 → 死循环
    let raw = String(s || "").replace(/\r\n?/g, "\n");
    const store = [];
    const stash = (html) => { store.push(html); return "\u0000" + (store.length - 1) + "\u0000"; };

    // 代码块（先从原文抽出，避免里面的 ** 被当成粗体；交给语法高亮，
    // 高亮器不可用/不认识语言时退回纯文本 + 缩进点）
    raw = raw.replace(/```([\w+#.-]*)\n([\s\S]*?)```/g, (_, l, code) => {
      const showSp = !(state && state.settings && state.settings.showSpaces === false);
      if (window.Syntax) {
        const html = window.Syntax.render(code, l, { indent: showSp });
        if (html) return stash(html);
      }
      let body = esc(code.replace(/\n$/, "").split("\t").join("    "));
      // 只标行首缩进：逐空格包 sp span 会让长代码生成上千个定位元素，
      // 点的位置互相重叠、字发虚（F-04）。点由 CSS 背景画，不参与布局。
      if (showSp && body.length < 20000) body = codeIndent(body);
      return stash("<pre><code>" + body + "</code></pre>");
    });
    let h = esc(raw);
    // 行内代码（在数学/转义之前抽走，里面的 *、_、| 都不会参与后续解析）
    h = protectCodeSpans(h, stash);
    // 数学公式（代码块与行内代码已抽走，所以 $HOME / $1 不会被误伤）
    if (!(opts && opts.noMath)) {
      h = stashMath(h, stash);
      h = autoWrapBareMath(h, stash);   // 兜底：模型输出的裸 LaTeX
    }
    // 反斜杠转义放在数学之后：数学里的 \frac、\| 等原样交给 KaTeX。
    h = protectEscapes(h, stash);

    const restore = (html) => html.replace(/\u0000(\d+)\u0000/g, (_, n) => store[+n]);
    const plainUrl = (s) => String(s || "").replace(/&amp;/g, "&").replace(/&quot;/g, '"').replace(/&#39;/g, "'");
    const anchor = (target, labelHtml, title) => stash(
      '<a href="' + target + '"' + (title ? ' title="' + title + '"' : "")
      + ' target="_blank" rel="noopener noreferrer">' + labelHtml + "</a>");
    const linkTarget = (raw) => {
      let s = String(raw || "").trim(), title = "";
      let mt = /^(.*\S)\s+&quot;([\s\S]*)&quot;$/.exec(s);
      if (!mt) mt = /^(.*\S)\s+&#39;([\s\S]*)&#39;$/.exec(s);
      if (mt) { s = mt[1].trim(); title = mt[2]; }
      if (s.length > 1 && s[0] === "<" && s[s.length - 1] === ">") s = s.slice(1, -1);
      if (!/^(https?:\/\/|mailto:)/i.test(plainUrl(s))) return null;
      return { href: s, title: title };
    };
    const inline = (t) => {
      let s = String(t);
      s = s.replace(/(^|[^!])\[([^\]\n]+)\]\(([^)\n]+)\)/g, (m, pre, label, raw) => {
        const target = linkTarget(raw);
        if (!target) return m;
        const labelHtml = restore(inlineFormat(restore(label), 0));
        return pre + anchor(target.href, labelHtml, target.title);
      });
      s = s.replace(/&lt;((?:https?:\/\/|mailto:)[^\s&]+(?:&amp;[^\s&]+)*)&gt;/gi, (m, url) =>
        anchor(url, url, ""));
      return inlineFormat(s, 0);
    };

    const isBlock = (l) => /^\s*(#{1,6}\s|>|&gt;|[-*+]\s|\d+\.\s)/.test(l) || /^\s*(---+|\*\*\*+|___+)\s*$/.test(l);
    const lines = h.split("\n");
    const isTableStart = (k) => {
      const head = lines[k] || "";
      const sep = lines[k + 1] || "";
      return /^\s*\|.*\|\s*$/.test(head)
        && /^\s*\|?[\s:\-|]+\|?\s*$/.test(sep)
        && sep.indexOf("-") >= 0;
    };
    const out = [];
    let i = 0;
    const listRe = /^(\s*)(?:([-*+])|(\d+)\.)\s+(.*)$/;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      if (/^\u0000\d+\u0000$/.test(line.trim())) { out.push(line.trim()); i++; continue; }
      if (/^\s*(---+|\*\*\*+|___+)\s*$/.test(line)) { out.push("<hr>"); i++; continue; }
      let m = line.match(/^\s*(#{1,6})\s+(.*)$/);
      if (m) {
        const lv = Math.min(6, m[1].length);
        out.push("<h" + lv + ">" + inline(m[2]) + "</h" + lv + ">");
        i++; continue;
      }
      if (/^\s*(&gt;|>)\s?/.test(line)) {
        const rows = [];
        while (i < lines.length) {
          let s = lines[i], depth = 0, mm;
          while (true) {
            mm = /^\s*(&gt;|>)\s?/.exec(s);
            if (!mm) break;
            s = s.slice(mm[0].length);
            depth++;
          }
          if (!depth) break;
          rows.push({ depth: depth, text: s });
          i++;
        }
        let qi = 0;
        const quote = (min) => {
          let html = "";
          while (qi < rows.length && rows[qi].depth >= min) {
            if (rows[qi].depth === min) {
              const group = [];
              while (qi < rows.length && rows[qi].depth === min) { group.push(inline(rows[qi].text)); qi++; }
              html += group.join("<br>");
            } else {
              const d = rows[qi].depth;
              html += "<blockquote>" + quote(Math.min(d, min + 1)) + "</blockquote>";
            }
          }
          return html;
        };
        out.push("<blockquote>" + quote(1) + "</blockquote>");
        continue;
      }
      if (/^\s*(?:[-*+]\s+|\d+\.\s+)/.test(line)) {
        const parseList = (baseIndent) => {
          const first = listRe.exec(lines[i]);
          const ordered = !!(first && first[3]);
          let html = ordered ? "<ol>" : "<ul>";
          while (i < lines.length) {
            const item = listRe.exec(lines[i]);
            if (!item) break;
            const indent = item[1].length;
            if (indent !== baseIndent || !!item[3] !== ordered) break;
            let text = item[4], task = null, nested = "";
            i++;
            const tm = /^\[([ xX])\]\s+([\s\S]*)$/.exec(text);
            if (tm) { task = tm[1].toLowerCase() === "x"; text = tm[2]; }
            while (i < lines.length) {
              const next = listRe.exec(lines[i]);
              if (next) {
                const nextIndent = next[1].length;
                if (nextIndent > baseIndent) { nested += parseList(nextIndent); continue; }
                break;
              }
              if (!lines[i].trim()) break;
              const lead = /^\s*/.exec(lines[i])[0].length;
              if (lead > baseIndent) { text += "<br>" + inline(lines[i].trim()); i++; continue; }
              break;
            }
            const box = task === null ? "" : '<input class="md-task" type="checkbox" disabled' + (task ? " checked" : "") + ">";
            html += '<li' + (task === null ? "" : ' class="task-item"') + ">" + box + inline(text) + nested + "</li>";
          }
          return html + (ordered ? "</ol>" : "</ul>");
        };
        out.push(parseList(/^\s*/.exec(line)[0].length));
        continue;
      }
      // 表格：| a | b | 且下一行是 |---|---|
      if (isTableStart(i)) {
        const splitRow = (row, expected) => {
          let cells = row.trim().replace(/^\|/, "").replace(/\|$/, "").split("|");
          // 颜文字里的竖线（如 Σ(°△°|)）常常没转义；列数超过表头时把溢出的
          // 部分并回最后一格，而不是在表格右边长出孤儿列。
          if (expected && cells.length > expected) {
            cells = cells.slice(0, expected - 1).concat([cells.slice(expected - 1).join("|")]);
          }
          return cells.map((c) => inline(c.trim()));
        };
        const alignCells = lines[i + 1].trim().replace(/^\|/, "").replace(/\|$/, "").split("|");
        const aligns = alignCells.map((c) => {
          const x = c.trim();
          if (/^:.*:$/.test(x)) return "center";
          if (/:$/.test(x)) return "right";
          return "";
        });
        const cellAttr = (j) => aligns[j] === "center" ? ' style="text-align:center"'
          : aligns[j] === "right" ? ' style="text-align:right"' : "";
        const head = splitRow(line);
        i += 2;
        const body = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          body.push(splitRow(lines[i], head.length)); i++;
        }
        out.push('<div class="table-scroll"><table><thead><tr>' + head.map((c, j) => "<th" + cellAttr(j) + ">" + c + "</th>").join("") + "</tr></thead><tbody>"
          + body.map((r) => "<tr>" + r.map((c, j) => "<td" + cellAttr(j) + ">" + c + "</td>").join("") + "</tr>").join("")
          + "</tbody></table></div>");
        continue;
      }
      const buf = [];
      while (i < lines.length && lines[i].trim() && !isBlock(lines[i])
             && !isTableStart(i)
             && !/^\u0000\d+\u0000$/.test(lines[i].trim())) {
        buf.push(lines[i]); i++;
      }
      if (!buf.length) {
        // 保险：任何分支谓词与 isBlock 不一致时，至少消费一行，绝不空转
        out.push("<p>" + inline(line) + "</p>");
        i++;
        continue;
      }
      out.push("<p>" + inline(buf.join("<br>")) + "</p>");
    }
    let html = out.join("");
    html = html.replace(/\u0000(\d+)\u0000/g, (_, n) => store[+n]);
    return html;
  }

  async function apiGet(url) {
    const r = await fetch(url, { cache: "no-store" });
    if (!r.ok) {
      let msg = "HTTP " + r.status;
      try { const j = await r.json(); if (j.error) msg = j.error; } catch (e) {}
      throw new Error(msg);
    }
    return r.json();
  }


  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.currentAccent = currentAccent;
  window.syncSkinCfg = syncSkinCfg;
window.DEFAULT_THEME = DEFAULT_THEME;
window.DEFAULT_ACCENT = DEFAULT_ACCENT;
  window.loadModelLook = loadModelLook;
  window.toast = toast;
  window.esc = esc;
  window.isActivateKey = isActivateKey;
  window.bindActivate = bindActivate;
  window.streamForConv = streamForConv;
  window.localStreamForConv = localStreamForConv;
  window.convBusy = convBusy;
  window.activeConvBusy = activeConvBusy;
  window.activeStream = activeStream;
  window.anyStreaming = anyStreaming;
  window.loadedModelIds = loadedModelIds;
  window.canStartTurn = canStartTurn;
  window.modelParallel = modelParallel;
  window.registerStream = registerStream;
  window.unregisterStream = unregisterStream;
  window.syncStreamMirror = syncStreamMirror;
  window.unescMath = unescMath;
  window.renderMath = renderMath;
  window.stashMath = stashMath;
  window.buildThink = buildThink;
  window.looksLikePath = looksLikePath;
  window.autoWrapBareMath = autoWrapBareMath;
  window.md = md;
  window.apiGet = apiGet;
  window.$ = $;
  window.CACHE_KEY = CACHE_KEY;
  window.DEF_SETTINGS = DEF_SETTINGS;
  window.uid = uid;
  window.MATH_ENTITIES = MATH_ENTITIES;
  window.LATEX_CMD = LATEX_CMD;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "state", {
    get: () => state, set: (v) => { state = v; }, configurable: true,
  });
  Object.defineProperty(window, "modelId", {
    get: () => modelId, set: (v) => { modelId = v; }, configurable: true,
  });
  Object.defineProperty(window, "busy", {
    get: () => anyStreaming(), set: () => {}, configurable: true,
  });
  Object.defineProperty(window, "ctrl", {
    get: () => ctrl, set: (v) => { ctrl = v; }, configurable: true,
  });
  Object.defineProperty(window, "panelBase", {
    get: () => panelBase, set: (v) => { panelBase = v; }, configurable: true,
  });
  Object.defineProperty(window, "accentCustom", {
    get: () => accentCustom, set: (v) => { accentCustom = v; }, configurable: true,
  });
  Object.defineProperty(window, "accentColorCustom", {
    get: () => accentColorCustom, set: (v) => { accentColorCustom = v; }, configurable: true,
  });
  Object.defineProperty(window, "streamingConv", {
    get: () => streamingConv, set: (v) => { streamingConv = v; }, configurable: true,
  });
  Object.defineProperty(window, "saveTimer", {
    get: () => saveTimer, set: (v) => { saveTimer = v; }, configurable: true,
  });
  Object.defineProperty(window, "dirty", {
    get: () => dirty, set: (v) => { dirty = v; }, configurable: true,
  });
})();
