// markdown_xss.test.cjs —— F-07：md()/esc() 的 HTML 转义 / XSS 回归
//
// md() 是聊天页唯一把模型输出拼进 innerHTML 的主路径（render-msg.js 用 mdCached→md）。
// 这里不依赖浏览器：加载真实 pure.js + core.js + markdown.js（无 katex/Syntax ⇒ 走兜底路径），
// 断言所有危险标签/属性在进入 HTML 前已被转义，且常见 markdown 结构仍正常渲染。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const sandbox = { window: {}, navigator: { userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)" } };
sandbox.window = sandbox;
sandbox.document = {
  getElementById: () => null,
  addEventListener() {},
  querySelectorAll: () => [],
  documentElement: { style: {}, lang: "" },
};
vm.createContext(sandbox);
for (const rel of ["web/assets/chat/pure.js", "web/assets/chat/core.js", "web/assets/chat/markdown.js"]) {
  vm.runInContext(fs.readFileSync(path.join(ROOT, rel), "utf8"), sandbox, { filename: rel });
}
const md = sandbox.md;
const esc = sandbox.esc;

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed += 1;
  } catch (e) {
    console.error(`FAIL ${name}: ${e.message}`);
    process.exitCode = 1;
  }
}
const noRawTags = (html, tags) => {
  for (const t of tags) {
    assert.ok(!html.includes(t), `输出里出现了未转义的 ${t}：${html.slice(0, 200)}`);
  }
};

check("esc：五类字符全部转义", () => {
  assert.strictEqual(esc(`<img src="x" onerror='alert(1)'>&`),
    "&lt;img src=&quot;x&quot; onerror=&#39;alert(1)&#39;&gt;&amp;");
});

check("md：裸 <img onerror> 被转义", () => {
  const out = md("<img src=x onerror=alert(1)>");
  noRawTags(out, ["<img"]);
  assert.ok(out.includes("&lt;img src=x onerror=alert(1)&gt;"));
  assert.ok(!/<img[^>]*onerror=/i.test(out));
});

check("md：<script> 被转义", () => {
  const out = md("<script>alert(1)</script>");
  noRawTags(out, ["<script", "</script>"]);
  assert.ok(out.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
});

check("md：粗体/标题/引用里的标签都被转义", () => {
  for (const src of ["**<svg onload=alert(1)>**", "# <iframe src=//evil>", "> <object data=x>", "- <img src=x onerror=1>"]) {
    const out = md(src);
    noRawTags(out, ["<svg", "<iframe", "<object", "<img"]);
  }
  const bold = md("**<svg onload=alert(1)>**");
  assert.ok(bold.includes("<strong>") && bold.includes("&lt;svg onload=alert(1)&gt;"));
});

check("md：'><img onerror> 属性逃逸被转义", () => {
  const out = md('# "><img src=x onerror=alert(1)>');
  noRawTags(out, ["<img"]);
  assert.ok(out.includes("&quot;&gt;&lt;img"));
  assert.ok(out.startsWith("<h1>"));
});

check("md：表格单元格里的 HTML 被转义", () => {
  const out = md("| a | b |\n|---|---|\n| <script>x</script> | <img src=x onerror=1> |");
  noRawTags(out, ["<script", "<img", "<svg"]);
  assert.ok(out.includes("<table>") && out.includes("&lt;script&gt;"));
});

check("md：围栏代码块（无高亮器兜底）内容被转义", () => {
  const out = md("```html\n<script>alert(1)</script>\n```");
  noRawTags(out, ["<script"]);
  assert.ok(out.includes("<pre><code>") && out.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
});

check("md：行内代码内容被转义", () => {
  const out = md("`<b>x</b>`");
  noRawTags(out, ["<b>"]);
  assert.ok(out.includes("<code>&lt;b&gt;x&lt;/b&gt;</code>"));
});

check("md：javascript: 链接被拒绝（不产出 <a>/href）", () => {
  const out = md("[click](javascript:alert(1))");
  noRawTags(out, ["<a ", "href="]);
  assert.ok(out.includes("javascript:alert(1)"));
});

check("md：公式分支（无 katex）不引入原始 HTML", () => {
  const out = md("$<img src=x onerror=1>$");
  noRawTags(out, ["<img"]);
});

check("md：& 不重复转义、已有实体不二次转义", () => {
  const out = md("a & b");
  assert.ok(out.includes("a &amp; b"));
  assert.ok(!out.includes("&amp;amp;"));
});

check("md：正常 markdown 结构仍工作（回归）", () => {
  const out = md("# 标题\n\n- 一\n- 二\n\n**粗** 和 *斜*");
  assert.ok(out.includes("<h1>标题</h1>"));
  assert.ok(out.includes("<ul><li>一</li><li>二</li></ul>"));
  assert.ok(out.includes("<strong>粗</strong>") && out.includes("<em>斜</em>"));
});

check("md：粗体里嵌斜体和行内代码（X-06 渲染测试）", () => {
  const out = md("**粗体里嵌 *斜体* 和 `代码`，看是否正确渲染而不是原样输出。**");
  assert.ok(out.includes("<strong>粗体里嵌 <em>斜体</em> 和 <code>代码</code>，看是否正确渲染而不是原样输出。</strong>"));
  assert.ok(!out.includes("**粗体里嵌"));
});

check("md：单下划线斜体，但颜文字里的 _ 不跨格配对", () => {
  const italic = md("_单下划线斜体_");
  assert.ok(italic.includes("<em>单下划线斜体</em>"));
  const kaomoji = md("(・_・?)、(⊙_⊙)、Σ(°△°\\|)");
  assert.ok(kaomoji.includes("(・_・?)"));
  assert.ok(!kaomoji.includes("<em>"));
  assert.ok(!kaomoji.includes("\\|"));
});

check("md：反斜杠转义星号不被解析成强调", () => {
  const out = md("连续星号：\\*\\*转义的星号\\*\\* 与 **真正的粗体** 同时出现。");
  assert.ok(out.includes("连续星号：**转义的星号** 与 <strong>真正的粗体</strong>"));
  assert.ok(!out.includes("<em>"));
});

check("md：表格里的转义管道和行内代码管道不拆列", () => {
  const escaped = md("| 情绪 | 颜文字 |\n|---|---|\n| 疑问 | (・_・?)、Σ(°△°\\|) |");
  assert.strictEqual((escaped.match(/<td>/g) || []).length, 2);
  assert.ok(escaped.includes("Σ(°△°|)"));
  const code = md("| a | b |\n|---|---|\n| `x|y` | z |");
  assert.strictEqual((code.match(/<td>/g) || []).length, 2);
  assert.ok(code.includes("<code>x|y</code>"));
  const kaomoji = md("| 情绪 | 颜文字 |\n|---|---|\n| 疑问 | (・_・?)、Σ(°△°|) |");
  assert.strictEqual((kaomoji.match(/<td>/g) || []).length, 2, "未转义的颜文字竖线不应长出孤儿列");
  assert.ok(kaomoji.includes("Σ(°△°|)"));
});

check("md：粗斜体组合", () => {
  const out = md("**粗体**、***粗斜体***、~~删除~~");
  assert.ok(out.includes("<strong>粗体</strong>"));
  assert.ok(out.includes("<strong><em>粗斜体</em></strong>"));
  assert.ok(out.includes("<del>删除</del>"));
});

if (process.exitCode) {
  console.error(`\n有断言失败（通过 ${passed} 项）`);
} else {
  console.log(`md/esc xss: ${passed} 项断言全部通过`);
}
