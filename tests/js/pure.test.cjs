// pure.test.cjs —— 用 Node 直接测聊天前端的纯函数
//
// 为什么这层重要：前端是 classic script，平时只能靠 CDP 冒烟。把这些不碰 DOM 的
// 函数集中到 web/assets/chat/pure.js 之后，就可以像后端一样写断言、跑 CI。
//
// 运行：node tests/js/pure.test.cjs   （退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const purePath = path.join(__dirname, "..", "..", "web", "assets", "chat", "pure.js");
const code = fs.readFileSync(purePath, "utf8");

// pure.js 只依赖 window：给一个干净的沙箱，不引 DOM
const sandbox = { window: {} };
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: "pure.js" });
const P = sandbox.window;

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed++;
  } catch (e) {
    console.error(`FAIL ${name}: ${e.message}`);
    process.exitCode = 1;
  }
}

// ---- buildSystem 显式接管（高级）----
check("systemOverride 未开启返回 null（用内置组装）", () => {
  assert.strictEqual(P.systemOverride({}), null);
  assert.strictEqual(P.systemOverride({ sysOverride: false, sysOverrideText: "x" }), null);
});
check("systemOverride 开启返回自定义文本（trim）", () => {
  assert.strictEqual(P.systemOverride({ sysOverride: true, sysOverrideText: "  你是猫娘  " }), "你是猫娘");
});
check("systemOverride 开启但空文本返回空串（接管为空）", () => {
  assert.strictEqual(P.systemOverride({ sysOverride: true, sysOverrideText: "" }), "");
  assert.strictEqual(P.systemOverride({ sysOverride: true }), "");
});

// ---- fmtTok：token 数的紧凑显示 ----

check("fmtTok 小于 1000 原样输出", () => {
  assert.strictEqual(P.fmtTok(0), "0");
  assert.strictEqual(P.fmtTok(999), "999");
});
check("fmtTok 千分位", () => {
  assert.strictEqual(P.fmtTok(1500), "1.5K");
  assert.strictEqual(P.fmtTok(12345), "12K");
});
check("fmtTok 百万", () => {
  assert.strictEqual(P.fmtTok(1234567), "1.2M");
});
check("fmtTok 非法输入归零", () => {
  assert.strictEqual(P.fmtTok(-5), "0");
  assert.strictEqual(P.fmtTok("abc"), "0");
  assert.strictEqual(P.fmtTok(null), "0");
});

// ---- fmtClock：HH:MM ----
check("fmtClock 补零", () => {
  const s = P.fmtClock(Date.now());
  assert.match(s, /^\d{2}:\d{2}$/);
});

// ---- sanitizeAnswer：去掉开头的 think 残片 ----
check("sanitizeAnswer 去前导空白", () => {
  assert.strictEqual(P.sanitizeAnswer("   hello"), "hello");
});
check("sanitizeAnswer 去开头 think 标签", () => {
  assert.strictEqual(P.sanitizeAnswer("<think>abc"), "abc");
  assert.strictEqual(P.sanitizeAnswer("</think>abc"), "abc");
});
check("sanitizeAnswer 空输入", () => {
  assert.strictEqual(P.sanitizeAnswer(""), "");
  assert.strictEqual(P.sanitizeAnswer(null), "");
});

// ---- looksLikeCode：粘贴内容要不要自动包成代码块 ----
check("looksLikeCode 认代码", () => {
  assert.strictEqual(P.looksLikeCode("const a = 1;\nfunction f() { return a; }"), true);
  assert.strictEqual(P.looksLikeCode("#include <stdio.h>\nint main() { return 0; }"), true);
});
check("looksLikeCode 不认中文散文", () => {
  assert.strictEqual(P.looksLikeCode("今天天气不错，我们出去走走吧。"), false);
  assert.strictEqual(P.looksLikeCode(""), false);
});

// ---- estimateTokens：粗算上下文 ----
check("estimateTokens 按字符数折算", () => {
  assert.strictEqual(P.estimateTokens({ messages: [{ content: "abcd" }] }), 3); // round(4/1.6)
  assert.strictEqual(P.estimateTokens({ messages: [] }), 0);
  assert.strictEqual(P.estimateTokens(null), 0);
});
check("estimateTokens 计入图片与工具调用", () => {
  const n = P.estimateTokens({ messages: [{ content: "", images: [1], tool_calls: [{ function: { arguments: "12345" } }] }] });
  assert.ok(n > 500, `图片应折算成较大的 token 数，实际 ${n}`);
});

// ---- ctxCut / estimateTokens(from)：摘要裁剪 ----
check("ctxCut 没有摘要时是 0", () => {
  assert.strictEqual(P.ctxCut({ messages: [{}, {}] }), 0);
  assert.strictEqual(P.ctxCut(null), 0);
});
check("ctxCut 夹在合法范围", () => {
  assert.strictEqual(P.ctxCut({ messages: [{}, {}, {}], summaryUpTo: 2 }), 2);
  assert.strictEqual(P.ctxCut({ messages: [{}, {}], summaryUpTo: 9 }), 2);
  assert.strictEqual(P.ctxCut({ messages: [{}, {}], summaryUpTo: -3 }), 0);
});
check("estimateTokens 只算裁剪之后的消息", () => {
  const conv = { messages: [{ content: "x".repeat(1600) }, { content: "abcd" }], summaryUpTo: 1 };
  assert.strictEqual(P.estimateTokens(conv), 1003);        // (1600+4)/1.6 = 1002.5
  assert.strictEqual(P.estimateTokens(conv, P.ctxCut(conv)), 3);   // 只看 "abcd"
});
check("estimateTokens 起点越界时归零", () => {
  assert.strictEqual(P.estimateTokens({ messages: [{ content: "abcd" }] }, 5), 0);
  assert.strictEqual(P.estimateTokens(null, 3), 0);
});

// ---- 旧控制面纯函数已删除（DC-01/07）：不能再从 window 上冒出来 ----
check("旧控制面纯函数不再导出", () => {
  for (const gone of ["capReasoning", "MAX_REASONING", "thinkingKwargs",
    "permissionNotice", "permissionNoticeFromSignatures", "parseSseLine", "mergeToolCalls",
    "isAbortError", "abortError", "decodeTps", "countTurns", "splitIndex"]) {
    assert.strictEqual(P[gone], undefined, `${gone} 应该已从 pure.js 删除`);
  }
});

// ---- inNativeShell：决定设置里要不要出现「控制台」入口 ----
check("inNativeShell 有任一桥就算原生壳", () => {
  assert.strictEqual(P.inNativeShell(true, false), true);
  assert.strictEqual(P.inNativeShell(false, true), true);
  assert.strictEqual(P.inNativeShell(true, true), true);
});
check("inNativeShell 纯浏览器为 false", () => {
  assert.strictEqual(P.inNativeShell(false, false), false);
  assert.strictEqual(P.inNativeShell(0, null), false);
  assert.strictEqual(P.inNativeShell(undefined, undefined), false);
});

// ---- codeIndent：代码块只标行首缩进（F-04） ----
check("codeIndent 只包行首缩进", () => {
  assert.strictEqual(
    P.codeIndent("    a\n  b\nc"),
    '<span class="ind">    </span>a\n<span class="ind">  </span>b\nc',
  );
});
check("codeIndent 不碰行内与行尾空格", () => {
  assert.strictEqual(P.codeIndent("  a = 1  "), '<span class="ind">  </span>a = 1  ');
  assert.strictEqual(P.codeIndent("a b c"), "a b c");
});
check("codeIndent 空输入", () => {
  assert.strictEqual(P.codeIndent(""), "");
  assert.strictEqual(P.codeIndent(null), "");
  assert.strictEqual(P.codeIndent(undefined), "");
});
check("codeIndent 元素数量只跟行数有关", () => {
  const body = Array.from({ length: 50 }, () => "    x = 1  ;").join("\n");
  const out = P.codeIndent(body);
  assert.strictEqual((out.match(/class="ind"/g) || []).length, 50);
  assert.ok(!/class="sp"/.test(out), "不许再用逐空格的 sp span");
  // 旧写法在这种情况下会生成上千个 span，直接把 DOM 撑爆；现在只有行数那么多
  assert.ok(out.length < body.length * 3, `输出不该比原文大一个量级：${out.length}`);
});
check("codeIndent tab 交给上游换算（这里只认空格）", () => {
  assert.strictEqual(P.codeIndent("\ta"), "\ta");
});

// （旧 decodeTps / isAbortError / abortError 已随旧控制面删除：速度与中止判定在服务端；
//  前端现役纯函数见上。）

if (process.exitCode) {
  console.error(`\n有断言失败（通过 ${passed} 项）`);
} else {
  console.log(`pure.js: ${passed} 项断言全部通过`);
}
