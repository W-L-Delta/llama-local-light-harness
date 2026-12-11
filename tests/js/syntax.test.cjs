// syntax.test.cjs —— 用 Node 直接测代码高亮（web/assets/chat/syntax.js）
//
// 运行：node tests/js/syntax.test.cjs   （退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "..", "..", "web", "assets", "chat", "syntax.js"), "utf8");
const sandbox = { window: {} };
vm.createContext(sandbox);
vm.runInContext(src, sandbox, { filename: "syntax.js" });
const S = sandbox.window.Syntax;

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

check("python 关键字/控制流/函数名/注释/字符串", () => {
  const html = S.render('def add(a, b):\n    """doc"""\n    return a + 1  # n\n', "python", { indent: true });
  assert.ok(html.includes('<span class="tok-kw">def</span>'), html);
  assert.ok(html.includes('<span class="tok-fn">add</span>'), html);
  assert.ok(html.includes('<span class="tok-control">return</span>'), html);
  assert.ok(html.includes('<span class="tok-com"># n</span>'), html);
  assert.ok(html.includes('tok-str">"""doc"""'), html);
  assert.ok(html.includes('<span class="tok-num">1</span>'), html);
});

check("行首缩进只包一层 .ind", () => {
  const html = S.render("if x:\n    y = 1", "python", { indent: true });
  assert.ok(html.includes('<span class="ind">    </span>'), html);
  assert.strictEqual((html.match(/class="ind"/g) || []).length, 1);
  const plain = S.render("if x:\n    y = 1", "python", { indent: false });
  assert.ok(!plain.includes('class="ind"'), plain);
});

check("javascript：const / 数字 / 行注释 / 模板串", () => {
  const html = S.render("const n = 42; // hi\nconst s = `a${n}`;", "javascript");
  assert.ok(html.includes('tok-kw">const'), html);
  assert.ok(html.includes('tok-num">42'), html);
  assert.ok(html.includes('tok-com">// hi'), html);
  assert.ok(html.includes("tok-str\">`a"), html);
});

check("json：键和值分开着色", () => {
  const html = S.render('{"a": 1, "b": true}', "json");
  assert.ok(html.includes('tok-key">"a"'), html);
  assert.ok(html.includes('tok-num">1'), html);
  assert.ok(html.includes('tok-kw">true'), html);
});

check("bash：$VAR 变量与字符串", () => {
  const html = S.render("echo $HOME $1 # c", "bash");
  assert.ok(html.includes('tok-var">$HOME'), html);
  assert.ok(html.includes('tok-var">$1'), html);
  assert.ok(html.includes('tok-com"># c'), html);
  const quoted = S.render('echo "$HOME"', "bash");
  assert.ok(quoted.includes('tok-str">"$HOME"'), quoted);
});

check("html：标签/属性/字符串，且不注入原始 <", () => {
  const html = S.render('<div class="x">hi</div>', "html");
  assert.ok(html.includes('tok-tag">&lt;div'), html);
  assert.ok(html.includes('tok-attr">class'), html);
  assert.ok(html.includes('tok-str">"x"'), html);
  assert.ok(!/<div/.test(html), html);
});

check("转义：字符串里的 <script> 不会变成标签", () => {
  const html = S.render('x = "<script>alert(1)</script>"', "python");
  assert.ok(html.includes("&lt;script&gt;"), html);
  assert.ok(!html.includes("<script>"), html);
});

check("sql 大小写不敏感", () => {
  const html = S.render("SELECT * FROM t WHERE a = 'x'", "sql");
  assert.ok(html.includes('tok-kw">SELECT'), html);
  assert.ok(html.includes('tok-kw">FROM'), html);
});

check("别名与未知语言", () => {
  assert.ok(S.render("const x = 1", "js").includes("tok-kw"));
  assert.ok(S.render("print(1)", "py").includes("tok-fn"));
  assert.strictEqual(S.render("hello", "brainfuck"), "");
  assert.strictEqual(S.render("", "python"), "");
});

check("无语言标注时按特征猜", () => {
  assert.ok(S.render("def f():\n    return 1").includes("lang-python"));
  assert.ok(S.render("const x = 1;\nconsole.log(x)").includes("lang-javascript"));
  assert.strictEqual(S.guess("这只是一段中文散文，不是代码。"), "");
});

check("末尾换行被去掉、tab 变 4 空格", () => {
  const html = S.render("if x:\n\ty = 1\n", "python");
  assert.ok(!html.endsWith("\n</code></pre>"), html);
  assert.ok(html.includes("    y"), html);
});

check("所有语言都能编译（老 V8 不允许重复命名组）", () => {
  const samples = {
    python: "def f(): pass",
    javascript: "const x = 1;",
    typescript: "interface X { a: string }",
    json: '{"a": 1}',
    bash: "echo $HOME",
    powershell: "Write-Host $x",
    c: "int main(void) { return 0; }",
    csharp: "public class A { }",
    java: "public class A { }",
    go: "package main\nfunc main() {}",
    rust: "fn main() { let x = 1; }",
    html: "<div a=\"b\">x</div>",
    css: ".a { color: #fff; }",
    sql: "SELECT 1 FROM t",
    yaml: "a: 1",
    ini: "[s]\nk = v",
  };
  Object.keys(samples).forEach((lang) => {
    const html = S.render(samples[lang], lang);
    assert.ok(html && html.includes("lang-" + lang), lang + " 没编译/没上色：" + html);
  });
});

check("超长代码直接放弃高亮（返回空，调用方退回纯文本）", () => {
  assert.strictEqual(S.render("x".repeat(200001), "python"), "");
});

if (process.exitCode) {
  console.error(`代码高亮测试：${passed} 项通过，存在失败`);
} else {
  console.log(`代码高亮测试：全部通过（${passed} 项）`);
}
