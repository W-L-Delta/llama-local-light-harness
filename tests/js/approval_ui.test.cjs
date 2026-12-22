// approval_ui.test.cjs —— SEC-01：审批弹窗的 remember 只能来自显式勾选
//
// tools-ui.js 是 classic script，但 approveTool 只依赖少数全局符号。这里用 vm
// 给一个干净沙箱，把 dialog / trustPolicy 等替换成桩，直接测：
//   * 没渲染 #apRemember（kind / risk / never 模式）时 remember 必须是 false；
//   * 「始终允许」复选框存在时，只有勾上才 remember=true。
// 旧实现是 `remember: rb ? !!rb.checked : true`，一次允许就变成永久/全类授权。
//
// 另含 S-05/F-10 的 C 方案文案回归：never 下工作区内写/删/shell 不弹窗，
// 只有越界路径与超限仍会问；弹窗只在真实可达场景（越界写 / 超限）出现。
//
// 运行：node tests/js/approval_ui.test.cjs   （退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const uiPath = path.join(__dirname, "..", "..", "web", "assets", "chat", "tools-ui.js");
const code = fs.readFileSync(uiPath, "utf8");

const sandbox = {
  window: {},
  // 每次用例覆盖这三个桩
  trustPolicy: () => ({ ask: "kind", level: "standard", steps: 3 }),
  dialog: () => { throw new Error("dialog 桩没装"); },
  I18N: { t: (s) => s },
  esc: (s) => String(s),
  toolKind: () => "write",
  riskOf: () => "mid",
  KIND_LABEL: { write: "写入" },
  RISK_LABEL: { mid: "中等风险" },
  TRUST_LABEL: { standard: "标准", strict: "严格", loose: "宽松", never: "从不" },
  ASK_LABEL: { kind: "按类询问", always: "每次都问", risk: "只问高危", never: "从不询问（越界/超限仍问）" },
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: "tools-ui.js" });
const approveTool = sandbox.window.approveTool;

let passed = 0;
const failures = [];
function check(name, fn) {
  return Promise.resolve()
    .then(fn)
    .then(() => { passed++; })
    .catch((e) => { failures.push(`${name}: ${e.message}`); });
}

// 模拟 dialog：把 body 记到 captured，再按「点了允许」触发 onOpen/onclick。
let captured = null;
function clickAllow({ hasRemember, rememberChecked }) {
  captured = null;
  sandbox.dialog = (opts) => {
    captured = opts;
    return new Promise((resolve) => {
      const yes = {};
      const checkbox = hasRemember ? { checked: !!rememberChecked } : null;
      const box = {
        querySelector(sel) {
          if (sel === "[data-yes]") return yes;
          if (sel === "#apRemember") return checkbox;
          return null;
        },
      };
      opts.onOpen(box, (v) => resolve(v));
      yes.onclick();     // 点「允许」
    });
  };
}
function setAsk(ask) {
  sandbox.trustPolicy = () => ({ ask, level: "standard", steps: 3 });
}

const main = async () => {
  // kind（标准）：没有「始终允许」复选框 → remember 必须 false
  await check("kind 模式无复选框时 remember=false", async () => {
    setAsk("kind");
    clickAllow({ hasRemember: false });
    const ans = await approveTool("write_file", { path: "a.txt" }, { kind: "write", risk: "mid" });
    assert.strictEqual(ans.ok, true);
    assert.strictEqual(ans.remember, false, "没有复选框却返回了 remember=true");
    assert.ok(!/id="apRemember"/.test(captured.body), "kind 模式不该渲染始终允许复选框");
  });

  // risk（宽松）：同上，批准一次不能变成永久放行
  await check("risk 模式无复选框时 remember=false", async () => {
    setAsk("risk");
    clickAllow({ hasRemember: false });
    const ans = await approveTool("edit_file", { path: "a.txt" }, { kind: "write", risk: "high" });
    assert.strictEqual(ans.remember, false);
    assert.ok(!/id="apRemember"/.test(captured.body), "risk 模式不该渲染始终允许复选框");
  });

  // always：复选框存在但没勾 → false
  await check("always 模式复选框未勾时 remember=false", async () => {
    setAsk("always");
    clickAllow({ hasRemember: true, rememberChecked: false });
    const ans = await approveTool("run_command", { command: "echo hi" }, { kind: "exec", risk: "high" });
    assert.strictEqual(ans.remember, false);
    assert.ok(/id="apRemember"/.test(captured.body), "always 模式必须渲染复选框");
  });

  // always：显式勾选 → true（唯一的 grant 入口）
  await check("always 模式显式勾选才 remember=true", async () => {
    setAsk("always");
    clickAllow({ hasRemember: true, rememberChecked: true });
    const ans = await approveTool("run_command", { command: "echo hi" }, { kind: "exec", risk: "high" });
    assert.strictEqual(ans.remember, true);
  });

  // never 模式下真实可达的弹窗：越界写（始终强制确认）没有复选框，remember 必须 false
  await check("never 模式越界写确认无复选框时 remember=false", async () => {
    setAsk("never");
    clickAllow({ hasRemember: false });
    const ans = await approveTool("write_file", { path: "../outside.txt" }, { kind: "write", risk: "high" });
    assert.strictEqual(ans.remember, false);
    assert.ok(/只有越界路径/.test(captured.body), "never 提示应写清只有越界/超限仍会问");
    assert.ok(!/高危除外|各确认一次/.test(captured.body), "弹窗不应再出现旧 B 方案文案");
  });

  // ---- S-05/F-10：shell 提示按询问策略区分，never 下不再说「每次都会确认」 ----
  await check("always 模式 shell 提示仍是每次确认", async () => {
    setAsk("always");
    clickAllow({ hasRemember: true, rememberChecked: false });
    await approveTool("run_command", { command: "echo hi" }, { kind: "exec", risk: "high" });
    assert.ok(/执行命令每次都会确认一次/.test(captured.body), "always 下应说明每次确认");
  });

  await check("kind 模式 shell 提示写明同类只问一次 + 超限每次", async () => {
    setAsk("kind");
    clickAllow({ hasRemember: false });
    await approveTool("run_command", { command: "echo hi" }, { kind: "exec", risk: "high" });
    assert.ok(/同类只问一次/.test(captured.body) && /超过本轮限额/.test(captured.body),
      "kind 下应说明同类只问一次、超限后每次");
    assert.ok(!/执行命令每次都会确认一次/.test(captured.body), "kind 下不该说每次都确认");
  });

  await check("never 模式 shell 提示写明默认不再确认", async () => {
    setAsk("never");
    clickAllow({ hasRemember: false });
    await approveTool("run_command", { command: "echo hi" }, { kind: "exec", risk: "high" });
    assert.ok(/执行命令默认不再确认/.test(captured.body), "never 下 shell 应说明默认不再确认");
    assert.ok(!/执行命令每次都会确认一次/.test(captured.body), "never 下不该说每次都确认");
  });

  await check("弹窗不再出现旧文案「从不询问（高危除外）」/「各确认一次」", async () => {
    for (const ask of ["always", "kind", "risk", "never"]) {
      setAsk(ask);
      clickAllow({ hasRemember: ask === "always", rememberChecked: false });
      await approveTool("write_file", { path: "a.txt" }, { kind: "write", risk: "high" });
      assert.ok(!/从不询问（高危除外）|仍会各确认一次/.test(captured.body), `${ask} 模式仍有旧 B 文案`);
    }
  });

  if (failures.length) {
    failures.forEach((f) => console.error("FAIL " + f));
    console.error(`\n有断言失败（通过 ${passed} 项）`);
    process.exitCode = 1;
  } else {
    console.log(`tools-ui.js approveTool: ${passed} 项断言全部通过`);
  }
};

main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
