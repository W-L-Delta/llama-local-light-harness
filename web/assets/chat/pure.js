(function () {
// pure.js —— 纯函数（不碰 DOM），可以在 Node 里直接跑测试
//
// 这些函数原本散在 render-msg / events-input / render-ctx 里，抽出来的目的只有一个：
// **能被单元测试覆盖**（tests/test_chat_pure_js.py 用 node 跑）。调用点没有改，
// 因为模块化之后它们仍然从 window 上取。
//
// 新增纯函数请放这里，并在测试里补一条断言。
const MAX_REASONING = 20000;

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

function capReasoning(s) {
    const t = s || "";
    return t.length > MAX_REASONING ? (t.slice(0, MAX_REASONING) + "\n…（思考过长，已截断）") : t;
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

// 中止错误的统一判定/构造：fetch 的 AbortError 规范上 name === "AbortError"，
// 但各浏览器/包装层抛出的对象不一定带 detail，所以统一按 name 判断，避免各处自己拼字符串。
function isAbortError(e) {
  return !!(e && e.name === "AbortError");
}

function abortError(message) {
  const err = new Error(message || "aborted");
  err.name = "AbortError";
  return err;
}

// 生成速度：completion ÷ **解码耗时**（不含 prompt 预填充与工具往返）。
// 以前用「整轮请求耗时」当分母，长上下文/工具调用会把预填充时间算进去，速度被压得很低。
function decodeTps(tokens, decodeMs) {
  const n = Number(tokens) || 0;
  const ms = Number(decodeMs) || 0;
  if (n <= 1 || ms <= 0) return 0;
  return (n - 1) / (ms / 1000);
}

// 一轮 = 一条 user 消息（assistant / tool 都算在同一轮里）
function countTurns(msgs) {
  return (msgs || []).filter((m) => m.role === "user").length;
}

// 要保留的起点下标：从这个下标往后的消息原样发送，之前的压成摘要。
// 落点选在一条 user 消息上（不是它后一位），这样摘要区和保留区都落在完整轮次的边界，
// 不会出现「保留区以一条没有提问的助手回答开头」；保留的轮次正好是 keepTurns。
function splitIndex(msgs, keepTurns) {
  const all = msgs || [];
  const keep = Math.max(1, Number(keepTurns) || 1);
  let seen = 0;
  for (let i = all.length - 1; i >= 0; i--) {
    if (all[i].role === "user") {
      seen++;
      if (seen >= keep) return i;
    }
  }
  return 0;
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

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.MAX_REASONING = MAX_REASONING;
  window.sanitizeAnswer = sanitizeAnswer;
  window.looksLikeCaretMath = looksLikeCaretMath;
  // 思考档位 -> chat_template_kwargs（W2-05）。纯函数：只读卡字段。
  // auto / 没有 kwarg / 档位不在支持列表时返回空对象（不传参数）；
  // 布尔变量给 true/false，多档变量给档位字符串；绝不混发两个变量（W2-06）。
  function thinkingKwargs(card) {
    const c = card || {};
    const mode = String(c.thinking || "auto").toLowerCase();
    const kw = String(c.thinking_kwarg || "");
    if (!kw || mode === "auto") return {};
    const levels = c.thinking_levels || [];
    if (levels.length && levels.indexOf(mode) < 0) return {};
    // 实测（2026-12-08 Qwen4）：reasoning_effort:"off" 会让 llama-server 500，
    // 关闭必须走布尔变量；模板同时支持两者时 off 一律用 enable_thinking=false。
    if (mode === "off") {
      const offKw = c.thinking_off_kwarg
        || (c.thinking_both ? "enable_thinking"
          : (kw === "reasoning_effort" ? "" : kw));
      // 没有能关思考的布尔变量：不传（模板不支持关闭时 UI 也不会给这个档）
      if (!offKw) return {};
      const off = {};
      off[offKw] = false;
      return off;
    }
    const out = {};
    if (kw === "enable_thinking" || kw === "preserve_thinking" || kw === "thinking") out[kw] = mode !== "off";
    else out[kw] = mode;
    return out;
  }

  // 工具权限/可用工具变化时，给模型的一句系统提示（W2 权限提醒）。
  // prev/next = { perm: "off|read|write|full", tools: ["read", ...] }
  function permissionNotice(prev, next) {
    const p = prev || {}, n = next || {};
    const rank = { off: 0, read: 1, write: 2, full: 3 };
    const label = { off: "关闭", read: "只读", write: "可写", full: "完全" };
    const pPerm = String(p.perm || ""), nPerm = String(n.perm || "");
    const pTools = Array.isArray(p.tools) ? p.tools : [];
    const nTools = Array.isArray(n.tools) ? n.tools : [];
    const permChanged = pPerm !== nPerm;
    const toolsChanged = JSON.stringify(pTools) !== JSON.stringify(nTools);
    if (!permChanged && !toolsChanged) return "";
    const up = (rank[nPerm] || 0) > (rank[pPerm] || 0);
    const dir = toolsChanged && !permChanged ? "已更新" : (up ? "已提升" : "已降低");
    let text = "（系统提示：本会话工具权限" + dir + "为「" + (label[nPerm] || nPerm || "未知") + "」。";
    text += nTools.length ? "当前可用工具：" + nTools.join("、") + "。" : "当前没有可用工具。";
    const removed = pTools.filter((t) => nTools.indexOf(t) < 0);
    const added = nTools.filter((t) => pTools.indexOf(t) < 0);
    if (removed.length) text += "以下工具已不可用：" + removed.join("、") + "。";
    if (added.length) text += "新增可用工具：" + added.join("、") + "。";
    text += "请只使用当前可用的工具；此前不可用的工具现在可能可用，反之亦然。）";
    return text;
  }

  // 权限签名 → 提示的桥：签名是 JSON 的 {perm, tools}。
  // 历史 bug：调用方直接把 [perm, tools] 数组传进 permissionNotice，函数按对象读
  // `prev.perm` / `prev.tools` 全是 undefined，于是「无变化」→ 模型永远收不到权限变更。
  // 这里兼容两种形状（数组/对象），坏 JSON 返回空串。
  function permissionNoticeFromSignatures(prevSig, nextSig) {
    let p, n;
    try { p = JSON.parse(prevSig); n = JSON.parse(nextSig); } catch (e) { return ""; }
    const obj = (v) => Array.isArray(v) ? { perm: v[0], tools: v[1] } : v;
    p = obj(p); n = obj(n);
    if (!p || !n || typeof p !== "object" || typeof n !== "object") return "";
    return permissionNotice(p, n);
  }

  // buildSystem 显式接管（高级）：返回 null = 用内置组装；字符串 = 完全替换（可能是空串）。
  function systemOverride(settings) {
    const s = settings || {};
    return s.sysOverride ? String(s.sysOverrideText || "").trim() : null;
  }

  window.thinkingKwargs = thinkingKwargs;
  // 解析一行 SSE（chat/completions 流）；非 data: 行、[DONE]、坏 JSON 都返回 null。
  function parseSseLine(raw) {
    const line = String(raw || "").trim();
    if (!line.startsWith("data:")) return null;
    const data = line.slice(5).trim();
    if (!data || data === "[DONE]") return null;
    let j;
    try { j = JSON.parse(data); } catch (e) { return null; }
    const choice = (j.choices || [])[0] || {};
    return { usage: j.usage || null, finish: choice.finish_reason || null,
             delta: choice.delta || {} };
  }

  // 把流式的 tool_calls 增量按 index 拼起来（name/arguments 都可能跨 chunk 断开）。
  function mergeToolCalls(calls, deltas) {
    (deltas || []).forEach((tc) => {
      const i = typeof tc.index === "number" ? tc.index : calls.length;
      if (!calls[i]) calls[i] = { id: "", type: "function", function: { name: "", arguments: "" } };
      if (tc.id) calls[i].id = tc.id;
      if (tc.function) {
        if (tc.function.name) calls[i].function.name += tc.function.name;
        if (tc.function.arguments) calls[i].function.arguments += tc.function.arguments;
      }
    });
    return calls;
  }

  window.permissionNotice = permissionNotice;
  window.permissionNoticeFromSignatures = permissionNoticeFromSignatures;
  window.systemOverride = systemOverride;
  window.parseSseLine = parseSseLine;
  window.mergeToolCalls = mergeToolCalls;
  window.capReasoning = capReasoning;
  window.fmtTok = fmtTok;
  window.fmtClock = fmtClock;
  window.looksLikeCode = looksLikeCode;
  window.codeIndent = codeIndent;
  window.isAbortError = isAbortError;
  window.abortError = abortError;
  window.decodeTps = decodeTps;
  window.estimateTokens = estimateTokens;
  window.ctxCut = ctxCut;
  window.countTurns = countTurns;
  window.splitIndex = splitIndex;
  window.inNativeShell = inNativeShell;
})();
