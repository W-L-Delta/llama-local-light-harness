// module 模式：把 agent-client.js 原件注入页面，直接调 streamAgentTurn() 验证 SSE 消费。

export async function runModuleMode(session, args) {
  const { cdp, sessionId } = session;
  const expression = `(async () => {
    const events = [];
    await window.streamAgentTurn({
      conv: ${JSON.stringify(String(args.conv || ""))},
      prompt: ${JSON.stringify(String(args.prompt))},
      onEvent: (e) => events.push({ type: e.type, data: e.data }),
    });
    return JSON.stringify(events);
  })()`;
  const result = await cdp.send("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    returnByValue: true,
  }, sessionId);
  if (result.exceptionDetails) {
    throw new Error("页面里执行失败：" + JSON.stringify(result.exceptionDetails.text || result.exceptionDetails));
  }
  const events = JSON.parse(result.result.value);
  const types = events.map((e) => e.type);
  const problems = [];
  if (types[0] !== "turn.started") problems.push("第一帧不是 turn.started: " + types.join(","));
  if (!types.includes("turn.finished")) problems.push("没有收到 turn.finished");
  if (!types.includes("message.delta")) problems.push("没有收到任何 message.delta");
  if (problems.length) throw new Error(problems.join(" / "));

  const finished = events[events.length - 1].data || {};
  console.log(JSON.stringify({
    ok: true,
    types,
    finish_reason: finished.finish_reason,
    content: (finished.message || {}).content || "",
  }));
  return 0;
}
