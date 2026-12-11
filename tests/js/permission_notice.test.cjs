const assert = require("assert"), fs = require("fs"), path = require("path"), vm = require("vm");
const code = fs.readFileSync(path.join(__dirname, "..", "..", "web", "assets", "chat", "pure.js"), "utf8");
const sandbox = { window: {} };
vm.createContext(sandbox); vm.runInContext(code, sandbox, { filename: "pure.js" });
const notice = sandbox.window.permissionNotice;
let n = 0; const fail = [];
function check(name, fn) { try { fn(); n++; } catch (e) { fail.push(name + ": " + e.message); } }
check("无变化返回空", () => assert.strictEqual(notice({perm:"read",tools:["read"]},{perm:"read",tools:["read"]}), ""));
check("升级含已提升和工具名", () => { const t = notice({perm:"read",tools:["read"]},{perm:"write",tools:["read","write"]}); assert.ok(t.includes("已提升")); assert.ok(t.includes("可写")); assert.ok(t.includes("write")); });
check("降级含已降低", () => { const t = notice({perm:"write",tools:["read","write"]},{perm:"read",tools:["read"]}); assert.ok(t.includes("已降低")); assert.ok(t.includes("只读")); });
check("工具变化也算更新", () => { const t = notice({perm:"full",tools:["read"]},{perm:"full",tools:["read","shell"]}); assert.ok(t.includes("已更新")); assert.ok(t.includes("shell")); });
check("列出被移除的工具", () => { const t = notice({perm:"full",tools:["read","shell"]},{perm:"read",tools:["read"]}); assert.ok(t.includes("已不可用")); assert.ok(t.includes("shell")); });
check("空工具列表", () => assert.ok(notice({perm:"read",tools:["read"]},{perm:"off",tools:[]}).includes("没有可用工具")));

// 回归：签名是 JSON 的 {perm, tools}。历史 bug 是把 [perm, tools] 数组直接传进
// permissionNotice（按对象读属性全是 undefined），导致模型永远收不到变更。
const bridge = sandbox.window.permissionNoticeFromSignatures;
check("桥：对象签名升级能提醒", () => {
  const t = bridge(JSON.stringify({perm:"read",tools:["read"]}),
                  JSON.stringify({perm:"write",tools:["read","write"]}));
  assert.ok(t.includes("已提升"), t);
  assert.ok(t.includes("write"), t);
});
check("桥：旧数组签名也能提醒（兼容）", () => {
  const t = bridge(JSON.stringify(["read",["read"]]), JSON.stringify(["full",["read","shell"]]));
  assert.ok(t.includes("已提升"), t);
  assert.ok(t.includes("shell"), t);
});
check("桥：无变化返回空", () => {
  const s = JSON.stringify({perm:"read",tools:["read"]});
  assert.strictEqual(bridge(s, s), "");
});
check("桥：坏 JSON / 空值安全返回空", () => {
  assert.strictEqual(bridge("not json", "{}"), "");
  assert.strictEqual(bridge(null, null), "");
  assert.strictEqual(bridge("[]", "[]"), "");
});

if (fail.length) { fail.forEach((f) => console.error("FAIL " + f)); process.exitCode = 1; }
else console.log(`permissionNotice: ${n} 项断言全部通过`);
