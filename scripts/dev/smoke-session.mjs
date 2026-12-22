// 浏览器冒烟会话：启动无头 Edge/Chrome、连 CDP、注入 agent-client.js，并提供页面求值助手。

import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { CLIENT, Cdp, sleep, waitForCdp } from "./smoke-lib.mjs";

const DEFAULT_BROWSER = "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";

export async function openSmokeSession(args) {
  const browser = args.browser || DEFAULT_BROWSER;
  const port = Number(args["cdp-port"]);
  const timeout = Number(args.timeout);
  const url = args.url;
  if (!url) throw new Error("缺少 --url");

  const profile = mkdtempSync(join(tmpdir(), "dsh-cdp-"));
  const proc = spawn(browser, [
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    "about:blank",
  ], { stdio: "ignore" });

  let cdp = null;
  const close = async () => {
    if (cdp) {
      try { cdp.ws.close(); } catch (e) { /* ignore */ }
    }
    proc.kill();
    await sleep(300);
    try { rmSync(profile, { recursive: true, force: true }); } catch (e) { /* ignore */ }
  };

  try {
    const version = await waitForCdp(port, Math.min(timeout, 20000));
    const ws = new WebSocket(version.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", () => reject(new Error("CDP WebSocket 连接失败")), { once: true });
    });
    cdp = new Cdp(ws);

    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Runtime.enable", {}, sessionId);

    // 注入与 chat.html 完全相同的 agent-client.js
    const source = readFileSync(CLIENT, "utf8");
    await cdp.send("Page.addScriptToEvaluateOnNewDocument", { source }, sessionId);

    const clientErrors = [];
    cdp.listeners.push((msg) => {
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params && msg.params.exceptionDetails;
        clientErrors.push((d && (d.text || (d.exception && d.exception.description))) || "unknown");
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.level === "error") {
        clientErrors.push(msg.params.args.map((a) => a.value || a.description || "").join(" "));
      }
    });

    const loaded = cdp.once("Page.loadEventFired");
    await cdp.send("Page.navigate", { url }, sessionId);
    await Promise.race([loaded, sleep(15000)]);

    const evaluate = async (expression) => {
      const result = await cdp.send("Runtime.evaluate", {
        expression, awaitPromise: true, returnByValue: true,
      }, sessionId);
      if (result.exceptionDetails) {
        const details = result.exceptionDetails;
        const desc = details.exception && details.exception.description;
        throw new Error("页面里执行失败：" + String(desc || details.text || JSON.stringify(details)));
      }
      return result.result.value;
    };
    const waitFor = async (expression, ms = 30000) => {
      const deadline = Date.now() + ms;
      while (Date.now() < deadline) {
        try {
          if (await evaluate(expression)) return true;
        } catch (e) { /* 页面还没就绪 */ }
        await sleep(250);
      }
      return false;
    };

    const waitForSelector = (selector, ms = 45000) =>
      waitFor(`!!document.querySelector(${JSON.stringify(selector)})`, ms);

    return { cdp, sessionId, evaluate, waitFor, waitForSelector, clientErrors, close };
  } catch (err) {
    await close();
    throw err;
  }
}

export async function captureScreenshot(session, file, { fullPage = false } = {}) {
  const { cdp, sessionId } = session;
  if (!fullPage) {
    const shot = await cdp.send("Page.captureScreenshot", {
      format: "png", captureBeyondViewport: false,
    }, sessionId);
    writeFileSync(file, Buffer.from(shot.data, "base64"));
    return;
  }
  const metrics = await cdp.send("Page.getLayoutMetrics", {}, sessionId);
  const cs = metrics.cssContentSize || metrics.contentSize || {};
  const shot = await cdp.send("Page.captureScreenshot", {
    format: "png", captureBeyondViewport: true,
    clip: { x: 0, y: 0, width: Math.max(1, Math.ceil(cs.width || 1500)), height: Math.min(3200, Math.max(1, Math.ceil(cs.height || 1000))), scale: 1 },
  }, sessionId);
  writeFileSync(file, Buffer.from(shot.data, "base64"));
}
