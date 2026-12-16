(function () {
  "use strict";
  // syntax.js —— 代码块语法高亮（VS Code Dark+ 风格）
  // 说明：纯函数、零依赖；输入模型输出的原始代码，输出可直接插入 DOM 的安全 HTML。
  // 颜色不在这里定义：chat.css 的 .tok-* 用固定色，代码块背景固定 #1e1e1e，
  // 不跟随主题色，否则关键词颜色会被主题背景吃掉。

  function synEsc(t) {
    return String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  function synEscRe(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  // 控制流关键字用另一种颜色（VS Code 里 if/for/return 是紫红色）
  const SYN_CONTROL = new Set(("if else elif for while do switch case default break continue " +
    "return try except finally catch throw raise yield await async match loop goto " +
    "defer").split(" "));

  const SYN_STR = /"(?:\\.|[^"\\\n])*"/.source;
  const SYN_SSTR = /'(?:\\.|[^'\\\n])*'/.source;
  const SYN_BLOCK_C = /\/\*[\s\S]*?\*\//.source;
  const SYN_LINE_SLASH = /\/\/[^\n]*/.source;
  const SYN_LINE_HASH = /#[^\n]*/.source;

  const SYN_LANGS = {
    python: {
      comment: SYN_LINE_HASH,
      triple: /"""[\s\S]*?"""|'''[\s\S]*?'''/.source,
      str: SYN_STR + "|" + SYN_SSTR,
      kw: ("def class return if elif else for while in not and or is None True False " +
        "import from as with try except finally raise lambda yield async await pass " +
        "break continue global nonlocal del assert match case").split(" "),
      types: ("int float str bool bytes list dict set tuple object type super self cls").split(" "),
    },
    javascript: {
      comment: SYN_LINE_SLASH,
      block: SYN_BLOCK_C,
      template: /`(?:\\.|[^`\\])*`/.source,
      str: SYN_STR + "|" + SYN_SSTR,
      kw: ("const let var function return if else for while do switch case default break " +
        "continue new class extends super this typeof instanceof in of try catch finally " +
        "throw async await yield import export from as delete void null undefined true false").split(" "),
      types: ("Array Object String Number Boolean Promise Map Set JSON Math Date console " +
        "window document").split(" "),
    },
    typescript: {
      comment: SYN_LINE_SLASH,
      block: SYN_BLOCK_C,
      template: /`(?:\\.|[^`\\])*`/.source,
      str: SYN_STR + "|" + SYN_SSTR,
      kw: ("const let var function return if else for while do switch case default break " +
        "continue new class extends super this typeof instanceof in of try catch finally " +
        "throw async await yield import export from as delete void null undefined true false " +
        "interface type enum implements public private protected readonly namespace declare " +
        "abstract").split(" "),
      types: ("Array Object String Number Boolean Promise Map Set JSON Math Date console " +
        "window document any unknown never string number boolean").split(" "),
    },
    json: {
      key: /"(?:\\.|[^"\\])*"(?=\s*:)/.source,
      str: SYN_STR,
      kw: ["true", "false", "null"],
      fn: false,
    },
    bash: {
      comment: SYN_LINE_HASH,
      str: SYN_STR + "|" + SYN_SSTR,
      var: /\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\$[0-9@*#?$!-]/.source,
      kw: ("if then else elif fi for while until do done case esac function return export " +
        "local readonly declare unset shift source alias in select time coproc set").split(" "),
      types: ("echo printf cd ls cat grep sed awk mkdir rm cp mv chmod chown curl wget git " +
        "python node npm").split(" "),
    },
    powershell: {
      comment: SYN_LINE_HASH,
      block: /<#[\s\S]*?#>/.source,
      str: SYN_STR + "|" + SYN_SSTR,
      var: /\$[A-Za-z_][\w:]*|\$\{[^}]+\}/.source,
      flags: "gi",
      kw: ("if elseif else switch foreach for while do until try catch finally throw return " +
        "function param begin process end filter in not and or break continue exit").split(" "),
      types: ("Write-Host Get-ChildItem Set-Location Get-Content Set-Content Start-Process " +
        "Stop-Process").split(" "),
    },
    c: {
      comment: SYN_LINE_SLASH,
      block: SYN_BLOCK_C,
      str: SYN_STR + "|" + SYN_SSTR,
      kw: ("if else for while do switch case default break continue return goto sizeof " +
        "typedef struct union enum static extern const volatile register auto inline restrict").split(" "),
      types: ("int char float double void long short unsigned signed size_t bool FILE " +
        "uint8_t uint16_t uint32_t uint64_t int8_t int16_t int32_t int64_t").split(" "),
    },
    csharp: {
      comment: SYN_LINE_SLASH,
      block: SYN_BLOCK_C,
      str: /@"(?:""|[^"])*"/.source + "|" + SYN_STR + "|" + SYN_SSTR,
      kw: ("namespace using class struct interface enum public private protected internal " +
        "static readonly const virtual override abstract sealed async await void new return " +
        "if else for foreach while do switch case break continue try catch finally throw get " +
        "set record init var in out ref params base this").split(" "),
      types: ("int string bool double float decimal long short byte char object dynamic Task " +
        "List Dictionary").split(" "),
    },
    java: {
      comment: SYN_LINE_SLASH,
      block: SYN_BLOCK_C,
      str: SYN_STR + "|" + SYN_SSTR,
      kw: ("public private protected class interface extends implements static final " +
        "abstract void new return if else for while do switch case break continue try catch " +
        "finally throw throws import package this super").split(" "),
      types: ("int long short byte char float double boolean String Object List Map Set").split(" "),
    },
    go: {
      comment: SYN_LINE_SLASH,
      block: SYN_BLOCK_C,
      str: SYN_STR + "|" + SYN_SSTR + "|" + /`[^`]*`/.source,
      kw: ("package import func var const type struct interface map chan go defer select " +
        "range if else for switch case default break continue return fallthrough").split(" "),
      types: ("int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 float32 float64 " +
        "string bool byte rune error any").split(" "),
    },
    rust: {
      comment: SYN_LINE_SLASH,
      block: SYN_BLOCK_C,
      str: SYN_STR,
      kw: ("fn let mut pub use mod struct enum impl trait for if else match while loop return " +
        "break continue unsafe async await move ref where crate self super dyn as const " +
        "static extern type").split(" "),
      types: ("i8 i16 i32 i64 i128 u8 u16 u32 u64 u128 usize isize f32 f64 bool char str " +
        "String Vec Option Result Box").split(" "),
    },
    html: {
      custom: [
        ["com", /<!--[\s\S]*?-->/.source],
        ["tag", /<\/?[A-Za-z][\w:-]*/.source],
        ["attr", /[A-Za-z_:][\w:.-]*(?=\s*=)/.source],
        ["str", SYN_STR + "|" + SYN_SSTR],
      ],
      num: false,
      fn: false,
    },
    css: {
      custom: [
        ["com", SYN_BLOCK_C],
        ["str", SYN_STR + "|" + SYN_SSTR],
        ["hex", /#[0-9a-fA-F]{3,8}\b/.source],
        ["at", /@[\w-]+/.source],
        ["prop", /[A-Za-z-]+(?=\s*:)/.source],
        ["sel", /[.#][A-Za-z_][\w-]*/.source],
      ],
      fn: false,
    },
    sql: {
      comment: /--[^\n]*/.source,
      str: SYN_SSTR,
      flags: "gi",
      kw: ("select from where insert into update delete join left right inner outer on group " +
        "by order limit offset create table alter drop index and or not null is in like " +
        "between as distinct union all case when then else end values set").split(" "),
      fn: false,
    },
    yaml: {
      comment: SYN_LINE_HASH,
      custom: [["key", /^[ \t]*[A-Za-z_][\w.-]*(?=\s*:)/.source]],
      flags: "gm",
      str: SYN_STR + "|" + SYN_SSTR,
      kw: ["true", "false", "null", "yes", "no"],
      fn: false,
    },
    ini: {
      comment: /[;#][^\n]*/.source,
      custom: [
        ["kw", /^[ \t]*\[[^\]]+\]/.source],
        ["key", /^[ \t]*[\w.-]+(?=\s*=)/.source],
      ],
      flags: "gm",
      str: SYN_STR + "|" + SYN_SSTR,
      fn: false,
    },
  };

  function synBuild(c) {
    const parts = [];
    if (c.custom) {
      c.custom.forEach(([group, src]) => parts.push("(?<" + group + ">" + src + ")"));
    }
    // 同一类只能出现一个命名组（Node 20 / 老 V8 不允许两个同名组，
    // 即使它们在互斥分支里）：注释/字符串各自合并成一条。
    if (c.key) parts.push("(?<key>" + c.key + ")");
    const com = [c.block, c.comment].filter(Boolean);
    if (com.length) parts.push("(?<com>" + com.join("|") + ")");
    const strs = [c.triple, c.template, c.str].filter(Boolean);
    if (strs.length) parts.push("(?<str>" + strs.join("|") + ")");
    if (c.var) parts.push("(?<var>" + c.var + ")");
    if (c.hex) parts.push("(?<hex>" + c.hex + ")");
    if (c.num !== false) {
      parts.push("(?<num>\\b(?:0[xX][0-9a-fA-F]+|0[bB][01]+|\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?)\\b)");
    }
    if (c.kw && c.kw.length) {
      parts.push("(?<kw>\\b(?:" + c.kw.map(synEscRe).join("|") + ")\\b)");
    }
    if (c.types && c.types.length) {
      parts.push("(?<type>\\b(?:" + c.types.map(synEscRe).join("|") + ")\\b)");
    }
    if (c.fn !== false) {
      parts.push("(?<fn>\\b[A-Za-z_$][\\w$]*(?=\\s*\\())");
    }
    if (!parts.length) return null;
    return new RegExp(parts.join("|"), c.flags || "g");
  }

  const SYN_GROUPS = ["com", "key", "str", "var", "hex", "tag", "attr", "prop", "at", "sel",
    "num", "kw", "type", "fn"];

  // 载入时就编译所有语言：老 V8 对「重复命名组」直接抛错，必须在这里暴露，
  // 而不是等操作者粘一段代码才静默不上色（Node 20 与 Node 22+ 行为不同）。
  Object.keys(SYN_LANGS).forEach((key) => {
    try {
      SYN_LANGS[key].re = synBuild(SYN_LANGS[key]);
    } catch (e) {
      SYN_LANGS[key] = null;
    }
  });

  function synTokenize(code, c) {
    const re = c.re || (c.re = synBuild(c));
    if (!re) return synEsc(code);
    let out = "";
    let last = 0;
    let m;
    re.lastIndex = 0;
    while ((m = re.exec(code))) {
      if (!m[0]) { re.lastIndex++; continue; }
      out += synEsc(code.slice(last, m.index));
      let cls = "";
      if (m.groups) {
        for (const g of SYN_GROUPS) {
          if (m.groups[g] !== undefined) { cls = "tok-" + g; break; }
        }
      }
      if (cls === "tok-kw" && SYN_CONTROL.has(m[0].toLowerCase())) cls = "tok-control";
      out += cls ? '<span class="' + cls + '">' + synEsc(m[0]) + "</span>" : synEsc(m[0]);
      last = m.index + m[0].length;
    }
    out += synEsc(code.slice(last));
    return out;
  }

  function synIndent(html) {
    return html.split("\n").map((line) => {
      const m = /^ +/.exec(line);
      return m ? '<span class="ind">' + m[0] + "</span>" + line.slice(m[0].length) : line;
    }).join("\n");
  }

  const SYN_ALIASES = {
    py: "python", python3: "python",
    js: "javascript", jsx: "javascript", mjs: "javascript", node: "javascript",
    ts: "typescript", tsx: "typescript",
    sh: "bash", shell: "bash", zsh: "bash", console: "bash",
    ps1: "powershell", pwsh: "powershell", powershell: "powershell",
    h: "c", hpp: "c", cpp: "c", "c++": "c", cc: "c",
    cs: "csharp", "c#": "csharp",
    golang: "go",
    rs: "rust",
    htm: "html", xml: "html", svg: "html", vue: "html",
    scss: "css", less: "css",
    jsonc: "json",
    mysql: "sql", postgres: "sql", sqlite: "sql",
    yml: "yaml",
    conf: "ini", cfg: "ini", toml: "ini", env: "ini",
    text: "", txt: "", plain: "", plaintext: "",
  };

  function synNormalize(lang) {
    const key = String(lang || "").trim().toLowerCase();
    if (!key) return "";
    if (Object.prototype.hasOwnProperty.call(SYN_ALIASES, key)) return SYN_ALIASES[key];
    return SYN_LANGS[key] ? key : "";
  }

  // 没有语言标注时按特征猜一个（只在很像时才猜，宁可不上色也不乱上色）
  function synGuess(code) {
    const t = String(code || "");
    if (/^\s*(def |class [A-Za-z_]\w*\s*[:(]|from \S+ import |import \w+)/m.test(t) ||
        (/\b(True|False|None)\b/.test(t) && /:\s*$/m.test(t))) return "python";
    if (/^\s*(const|let|var|function|class)\b/m.test(t) ||
        /=>|console\.|require\(/.test(t)) return "javascript";
    if (/^\s*[{[][\s\S]*"[^"]+"\s*:/.test(t)) return "json";
    if (/\b(SELECT|INSERT|UPDATE|DELETE)\b/i.test(t)) return "sql";
    if (/^\s*#include|^\s*(int|void)\s+\w+\s*\(/m.test(t)) return "c";
    if (/^\s*<!doctype|^\s*<(html|div|span|script|style)\b/i.test(t)) return "html";
    if (/^\s*(package |func |import \()/m.test(t)) return "go";
    if (/^\s*(fn |let mut |use |impl )/m.test(t)) return "rust";
    if (/^\s*(\[[^\]]+\]|[\w.-]+\s*=)/m.test(t)) return "ini";
    return "";
  }

  function synRender(code, lang, opts) {
    const text = String(code == null ? "" : code).replace(/\r\n?/g, "\n").replace(/\n$/, "");
    if (!text || text.length > 200000) return "";
    const key = synNormalize(lang) || synGuess(text);
    const c = SYN_LANGS[key];
    if (!c) return "";
    let html;
    try {
      html = synTokenize(text.split("\t").join("    "), c);
    } catch (e) {
      return "";
    }
    if (opts && opts.indent) html = synIndent(html);
    return '<pre><code class="lang-' + key + '">' + html + "</code></pre>";
  }

  const Syntax = {
    render: synRender,
    guess: synGuess,
    normalize: synNormalize,
    languages: Object.keys(SYN_LANGS),
  };

  // ---- 显式导出（§11.2）：聊天页只通过 window.Syntax 使用高亮器
  window.Syntax = Syntax;
})();
