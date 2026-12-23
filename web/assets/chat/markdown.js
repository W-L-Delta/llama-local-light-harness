(function () {
// markdown.js —— 对话页 Markdown / 数学公式 / 思考过程渲染（从 core.js 拆出）
// 说明：依赖 core.js 的 esc/state 与 pure.js 的 codeIndent；加载顺序见 main.js 的显式 import 图。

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
    // 旧 WebKit 兼容：这里原来用正则后顾断言（lookbehind），Safari 16.4 之前的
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
    const fenceHtml = (l, code) => {
      const showSp = !(state && state.settings && state.settings.showSpaces === false);
      if (window.Syntax) {
        const html = window.Syntax.render(code, l, { indent: showSp });
        if (html) return stash(html);
      }
      let body = esc(code.replace(/\n$/, "").split("\t").join("    "));
      // 只标行首缩进：逐空格包 sp span 会让长代码生成上千个定位元素，
      // 点的位置互相重叠、字发虚。点由 CSS 背景画，不参与布局。
      if (showSp && body.length < 20000) body = codeIndent(body);
      return stash("<pre><code>" + body + "</code></pre>");
    };
    // 引用里的围栏：`> ```python` 这类每行带 `>` 前缀的代码块。先逐行剥掉与开头
    // 同深度的引用前缀、再交给 fenceHtml，替换成「原前缀 + 占位符」留给引用块解析。
    // 否则下面的全局围栏正则没有行首锚定，会从 `> ``` ` 中段起匹配，把 `> ` 当代码正文。
    raw = (function extractQuotedFences(src) {
      const lines = src.split("\n");
      const out = [];
      let i = 0;
      while (i < lines.length) {
        const open = /^((?:[ \t]*>[ \t]?)+)[ \t]*```([\w+#.-]*)[ \t]*$/.exec(lines[i]);
        if (!open) { out.push(lines[i]); i++; continue; }
        const prefix = open[1];
        const depth = (prefix.match(/>/g) || []).length;
        const lead = new RegExp("^(?:[ \\t]*>[ \\t]?){" + depth + "}");
        let j = i + 1, closed = -1;
        const code = [];
        while (j < lines.length) {
          const hit = lead.exec(lines[j]);
          if (!hit) break;
          const rest = lines[j].slice(hit[0].length);
          if (/^[ \t]*```[ \t]*$/.test(rest)) { closed = j; break; }
          code.push(rest);
          j++;
        }
        if (closed < 0) { out.push(lines[i]); i++; continue; }
        out.push(prefix + fenceHtml(open[2], code.length ? code.join("\n") + "\n" : ""));
        i = closed + 1;
      }
      return out.join("\n");
    })(raw);
    // 普通（非引用）围栏：保持原行为。
    raw = raw.replace(/```([\w+#.-]*)\n([\s\S]*?)```/g, (_, l, code) => fenceHtml(l, code));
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
    const trimBareUrl = (raw) => {
      let u = String(raw || "");
      while (u) {
        const last = u[u.length - 1];
        // 句末标点（含中文全角）留在链接外；用 Unicode 转义避免中文硬编码守卫误报
        if (".,;:!?\uFF0C\u3002\uFF1B\uFF1A\uFF01\uFF1F\u3001\u2026".indexOf(last) >= 0) {
          u = u.slice(0, -1);
          continue;
        }
        if (last === ")" && (u.match(/\(/g) || []).length < (u.match(/\)/g) || []).length) {
          u = u.slice(0, -1);
          continue;
        }
        if ("\uFF09\u3011\u300B\u300D\u300F".indexOf(last) >= 0) { u = u.slice(0, -1); continue; }
        break;
      }
      return u;
    };
    const linkifyBare = (s) => s.replace(
      /(^|[^A-Za-z0-9_])(https?:\/\/[^\s<>"']+)/gi,
      (m, pre, raw) => {
        const url = trimBareUrl(raw);
        if (!url || url.length <= 8) return m;
        return pre + anchor(url, url, "") + raw.slice(url.length);
      });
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
      // 裸 URL（GFM 风格自动链接）：显式链接与尖括号 autolink 已先抽成占位符，
      // 行内代码/数学也已先行抽走；这里只把剩下的 http(s) 文本变成可点链接。
      s = linkifyBare(s);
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

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.unescMath = unescMath;
  window.renderMath = renderMath;
  window.stashMath = stashMath;
  window.buildThink = buildThink;
  window.looksLikePath = looksLikePath;
  window.autoWrapBareMath = autoWrapBareMath;
  window.md = md;
  window.MATH_ENTITIES = MATH_ENTITIES;
  window.LATEX_CMD = LATEX_CMD;
})();
