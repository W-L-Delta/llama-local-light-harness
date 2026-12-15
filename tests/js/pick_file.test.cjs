// pick-file.test.cjs —— W9 共享文件选择桥（外壳 postMessage / 浏览器 API 回退）
// 运行：node tests/js/pick_file.test.cjs
const assert = require("assert"), fs = require("fs"), path = require("path"), vm = require("vm");
const code = fs.readFileSync(path.join(__dirname, "..", "..", "panel", "assets", "ui", "pick-file.js"), "utf8");
let n = 0; const fail = [];
async function check(name, fn) { try { await fn(); n++; } catch (e) { fail.push(name + ": " + e.message); } }

function load(extra) {
  const sandbox = Object.assign({
    window: {}, setTimeout: setTimeout, clearTimeout: clearTimeout,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: false }) }),
  }, extra || {});
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: "pick-file.js" });
  return sandbox;
}

(async () => {
  // 纯浏览器：走 POST /api/pick-file，路径原样返回
  {
    const calls = [];
    const sb = load({
      fetch: async (url, opts) => {
        calls.push({ url, opts });
        return { ok: true, status: 200, json: async () => ({ ok: true, path: "D:\\models\\a b.gguf" }) };
      },
    });
    await check("浏览器成功", async () => {
      const r = await sb.window.pickFile("model", "D:\\models", "选择模型文件");
      assert.strictEqual(r.ok, true);
      assert.strictEqual(r.path, "D:\\models\\a b.gguf");
      assert.strictEqual(calls[0].url, "/api/pick-file");
      assert.strictEqual(calls[0].opts.method, "POST");
      const body = JSON.parse(calls[0].opts.body);
      assert.strictEqual(body.kind, "model");
      assert.strictEqual(body.start_dir, "D:\\models");
      assert.strictEqual(body.title, "选择模型文件");
    });
  }

  // 取消：ok:false + canceled:true，不算错误
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: false, canceled: true }) }),
    });
    await check("取消不报错", async () => {
      const r = await sb.window.pickFile("engram", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.canceled, true);
      assert.strictEqual(r.error, "");
    });
  }

  // 后端明确错误（无桌面会话）原样传回给 UI
  {
    const sb = load({
      fetch: async () => ({ ok: false, status: 400, json: async () => ({ error: "当前无桌面会话，请手填路径" }) }),
    });
    await check("无桌面错误可读", async () => {
      const r = await sb.window.pickFile("mmproj", "");
      assert.strictEqual(r.ok, false);
      assert.ok(r.error.includes("当前无桌面会话"));
    });
  }

  // 非 .gguf 即使后端返回也不接受
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: true, path: "D:\\models\\a.txt" }) }),
    });
    await check("拒绝非 gguf", async () => {
      const r = await sb.window.pickFile("mtp", "");
      assert.strictEqual(r.ok, false);
      assert.ok(r.error.includes(".gguf"));
    });
  }

  // server kind 不套用 .gguf 限制（llama-server 无扩展名在 Linux 也合法）
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200,
        json: async () => ({ ok: true, path: "D:\\llama.cpp\\bin\\cuda\\llama-server.exe" }) }),
    });
    await check("server 允许 exe", async () => {
      const r = await sb.window.pickFile("server", "");
      assert.strictEqual(r.ok, true);
      assert.strictEqual(r.path, "D:\\llama.cpp\\bin\\cuda\\llama-server.exe");
    });
  }

  // 新外壳：用 WebView2 postMessage 桥，不走 API
  {
    let listener = null, posted = null, called = 0;
    const sb = load({
      window: {
        __tlhPickFileShell: true,
        chrome: {
          webview: {
            postMessage: (text) => {
              posted = JSON.parse(text);
              setTimeout(() => listener({
                data: { type: "pick-file-result", id: posted.id, ok: true, path: "D:\\models\\b.gguf" },
              }), 0);
            },
            addEventListener: (_ev, fn) => { listener = fn; },
          },
        },
      },
      fetch: async () => { called++; return { ok: true, status: 200, json: async () => ({}) }; },
    });
    await check("外壳桥成功", async () => {
      const r = await sb.window.pickFile("model", "", "标题");
      assert.strictEqual(r.ok, true);
      assert.strictEqual(r.path, "D:\\models\\b.gguf");
      assert.strictEqual(posted.type, "pick-file");
      assert.strictEqual(posted.kind, "model");
      assert.strictEqual(called, 0);
    });
  }

  // 外壳取消
  {
    let listener = null, posted = null;
    const sb = load({
      window: {
        __tlhPickFileShell: true,
        chrome: {
          webview: {
            postMessage: (text) => {
              posted = JSON.parse(text);
              setTimeout(() => listener({
                data: { type: "pick-file-result", id: posted.id, ok: false, canceled: true },
              }), 0);
            },
            addEventListener: (_ev, fn) => { listener = fn; },
          },
        },
      },
    });
    await check("外壳取消", async () => {
      const r = await sb.window.pickFile("mmproj", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.canceled, true);
    });
  }

  if (fail.length) {
    fail.forEach((f) => console.error("FAIL " + f));
    process.exitCode = 1;
  } else {
    console.log(`pick-file: ${n} 项断言全部通过`);
  }
})();
