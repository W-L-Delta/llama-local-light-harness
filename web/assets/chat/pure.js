(function () {
// pure.js —— 纯函数（不碰 DOM），可以在 Node 里直接跑测试
//
// 这些函数原本散在 render-msg / events-input / render-ctx 里，抽出来的目的只有一个：
// **能被单元测试覆盖**（tests/test_chat_pure_js.py 用 node 跑）。调用点没有改，
// 因为模块化之后它们仍然从 window 上取。
//
// 新增纯函数请放这里，并在测试里补一条断言。
// 注意：旧控制面（原浏览器直连推理）的纯函数已随阶段 4 一起删除：
// capReasoning / MAX_REASONING、thinkingKwargs、permissionNotice(+FromSignatures)、
// parseSseLine、mergeToolCalls、isAbortError、abortError、decodeTps、countTurns、splitIndex
// ——它们的服务端等价物在 panel/agent/{prompt,runtime,transport,summarize,loop}.py（DC-01/07）。

function sanitizeAnswer(text) {
    let t = String(text || "");
    let guard = 0;
    // 开头的 think 残片
    while (guard++ < 4) {
      const m = /^\s*<\/?think>\s*/i.exec(t);
      if (!m) break;
      t = t.slice(m[0].length);
    }

    return t.replace(/^\s+/, "");
  }

function fmtTok(n) {
    const v = Math.max(0, Number(n) || 0);
    if (v >= 1e6) return (v / 1e6).toFixed(1) + "M";
    if (v >= 1e4) return Math.round(v / 1e3) + "K";
    if (v >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return String(v);
  }

function fmtClock(at) {
    const d = new Date(Number(at) || Date.now());
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }

function looksLikeCode(text) {
    const raw = text.replace(/\r/g, "");
    const lines = raw.split("\n").filter((l) => l.trim());
    if (!lines.length) return false;
    const symbols = (raw.match(/[(){}\[\];<>=]/g) || []).length;
    const nonspace = raw.replace(/\s/g, "").length || 1;
    if (lines.length === 1 && !(raw.length >= 40 && symbols / nonspace > 0.06)) return false;
    const cjk = (raw.match(/[\u4e00-\u9fff]/g) || []).length;
    if (cjk / nonspace > 0.4) return false;
    const KW = /(^\s*(#include|def |class |function |import |from |package |public |private |return |const |let |var |if |for |while |switch |case |SELECT|INSERT|UPDATE|DELETE|CREATE|<\/?[a-z]+))/i;
    let hit = 0;
    for (const line of lines) {
      const t = line.trim();
      if (KW.test(line)) { hit++; continue; }
      if (/^\s{2,}\S/.test(line)) { hit++; continue; }
      if (/(=>|::|->|==|!=|<=|>=|\+=|\+\+|&&|\|\||\/\/|\/\*|;\s*$|[,{]\s*$)/.test(t)) { hit++; continue; }
      if (/[{}();\[\]]/.test(t) && /[=<>]/.test(t)) { hit++; continue; }
      // C 风格函数定义（int main() { ... }）没有 = < >，但明显是代码；
      // 中文散文会先被上面的 CJK 比例拦掉，放宽这一条不会误判自然语言。
      if (/[{}]/.test(t) && /[;()]/.test(t)) hit++;
    }
    return hit / lines.length >= 0.6;
  }

// 代码块缩进标记：只给**行首缩进**包一层 <span class="ind">，点由 CSS 背景画。
// 旧写法把每个空格都包成 <span class="sp"> 再用绝对定位 ::after 画点，一段 40 行代码
// 就有上千个定位元素，点和字互相重叠（F-04）；现在 DOM 数量只跟行数有关。
function codeIndent(html) {
  const src = String(html == null ? "" : html);
  if (!src) return "";
  return src.split("\n").map((line) => {
    const m = /^ +/.exec(line);
    if (!m) return line;
    return '<span class="ind">' + m[0] + "</span>" + line.slice(m[0].length);
  }).join("\n");
}

// 是否跑在原生外壳里：Windows 壳只有 WebView2 桥，GTK 壳注入 __llamaShell。
// 纯浏览器两者都没有 —— 这种情况下聊天页要把「控制台」入口放进设置里。
function inNativeShell(hasShellBridge, hasWebView) {
  return !!(hasShellBridge || hasWebView);
}

// 摘要覆盖到第几条消息（不含）。越界夹回合法范围，坏数据不会让请求变成空历史。
function ctxCut(convRef) {
  const total = (convRef && convRef.messages) ? convRef.messages.length : 0;
  const n = Number(convRef && convRef.summaryUpTo) || 0;
  return Math.max(0, Math.min(n, total));
}

// 粗算 token：默认算全部；传 from 时只算 [from, 末尾)——被摘要裁掉的部分不再计入占用。
function estimateTokens(convRef, from) {
  const all = (convRef && convRef.messages) || [];
  const start = Math.max(0, Math.min(Number(from) || 0, all.length));
  let chars = 0;
  all.slice(start).forEach((m) => {
    chars += (m.content || "").length;
    (m.images || []).forEach(() => { chars += 800; });
    (m.tool_calls || []).forEach((tc) => { chars += ((tc.function || {}).arguments || "").length + 40; });
  });
  return Math.round(chars / 1.6);
}

  // 裸文本里的 ^ 才算数学上标：^ 前必须是 ASCII 底数（字母/数字/右括号），
  // 后必须紧跟指数内容，且整段没有「颜文字式」的坏 ^。
  // 例：(ฅ^•ω•^)ฅ、(^_^)、(>^ω^<) 不渲染；(x+1)^2、2^{10}、x^2 + y^2 渲染。
  function looksLikeCaretMath(text) {
    const s = String(text || "");
    let found = false;
    for (let i = 0; i < s.length; i += 1) {
      if (s[i] !== "^") continue;
      found = true;
      const before = i > 0 ? s[i - 1] : "";
      const after = i + 1 < s.length ? s[i + 1] : "";
      if (!/[A-Za-z0-9_)\]}]/.test(before)) return false;
      if (!after || /[\s^]/.test(after)) return false;
    }
    return found;
  }

  // buildSystem 显式接管（高级）：返回 null = 用内置组装；字符串 = 完全替换（可能是空串）。
  function systemOverride(settings) {
    const s = settings || {};
    return s.sysOverride ? String(s.sysOverrideText || "").trim() : null;
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.sanitizeAnswer = sanitizeAnswer;
  window.looksLikeCaretMath = looksLikeCaretMath;
  window.systemOverride = systemOverride;
  window.fmtTok = fmtTok;
  window.fmtClock = fmtClock;
  window.looksLikeCode = looksLikeCode;
  window.codeIndent = codeIndent;
  window.estimateTokens = estimateTokens;
  window.ctxCut = ctxCut;
  window.inNativeShell = inNativeShell;
})();
