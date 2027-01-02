// pick_files.test.cjs —— 多选文件选择桥（window.pickFiles）与单文件 pickFile 兼容
// 运行：node tests/js/pick_files.test.cjs
const assert = require("assert"), fs = require("fs"), path = require("path"), vm = require("vm");
const code = fs.readFileSync(path.join(__dirname, "..", "..", "panel", "assets", "ui", "pick-file.js"), "utf8");
let n = 0; const fail = [];
async function check(name, fn) { try { await fn(); n++; } catch (e) { fail.push(name + ": " + e.message); } }
// vm 里的对象/数组与主 realm 原型不同，比较前先转成本 realm 的普通值
function plain(value) { return JSON.parse(JSON.stringify(value)); }

function load(extra) {
  const sandbox = Object.assign({
    window: {}, setTimeout: setTimeout, clearTimeout: clearTimeout,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: false }) }),
  }, extra || {});
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: "pick-file.js" });
  return sandbox;
}

function httpReply(status, body, calls) {
  return async (url, opts) => {
    calls.push({ url, opts });
    return {
      ok: status >= 200 && status < 300, status,
      json: async () => body,
    };
  };
}

function shellWindow(reply, sink) {
  return {
    __tlhPickFileShell: true,
    chrome: {
      webview: {
        postMessage: (text) => {
          const posted = JSON.parse(text);
          sink.messages.push(posted);
          const data = typeof reply === "function" ? reply(posted) : reply;
          setTimeout(() => sink.listener({
            data: Object.assign({ type: "pick-file-result", id: posted.id }, data),
          }), 0);
        },
        addEventListener: (_ev, fn) => { sink.listener = fn; },
      },
    },
  };
}

(async () => {
  // 纯浏览器：pickFiles 发送 multi:true，返回 paths 数组（附 path=paths[0]）
  {
    const calls = [];
    const sb = load({
      fetch: httpReply(200, {
        ok: true, path: "D:\\lora\\a.gguf",
        paths: ["D:\\lora\\a.gguf", "D:\\lora\\b c.gguf"],
      }, calls),
    });
    await check("浏览器多选 lora 成功", async () => {
      const r = await sb.window.pickFiles("lora", "D:\\lora", "选择 LoRA 文件");
      assert.deepStrictEqual(plain(r), {
        ok: true, canceled: false, path: "D:\\lora\\a.gguf",
        paths: ["D:\\lora\\a.gguf", "D:\\lora\\b c.gguf"], error: "",
      });
      assert.strictEqual(calls[0].url, "/api/pick-file");
      assert.strictEqual(calls[0].opts.method, "POST");
      const body = JSON.parse(calls[0].opts.body);
      assert.strictEqual(body.kind, "lora");
      assert.strictEqual(body.multi, true);
      assert.strictEqual(body.start_dir, "D:\\lora");
      assert.strictEqual(body.title, "选择 LoRA 文件");
    });
  }

  // 纯浏览器：skill 多选，返回 .md 列表
  {
    const calls = [];
    const sb = load({
      fetch: httpReply(200, {
        ok: true, paths: ["D:\\skills\\a.md", "D:\\skills\\b.md"],
      }, calls),
    });
    await check("浏览器多选 skill 成功", async () => {
      const r = await sb.window.pickFiles("skill", "", "");
      assert.strictEqual(r.ok, true);
      assert.deepStrictEqual(plain(r.paths), ["D:\\skills\\a.md", "D:\\skills\\b.md"]);
      assert.strictEqual(r.path, "D:\\skills\\a.md");
      const body = JSON.parse(calls[0].opts.body);
      assert.strictEqual(body.kind, "skill");
      assert.strictEqual(body.multi, true);
    });
  }

  // 旧后端只返回 path 时，pickFiles 退化为单元素 paths
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200,
        json: async () => ({ ok: true, path: "D:\\models\\solo.gguf" }) }),
    });
    await check("只有 path 时回退为单元素 paths", async () => {
      const r = await sb.window.pickFiles("model", "", "");
      assert.strictEqual(r.ok, true);
      assert.deepStrictEqual(plain(r.paths), ["D:\\models\\solo.gguf"]);
      assert.strictEqual(r.path, "D:\\models\\solo.gguf");
    });
  }

  // 取消
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: false, canceled: true }) }),
    });
    await check("浏览器多选取消", async () => {
      const r = await sb.window.pickFiles("lora", "");
      assert.deepStrictEqual(plain(r), { ok: false, canceled: true, path: "", paths: [], error: "" });
    });
  }

  // 后端错误（无桌面会话）可见
  {
    const sb = load({
      fetch: httpReply(400, { error: "当前无桌面会话，请手填路径" }, []),
    });
    await check("浏览器多选错误可读", async () => {
      const r = await sb.window.pickFiles("skill", "");
      assert.deepStrictEqual(plain(r), {
        ok: false, canceled: false, path: "", paths: [],
        error: "当前无桌面会话，请手填路径",
      });
    });
  }

  // 后端返回 ok 但没有路径：转成错误
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: true, paths: [] }) }),
    });
    await check("空 paths 视为没有返回路径", async () => {
      const r = await sb.window.pickFiles("lora", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.canceled, false);
      assert.ok(r.error.includes("没有返回路径"));
    });
  }

  // 逐项校验扩展名：lora 只 .gguf、skill 只 .md、其它沿用 .gguf
  {
    const sb = load({
      fetch: httpReply(200, { ok: true, paths: ["D:\\lora\\a.gguf", "D:\\lora\\b.txt"] }, []),
    });
    await check("lora 混入非 gguf 被拒", async () => {
      const r = await sb.window.pickFiles("lora", "");
      assert.strictEqual(r.ok, false);
      assert.deepStrictEqual(plain(r.paths), []);
      assert.strictEqual(r.error, "只能选择 .gguf 文件");
    });
  }
  {
    const sb = load({
      fetch: httpReply(200, { ok: true, paths: ["D:\\skills\\a.md", "D:\\skills\\b.gguf"] }, []),
    });
    await check("skill 混入非 md 被拒", async () => {
      const r = await sb.window.pickFiles("skill", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.error, "只能选择 .md 文件");
    });
  }
  {
    const sb = load({
      fetch: httpReply(200, { ok: true, paths: ["D:\\models\\a.txt"] }, []),
    });
    await check("其它 kind 按 gguf 规则校验", async () => {
      const r = await sb.window.pickFiles("model", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.error, "只能选择 .gguf 文件");
    });
  }
  {
    const sb = load({
      fetch: httpReply(200, { ok: true, paths: ["/usr/bin/llama-server", "/opt/llama-server"] }, []),
    });
    await check("server 多选不套用扩展名限制", async () => {
      const r = await sb.window.pickFiles("server", "");
      assert.strictEqual(r.ok, true);
      assert.deepStrictEqual(plain(r.paths), ["/usr/bin/llama-server", "/opt/llama-server"]);
    });
  }

  // 新外壳：pickFiles 发送 multi:true，解析外壳返回的 paths
  {
    const sink = { messages: [], listener: null };
    let called = 0;
    const sb = load({
      window: shellWindow(() => ({
        ok: true, path: "D:\\lora\\a.gguf",
        paths: ["D:\\lora\\a.gguf", "D:\\lora\\b.gguf"],
      }), sink),
      fetch: async () => { called++; return { ok: true, status: 200, json: async () => ({}) }; },
    });
    await check("外壳多选 lora 成功", async () => {
      const r = await sb.window.pickFiles("lora", "D:\\lora", "选择 LoRA 文件");
      assert.deepStrictEqual(plain(r), {
        ok: true, canceled: false, path: "D:\\lora\\a.gguf",
        paths: ["D:\\lora\\a.gguf", "D:\\lora\\b.gguf"], error: "",
      });
      const posted = sink.messages[0];
      assert.strictEqual(posted.type, "pick-file");
      assert.strictEqual(posted.kind, "lora");
      assert.strictEqual(posted.multi, true);
      assert.strictEqual(posted.startDir, "D:\\lora");
      assert.strictEqual(posted.title, "选择 LoRA 文件");
      assert.strictEqual(called, 0);
    });
  }

  // 新外壳：只有 paths 数组（无 path）也能解析
  {
    const sink = { messages: [], listener: null };
    const sb = load({
      window: shellWindow(posted => ({
        ok: true, paths: ["D:\\skills\\x.md", "D:\\skills\\中文 技能.md"],
      }), sink),
    });
    await check("外壳多选 skill 只返回 paths", async () => {
      const r = await sb.window.pickFiles("skill", "", "");
      assert.strictEqual(r.ok, true);
      assert.deepStrictEqual(plain(r.paths), ["D:\\skills\\x.md", "D:\\skills\\中文 技能.md"]);
      assert.strictEqual(r.path, "D:\\skills\\x.md");
      assert.strictEqual(sink.messages[0].multi, true);
    });
  }

  // 新外壳：取消 / 另一个对话框已打开 / 扩展名不符
  {
    const sink = { messages: [], listener: null };
    const sb = load({
      window: shellWindow(() => ({ ok: false, canceled: true }), sink),
    });
    await check("外壳多选取消", async () => {
      const r = await sb.window.pickFiles("lora", "");
      assert.deepStrictEqual(plain(r), { ok: false, canceled: true, path: "", paths: [], error: "" });
    });
  }
  {
    const sink = { messages: [], listener: null };
    const sb = load({
      window: shellWindow(() => ({ ok: false, error: "另一个文件选择框已经打开" }), sink),
    });
    await check("外壳多选忙错误原样返回", async () => {
      const r = await sb.window.pickFiles("lora", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.canceled, false);
      assert.strictEqual(r.error, "另一个文件选择框已经打开");
    });
  }
  {
    const sink = { messages: [], listener: null };
    const sb = load({
      window: shellWindow(() => ({ ok: true, paths: ["D:\\lora\\a.txt"] }), sink),
    });
    await check("外壳多选非 gguf 被拒", async () => {
      const r = await sb.window.pickFiles("lora", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.error, "只能选择 .gguf 文件");
    });
  }
  {
    const sink = { messages: [], listener: null };
    const sb = load({
      window: shellWindow(() => ({ ok: true, paths: ["D:\\skills\\a.gguf"] }), sink),
    });
    await check("外壳多选非 md 被拒", async () => {
      const r = await sb.window.pickFiles("skill", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.error, "只能选择 .md 文件");
    });
  }

  // ---- pickFile 单文件旧行为保持 ----
  {
    const calls = [];
    const sb = load({
      fetch: httpReply(200, { ok: true, path: "D:\\models\\a.gguf" }, calls),
    });
    await check("pickFile 仍发送单文件请求且形状不变", async () => {
      const r = await sb.window.pickFile("model", "D:\\models", "标题");
      assert.deepStrictEqual(plain(r), {
        ok: true, canceled: false, path: "D:\\models\\a.gguf", error: "",
      });
      const body = JSON.parse(calls[0].opts.body);
      assert.strictEqual(body.multi, undefined);
    });
  }
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200,
        json: async () => ({ ok: true, paths: ["D:\\x\\a.md"], path: "D:\\x\\a.md" }) }),
    });
    await check("pickFile skill 接受 .md", async () => {
      const r = await sb.window.pickFile("skill", "");
      assert.strictEqual(r.ok, true);
      assert.strictEqual(r.path, "D:\\x\\a.md");
    });
  }
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200,
        json: async () => ({ ok: true, path: "D:\\x\\a.gguf" }) }),
    });
    await check("pickFile skill 拒绝非 md", async () => {
      const r = await sb.window.pickFile("skill", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.error, "只能选择 .md 文件");
    });
  }
  {
    const sb = load({
      fetch: async () => ({ ok: true, status: 200,
        json: async () => ({ ok: true, path: "D:\\x\\a.txt" }) }),
    });
    await check("pickFile lora 拒绝非 gguf", async () => {
      const r = await sb.window.pickFile("lora", "");
      assert.strictEqual(r.ok, false);
      assert.strictEqual(r.error, "只能选择 .gguf 文件");
    });
  }
  {
    const sink = { messages: [], listener: null };
    const sb = load({
      window: shellWindow(() => ({ ok: true, path: "D:\\lora\\a.gguf" }), sink),
    });
    await check("pickFile 外壳单文件不带 multi", async () => {
      const r = await sb.window.pickFile("lora", "", "");
      assert.deepStrictEqual(plain(r), {
        ok: true, canceled: false, path: "D:\\lora\\a.gguf", error: "",
      });
      assert.strictEqual(sink.messages[0].multi, undefined);
    });
  }

  if (fail.length) {
    fail.forEach((f) => console.error("FAIL " + f));
    process.exitCode = 1;
  } else {
    console.log(`pick-files: ${n} 项断言全部通过`);
  }
})();
