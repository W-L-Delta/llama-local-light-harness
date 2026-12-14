const assert = require("assert"), fs = require("fs"), path = require("path"), vm = require("vm");
const code = fs.readFileSync(path.join(__dirname, "..", "..", "web", "assets", "chat", "pure.js"), "utf8");
const sandbox = { window: {} };
vm.createContext(sandbox); vm.runInContext(code, sandbox, { filename: "pure.js" });
const tk = sandbox.window.thinkingKwargs;
// 跨 realm 对象不能用 deepStrictEqual（原型不是同一个），统一比 JSON
const same = (name, got, want) => assert.strictEqual(JSON.stringify(got), JSON.stringify(want), name);
let n = 0; const fail = [];
function check(name, fn) { try { fn(); n++; } catch (e) { fail.push(name + ": " + e.message); } }
check("auto 不传", () => same("auto", tk({ thinking: "auto", thinking_kwarg: "reasoning_effort", thinking_levels: ["off","high"] }), {}));
check("无能力不传", () => same("none", tk({}), {}));
check("effort high", () => same("high", tk({ thinking: "high", thinking_kwarg: "reasoning_effort", thinking_levels: ["off","high"] }), { reasoning_effort: "high" }));
check("布尔 off->false", () => same("off", tk({ thinking: "off", thinking_kwarg: "enable_thinking", thinking_levels: ["off","on"] }), { enable_thinking: false }));
check("布尔 on->true", () => same("on", tk({ thinking: "on", thinking_kwarg: "enable_thinking", thinking_levels: ["off","on"] }), { enable_thinking: true }));
check("裸 thinking on", () => same("thinking-on", tk({ thinking: "on", thinking_kwarg: "thinking", thinking_levels: ["off","on"] }), { thinking: true }));
check("裸 thinking off", () => same("thinking-off", tk({ thinking: "off", thinking_kwarg: "thinking", thinking_levels: ["off","on"] }), { thinking: false }));
check("不支持档位不传", () => same("unsupported", tk({ thinking: "xhigh", thinking_kwarg: "enable_thinking", thinking_levels: ["off","on"] }), {}));
check("off 走布尔而不是 effort=off", () => same("off-effort", tk({ thinking: "off", thinking_kwarg: "reasoning_effort", thinking_both: true, thinking_levels: ["off","low","high","xhigh"] }), { enable_thinking: false }));
check("低档", () => same("low", tk({ thinking: "low", thinking_kwarg: "reasoning_effort", thinking_levels: ["off","low","high","xhigh"] }), { reasoning_effort: "low" }));
check("off 用 off_kwarg", () => same("off-kw", tk({ thinking: "off", thinking_kwarg: "reasoning_effort", thinking_off_kwarg: "enable_thinking", thinking_levels: ["off","high"] }), { enable_thinking: false }));
check("纯 effort 模板 off 不传", () => same("off-none", tk({ thinking: "off", thinking_kwarg: "reasoning_effort", thinking_levels: ["low","high"] }), {}));
check("不混发", () => { const o = tk({ thinking: "high", thinking_kwarg: "reasoning_effort", thinking_levels: ["high"] }); assert.strictEqual(Object.keys(o).length, 1); assert.ok(!("enable_thinking" in o)); });
if (fail.length) { fail.forEach((f) => console.error("FAIL " + f)); process.exitCode = 1; }
else console.log(`thinkingKwargs: ${n} 项断言全部通过`);
