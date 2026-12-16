// workspaces.js：没有「总工作区」时，从已存在的工作区目录推断根目录。
// 背景（2026-12-13 实测反馈）：设置里的 rootWorkspace 被清空后，即使已经建过工作区，
// 每次进入聊天页都会弹「选择总工作区」；推断出根目录后就不会再弹。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = path.join(__dirname, "..", "..", "web", "assets", "chat", "workspaces.js");
const sandbox = { window: {}, console };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(src, "utf8"), sandbox, { filename: "workspaces.js" });

let passed = 0;
function ok(cond, message) {
  assert.ok(cond, message);
  passed += 1;
}
function eq(actual, expected, message) {
  assert.strictEqual(JSON.stringify(actual), JSON.stringify(expected), message);
  passed += 1;
}

const infer = sandbox.window.rootFromWorkspaces;
ok(typeof infer === "function", "rootFromWorkspaces 已导出");

function withWorkspaces(list) {
  sandbox.state = { settings: {}, workspaces: list };
  return infer();
}

// Windows 路径：取工作区目录的父目录
eq(withWorkspaces([{ folder: "D:\\llama-workspaces\\默认工作区" }]), "D:\\llama-workspaces", "Windows 父目录");
eq(withWorkspaces([{ folder: "D:\\llama-workspaces\\ws\\" }]), "D:\\llama-workspaces", "去掉尾部分隔符");
// Linux 路径
eq(withWorkspaces([{ folder: "/home/me/ws/alpha" }]), "/home/me/ws", "Linux 父目录");
// 第一个有 folder 的工作区说了算；空 folder 跳过
eq(withWorkspaces([{ folder: "" }, { folder: "E:\\roots\\b" }]), "E:\\roots", "跳过空 folder");
// 没有工作区 / 工作区直接在盘符根下：不推断（避免把盘符根当总工作区）
eq(withWorkspaces([]), "", "没有工作区");
eq(withWorkspaces([{ folder: "D:\\ws" }]), "", "盘符根下不推断");
eq(withWorkspaces([{ folder: "/ws" }]), "", "文件系统根下不推断");

console.log(`workspace_root.js: ${passed} 项断言全部通过`);
