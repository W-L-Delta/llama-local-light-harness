// tools_policy.test.cjs —— P2-20：相对路径也要按 workspace 解析后再判越界
//
// 旧实现：`outsideWorkspace()` 看到不是绝对路径就直接返回 false（视为工作区内），
// 于是 `../../Windows/System32/x` 这类相对穿越在「宽松（只问高危）」模式下被算成
// mid、不弹窗。后端 approval.py 有同一处问题。这里用 vm 直接跑 tools-policy.js
// 的 outsideWorkspace / riskOf，覆盖 Windows / POSIX 两套路径语义。
//
// 运行：node tests/js/tools_policy.test.cjs   （退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const policyPath = path.join(__dirname, "..", "..", "web", "assets", "chat", "tools-policy.js");
const code = fs.readFileSync(policyPath, "utf8");

function makeSandbox(userAgent) {
  const document = { addEventListener() {} };
  const sandbox = {
    window: {},
    navigator: { userAgent },
    document,
    console,
    // 加载阶段用不到，但给几个桩避免以后加代码时 ReferenceError
    I18N: { t: (s) => s },
    apiGet: async () => ({}),
    apiPost: async () => ({}),
    $: () => null,
    toast: () => {},
    dialog: async () => false,
    save: () => {},
    state: {},
    modelCatalog: [],
    modelId: "",
    ws: () => null,
  };
  // toolCfg 是模块内 let 变量，通过 window 上的访问器赋值才会落到闭包里
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: "tools-policy.js" });
  return sandbox;
}

// 工具分类现在只有一个来源：后端 /api/tools 的 catalog（kind 字段，审计 S1）。
// 沙箱里也要给一份，否则 toolKind() 只能回落成 "other"、riskOf 会全部算 mid。
const TOOLS = [
  { name: "write", kind: "write" }, { name: "edit", kind: "write" },
  { name: "read", kind: "read" }, { name: "delete", kind: "delete" },
  { name: "shell", kind: "exec" }, { name: "web_fetch", kind: "web" },
];

function cfg(workspace) {
  return { level: "full", tools: TOOLS, workspace, max_rounds: 8 };
}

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

const WINDOWS_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)";
const LINUX_UA = "Mozilla/5.0 (X11; Linux x86_64)";

// ---------------- Windows 语义 ----------------
const win = makeSandbox(WINDOWS_UA);
win.window.toolCfg = cfg("D:/llama-local/workspace");
const outside = win.window.outsideWorkspace;

check("Windows：工作区内相对路径不算越界", () => {
  assert.strictEqual(outside("a.txt"), false);
  assert.strictEqual(outside("sub\\a.txt"), false);
  assert.strictEqual(outside("sub/../a.txt"), false);
  assert.strictEqual(outside("./"), false);
});

check("Windows：../../ 相对穿越算越界", () => {
  assert.strictEqual(outside("../../Windows/System32/evil.dll"), true);
  assert.strictEqual(outside("..\\..\\Windows\\System32\\evil.dll"), true);
  assert.strictEqual(outside("../other/file.txt"), true);
});

check("Windows：绝对路径先解析再判越界", () => {
  assert.strictEqual(outside("D:\\llama-local\\workspace\\a.txt"), false);
  assert.strictEqual(outside("D:/LLAMA-LOCAL/WORKSPACE/a.txt"), false, "Windows 不分大小写");
  assert.strictEqual(outside("D:/llama-local/workspace"), false, "工作区根本身在内");
  assert.strictEqual(outside("D:/llama-local/workspace2/a.txt"), true, "前缀相同但不是子目录");
  assert.strictEqual(outside("C:/Windows/System32/x"), true);
});

check("Windows：相对路径不能借 .. 逃回工作区外再回来", () => {
  assert.strictEqual(outside("sub/../../workspace/a.txt"), false, "折叠后仍在工作区内");
  assert.strictEqual(outside("sub/../../workspace2/a.txt"), true);
});

check("Windows：riskOf 把越界写算 high", () => {
  const riskOf = win.window.riskOf;
  assert.strictEqual(riskOf("write", { path: "../../evil.txt" }), "high");
  assert.strictEqual(riskOf("write", { file: "../../evil.txt" }), "high");
  assert.strictEqual(riskOf("write", { dir: "../../evil" }), "high");
  assert.strictEqual(riskOf("write", { path: "a.txt" }), "mid");
  assert.strictEqual(riskOf("read", { path: "../../etc/passwd" }), "low");
});

check("Windows：workspace 文件夹优先于默认工作区", () => {
  win.ws = () => ({ folder: "D:/other-ws" });
  try {
    assert.strictEqual(outside("a.txt"), false);
    assert.strictEqual(outside("D:/llama-local/workspace/a.txt"), true);
    assert.strictEqual(outside("../../x"), true);
  } finally {
    win.ws = () => null;
  }
});

check("Windows：没有沙箱根时一律按越界", () => {
  win.window.toolCfg = cfg("");
  try {
    assert.strictEqual(outside("a.txt"), true);
  } finally {
    win.window.toolCfg = cfg("D:/llama-local/workspace");
  }
});

// ---------------- POSIX 语义 ----------------
const posix = makeSandbox(LINUX_UA);
posix.window.toolCfg = cfg("/home/me/ws");
const pOutside = posix.window.outsideWorkspace;

check("POSIX：相对路径按 workspace 解析", () => {
  assert.strictEqual(pOutside("a.txt"), false);
  assert.strictEqual(pOutside("sub/../a.txt"), false);
  assert.strictEqual(pOutside("../../etc/passwd"), true);
  assert.strictEqual(pOutside("sub/../../../etc/passwd"), true);
});

check("POSIX：绝对路径边界", () => {
  assert.strictEqual(pOutside("/home/me/ws/a.md"), false);
  assert.strictEqual(pOutside("/home/me/ws2/a.md"), true);
  assert.strictEqual(pOutside("/etc/passwd"), true);
});

check("POSIX：盘符路径按相对路径处理（和后端 pathlib 一致）", () => {
  // Linux 上 Path("C:/x").is_absolute() == false，会拼到工作区下面
  assert.strictEqual(pOutside("C:/x"), false);
});

check("POSIX：沙箱根是 / 时所有绝对路径都在内", () => {
  posix.window.toolCfg = cfg("/");
  try {
    assert.strictEqual(pOutside("/etc/passwd"), false);
    assert.strictEqual(pOutside("a.txt"), false);
  } finally {
    posix.window.toolCfg = cfg("/home/me/ws");
  }
});

check("normPath 仍保持原语义", () => {
  assert.strictEqual(win.window.normPath("D:\\a\\b\\"), "d:/a/b");
  assert.strictEqual(posix.window.normPath("/a/b/"), "/a/b");
});

if (process.exitCode) {
  console.error(`\n有断言失败（通过 ${passed} 项）`);
} else {
  console.log(`tools-policy.js outsideWorkspace: ${passed} 项断言全部通过`);
}
