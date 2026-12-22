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

if (process.exitCode) console.error(`\n有断言失败（通过 ${passed} 项）`);
else console.log(`markdown render: ${passed} 项断言全部通过`);
