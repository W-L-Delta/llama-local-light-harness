// markdown_render.test.cjs —— rendering-test coverage for links, quotes, lists and table alignment.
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
let passed = 0;
function check(name, fn) {
  try { fn(); passed += 1; }
  catch (e) { console.error(`FAIL ${name}: ${e.message}`); process.exitCode = 1; }
}

check("links: normal, title and autolink", () => {
  const one = md("[Markdown 官方文档](https://daringfireball.net/projects/markdown/)");
  assert.ok(one.includes('<a href="https://daringfireball.net/projects/markdown/" target="_blank" rel="noopener noreferrer">Markdown 官方文档</a>'), one);
  const title = md('[示例网站](https://example.com "鼠标悬停提示")');
  assert.ok(title.includes('title="鼠标悬停提示"'), title);
  const auto = md("<https://example.com>");
  assert.ok(auto.includes('<a href="https://example.com" target="_blank" rel="noopener noreferrer">https://example.com</a>'), auto);
  assert.ok(!auto.includes("&lt;https://example.com&gt;"), auto);
  const mail = md("<mailto:user@example.com>");
  assert.ok(mail.includes('<a href="mailto:user@example.com"'), mail);
});

check("links: unsafe schemes stay literal and never become anchors", () => {
  for (const src of ["[x](javascript:alert(1))", "[x](data:text/html,hi)", "[x](vbscript:msgbox(1))"]) {
    const out = md(src);
    assert.ok(!out.includes("<a "), out);
    assert.ok(!out.includes("href="), out);
    assert.ok(out.includes("x"), out);
  }
});

check("links: inline formatting and code inside label are preserved", () => {
  const out = md("[**粗体**和`code`](https://example.com)");
  assert.ok(out.includes('<strong>粗体</strong>'), out);
  assert.ok(out.includes("<code>code</code>"), out);
  assert.ok(out.includes('href="https://example.com"'), out);
});

check("quotes: nested depth renders nested blockquotes", () => {
  const out = md("> 第一行\n> 第二行\n>> 嵌套第一行\n>> 嵌套第二行");
  assert.ok(out.includes("<blockquote>第一行<br>第二行<blockquote>嵌套第一行<br>嵌套第二行</blockquote></blockquote>"), out);
  assert.ok(!out.includes("&gt; 嵌套"), out);
});

check("lists: unordered and ordered nesting", () => {
  const ul = md("- 水果\n  - 苹果\n    - 红富士\n    - 青苹果\n  - 香蕉\n- 蔬菜\n  - 胡萝卜\n- 主食");
  assert.ok(ul.includes("<ul><li>水果<ul><li>苹果<ul><li>红富士</li><li>青苹果</li></ul></li><li>香蕉</li></ul></li><li>蔬菜<ul><li>胡萝卜</li></ul></li><li>主食</li></ul>"), ul);
  const ol = md("1. 准备工作\n   1. 安装依赖\n   2. 配置环境\n2. 开始开发\n3. 部署上线");
  assert.ok(ol.includes("<ol><li>准备工作<ol><li>安装依赖</li><li>配置环境</li></ol></li><li>开始开发</li><li>部署上线</li></ol>"), ol);
});

check("lists: task checkboxes render disabled and checked correctly", () => {
  const out = md("- [x] 已完成的任务\n- [ ] 未完成的任务\n- [x] 另一个已完成项");
  assert.ok(out.includes('class="task-item"'), out);
  assert.strictEqual((out.match(/class="md-task" type="checkbox" disabled checked/g) || []).length, 2, out);
  assert.strictEqual((out.match(/class="md-task" type="checkbox" disabled>/g) || []).length, 1, out);
  assert.ok(!out.includes("[x]"), out);
  assert.ok(!out.includes("[ ]"), out);
});

check("tables: colon alignment applies to header and body cells", () => {
  const out = md("| 功能 | 状态 | 优先级 |\n|:---|:---:|---:|\n| 标题 | ✅ 正常 | 高 |");
  assert.ok(out.includes('<th style="text-align:center">状态</th>'), out);
  assert.ok(out.includes('<th style="text-align:right">优先级</th>'), out);
  assert.ok(out.includes('<td style="text-align:center">✅ 正常</td>'), out);
  assert.ok(out.includes('<td style="text-align:right">高</td>'), out);
});

check("quotes: fenced code inside a blockquote strips the > prefixes", () => {
  const out = md("> 引用里嵌代码：\n> ```python\n> x = 1\n> ```");
  assert.ok(out.includes("<blockquote>"), out);
  assert.ok(out.includes("<pre><code>x = 1</code></pre>"), out);
  assert.ok(!out.includes("&gt; x"), "代码里不能带 > 前缀：" + out);
  assert.ok(!out.includes("&gt; </code>"), "末尾不能多一行 >：" + out);
  assert.ok(!out.includes("```"), "围栏标记不能残留：" + out);
  // 普通（非引用）围栏与引用纯文本行为不变
  assert.ok(md("```python\nx = 1\n```").includes("<pre><code>x = 1</code></pre>"));
  assert.ok(md("> 第一行\n> 第二行").includes("<blockquote>第一行<br>第二行</blockquote>"));
  // 嵌套深度的引用围栏也剥对应层数
  const deep = md(">> 嵌套引用\n>> ```bash\n>> echo ok\n>> ```");
  assert.ok(deep.includes("<blockquote><blockquote>"), deep);
  assert.ok(deep.includes("echo ok"), deep);
  assert.ok(!deep.includes("&gt; echo"), deep);
});

check("links: bare http(s) URLs are autolinked, with surrounding punctuation kept outside", () => {
  const out = md("自动链接：https://github.com 和 http://example.com/a?x=1&y=2。");
  assert.ok(out.includes('<a href="https://github.com" target="_blank" rel="noopener noreferrer">https://github.com</a>'), out);
  assert.ok(out.includes('<a href="http://example.com/a?x=1&amp;y=2" target="_blank" rel="noopener noreferrer">http://example.com/a?x=1&amp;y=2</a>'), out);
  assert.ok(out.includes("</a>。</p>"), "句号不能进链接：" + out);
  const both = md("[显式](https://a.example) 和 https://b.example/path");
  assert.strictEqual((both.match(/<a /g) || []).length, 2, both);
  assert.ok(both.includes('href="https://a.example"') && both.includes('href="https://b.example/path"'), both);
  // 行内代码里的 URL 不能被变成链接；非 http(s) scheme 不变锚点
  assert.ok(!md("`https://example.com`").includes("<a "));
  assert.ok(!md("javascript:alert(1)").includes("<a "));
  assert.ok(!md("data:text/html,hi").includes("<a "));
  // 括号平衡：URL 自带的 ) 保留，句子包起来的 ) 留在链接外
  const paren = md("(见 https://en.wikipedia.org/wiki/Test_(example))");
  assert.ok(paren.includes('href="https://en.wikipedia.org/wiki/Test_(example)"'), paren);
});

check("code fences: empty fenced block still renders as an empty pre", () => {
  const out = md("```\n```");
  assert.ok(out.includes("<pre><code></code></pre>"), out);
});

if (process.exitCode) console.error(`\n有断言失败（通过 ${passed} 项）`);
else console.log(`markdown render: ${passed} 项断言全部通过`);
