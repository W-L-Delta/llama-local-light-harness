// sandbox_guard.test.cjs —— 控制台沙箱状态行为：L1 完整风险链与 Linux seccomp 架构提示
//
// 用 node + vm + 最小 DOM stub 跑真实 sandbox.js：
//   - L1 状态行与降级确认框带新边界（仍不隔离网络 / 127.0.0.1:8090 / 自动生成 token + 自动登录 /
//     沙箱内读不到 / L2-L3 / 共享主机），旧「未设 token 等同控制面」不再出现
//   - 非 x86_64 Linux 的状态行显示 seccomp 架构警告（关沙箱也显示）；x86_64 与 Windows 不显示
//   - aarch64 请求 L2 降级 L1 时：架构警告 + L1 自动口令提示 + probe 原因同时出现
"use strict";

const {
  test, ok, makeEnv, consoleSandbox, load, report,
} = require("../_audit_console_env.cjs");

const L1_NEEDLES = ["不隔离网络", "127.0.0.1:8090", "自动生成", "自动登录",
  "沙箱内读不到", "L2/L3", "共享主机", "[panel] token"];
const L1_OLD = ["等同于控制面", "默认无 token", "自行批准待审批操作", "改配置/会话"];
const ARCH_NEEDLES = ["seccomp 系统调用表", "x86_64", "L2/L3", "setsid/setpgid", "Landlock"];

function makeSandboxEnv(extra) {
  const env = makeEnv();
  const sandbox = consoleSandbox(env, Object.assign({
    api: () => new Promise(() => {}),
    addEventListener: () => {},
  }, extra || {}));
  const ctx = load(sandbox, ["sandbox.js"]);
  return { env, sandbox, ctx };
}

function x86Status(overrides) {
  return Object.assign({
    requested: "L1", effective: "L1", supported: "L3", degraded: false, missing: [],
    reasons: {}, features: { fs_isolation: true, net_isolation: true, privilege_hardening: true },
    details: { arch: "x86_64", mechanism: "Landlock FS + seccomp network/syscall" },
    consent_required: false,
  }, overrides || {});
}

function aarch64Status(overrides) {
  const reason = "seccomp 不可用或当前架构尚无过滤表";
  return Object.assign({
    requested: "off", effective: "off", supported: "L1", degraded: false, missing: [],
    reasons: { net_isolation: reason, privilege_hardening: reason },
    features: { fs_isolation: true, net_isolation: false, privilege_hardening: false },
    details: { arch: "aarch64", mechanism: "Landlock FS + seccomp network/syscall" },
    consent_required: false,
  }, overrides || {});
}

function assertContains(text, needles, label) {
  for (const s of needles) {
    ok(text.includes(s), label + " 缺：" + s + "；实际：" + text);
  }
}

function assertAbsent(text, needles, label) {
  for (const s of needles) {
    ok(!text.includes(s), label + " 不应残留旧表述：" + s + "；实际：" + text);
  }
}

(async () => {
  await test("L1 状态行显示完整风险链", async () => {
    const { env, ctx } = makeSandboxEnv();
    ctx.sandboxApply(x86Status());
    const box = env.get("sandboxReasons");
    ok(box.style.display === "", "L1 提醒行应可见");
    assertContains(box.textContent, L1_NEEDLES, "L1 状态行");
    assertAbsent(box.textContent, L1_OLD, "L1 状态行");
    ok(box.textContent.includes("L1"), "应说明 L1 的 shell");
    ok(box.textContent.includes("仍可访问本机回环"), "应说明 L1 仍可访问本机回环");
  });

  await test("x86_64 Linux 无架构警告；非 x86_64 Linux 关闭沙箱时也显示架构警告", async () => {
    const a = makeSandboxEnv();
    a.ctx.sandboxApply(x86Status({ requested: "off", effective: "off", degraded: false, missing: [] }));
    ok(a.env.get("sandboxReasons").style.display === "none", "x86_64 未启用时不应有提示行");

    const b = makeSandboxEnv();
    b.ctx.sandboxApply(aarch64Status());
    const box = b.env.get("sandboxReasons");
    ok(box.style.display === "", "aarch64 架构提示应在沙箱状态里可见");
    assertContains(box.textContent, ARCH_NEEDLES, "架构警告");
    ok(!box.textContent.includes("127.0.0.1:8090"), "未启用/未选 L1 时不应混入 L1 风险链");
  });

  await test("aarch64 请求 L2 降级 L1：架构提示 + L1 风险链 + 缺失原因，确认框也带 L1 风险链", async () => {
    const seen = [];
    const { env, ctx } = makeSandboxEnv({
      confirm: (msg) => { seen.push(msg); return false; },
    });
    ctx.sandboxApply(aarch64Status({
      requested: "L2", effective: "L1", degraded: true, missing: ["net_isolation"],
      consent_required: true,
    }));
    const box = env.get("sandboxReasons");
    assertContains(box.textContent, ARCH_NEEDLES.concat(L1_NEEDLES), "降级状态行");
    ok(box.textContent.includes("网络隔离")
      && box.textContent.includes("seccomp 不可用或当前架构尚无过滤表"), "应显示 probe 给出的缺失原因");
    ok(env.get("sandboxAcceptRow").style.display === "", "未确认的降级应显示确认按钮");

    await ctx.sandboxAcceptRisk();
    ok(seen.length === 1, "sandboxAcceptRisk 应弹一次确认，实际：" + seen.length);
    assertContains(seen[0], L1_NEEDLES, "降级确认框");
    assertAbsent(seen[0], L1_OLD, "降级确认框");
  });

  await test("Windows 状态（无 details.arch）不显示架构警告", async () => {
    const { env, ctx } = makeSandboxEnv();
    ctx.sandboxApply({
      requested: "off", effective: "off", supported: "L2", degraded: false, missing: [],
      reasons: {}, features: { fs_isolation: true, net_isolation: true, privilege_hardening: false },
      details: { mechanism: "AppContainer + workspace ACL" }, consent_required: false,
    });
    ok(env.get("sandboxReasons").style.display === "none", "Windows 不应出现 Linux 架构提示");
  });

  report();
})();
