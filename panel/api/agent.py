# -*- coding: utf-8 -*-
"""HTTP 适配：`/api/agent/run`（非流式）与 `/api/agent/stream`（SSE）。

**薄适配层**：这里不推导权限、不写循环、不组装 prompt。权威来自 `agent.view`，
循环在 `agent.loop`，装配在 `agent.runtime`。请求体只认三个字段：

    {"conv": "...", "prompt": "...", "summary_up_to": 0}

`level` / `workspace` / `role` 即使出现在请求体里也**不会被读取**（设计文档 §5.4）：
`_prepare()` 直接把整个 payload 丢掉，只取上面三个。要伪造权限，得先改服务端会话文件。

阶段 2 的定位是"并行运行"：老的浏览器控制面仍是默认路径，这里是开关后面的新路径，
所以两者都不写会话文件——落库所有权在阶段 3 切换。
"""

from __future__ import annotations

import json

from agent import runtime
from agent.events import encode
from agent.prompt import attach_files
from agent.loop import run_turn

MAX_PROMPT = 20000


def post_0_agent_run(h, path, payload, A):  # noqa: N802 - 路由函数命名跟随其它 handler
    """非流式：跑完整个回合，一次性返回收尾消息与事件类型序列。

    注意这里 **不开交互式审批**：非流式请求没法把 `tool.approval` 送到用户面前，
    等 300 秒票据只会把请求挂死。需要写操作请用 `/api/agent/stream`。
    """
    try:
        ctx = _prepare(payload, interactive=False)
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)

    events = list(run_turn(**ctx))
    final = events[-1]
    return h._json({
        "ok": final.finish_reason in ("stop", "length", "tool_calls"),
        "finish_reason": final.finish_reason,
        "message": final.message,
        "usage": final.usage,
        "tool_calls": _tool_calls(events),
        "events": [e.type for e in events],
    })


def post_1_agent_stream(h, path, payload, A):  # noqa: N802
    """流式：每个协议事件一帧 SSE，`turn.finished` / `error` 之后关闭连接。

    落库所有权在服务端：`session` 注入的是 `_SessionSink`，loop 每产出一条消息
    就写进会话文件（浏览器不再整包写会话）。客户端中途断开时不是简单放弃：
    先把取消信号打上，再把生成器**排空**——loop 会在下一个检查点收尾并把
    "中断"占位写进会话，用户下次打开还能看到半截回答。
    """
    from agent.cancel import CancelSignal

    try:
        ctx = _prepare(payload)
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)

    signal = CancelSignal()
    ctx["signal"] = signal
    if not h._stream_start():
        return                       # 长连接额度已满，_stream_start 已经回过 503
    write_ok = True
    try:
        for event in run_turn(**ctx):
            if not write_ok:
                continue             # 已经断了：只排空，不再写
            frame = "event: {0}\ndata: {1}\n\n".format(
                event.type, json.dumps(encode(event), ensure_ascii=False, separators=(",", ":")))
            if not h._stream_write(frame):
                write_ok = False
                signal.abort("客户端断开")
    finally:
        h._stream_end()


def post_2_agent_upload(h, path, payload, A):  # noqa: N802
    """上传一张图片：浏览器只发名字 + base64，编码与落盘都在服务端。

    返回 `{id, name, mime, bytes}`；跑一轮时把这些 id 放进 `attachments`。
    大小/类型限制见 `agent/attachments.py`（magic bytes 判断，不看扩展名）。
    """
    from agent import attachments

    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    try:
        stored = attachments.save(payload.get("name"), payload.get("data"))
    except attachments.AttachmentError as exc:
        return h._error(str(exc), 400)
    # 顺手清一次过期文件：上传频率不高，成本可以忽略
    try:
        attachments.cleanup()
    except Exception:  # noqa: BLE001 - 清理失败不该让上传失败
        pass
    return h._json({"ok": True, **stored.as_dict()})


# ---------------------------------------------------------------- 内部


def _prepare(payload, *, interactive: bool = True) -> dict:
    """校验请求体并装配好 `run_turn` 的参数。

    上下文在这里统一处理（设计文档 §5.7：只有 Python 一份实现）：
    先读存量历史与摘要 → 必要时压缩 → 再把提问写进会话 → 交给 loop。
    """
    if not isinstance(payload, dict):
        raise runtime.RuntimeError_("请求体必须是 JSON 对象")
    regen = bool(payload.get("regen"))
    prompt = str(payload.get("prompt") or "").strip()
    if not regen:
        if not prompt:
            raise runtime.RuntimeError_("缺少 prompt")
        if len(prompt) > MAX_PROMPT:
            raise runtime.RuntimeError_(f"prompt 太长（上限 {MAX_PROMPT} 字符）")

    conv = str(payload.get("conv") or "").strip()
    view = runtime.resolve_view(conv)
    lang = _lang(payload.get("lang"))
    summary_up_to = _int_or(payload.get("summary_up_to"), 0)

    from agent import sessions
    history = sessions.load_messages(view.conv)

    if regen:
        # 重新生成：把最后一条 user 之后的回答（含工具往返）丢掉，复用那条提问。
        # 服务端做这件事，浏览器不需要再整包改写会话。
        kept = sessions.drop_after_last_user(view.conv)
        if kept is None:
            raise runtime.RuntimeError_("没有可重新生成的一轮")
        prompt = str(kept.get("content") or "").strip()
        if not prompt:
            raise runtime.RuntimeError_("上一轮提问是空的，无法重新生成")
        history = sessions.load_messages(view.conv)

    summary, summary_up_to = _maybe_summarize(view, history)

    # 文本附件在服务端拼进正文（与旧路径逐字一致），图片走 image_url 分段
    try:
        content = attach_files(prompt, payload.get("files") or [])
    except ValueError as exc:
        raise runtime.RuntimeError_(str(exc)) from exc

    user_message: dict = {"role": "user", "content": content}
    images = _attachment_images(payload.get("attachments"))
    if images:
        user_message["images"] = images

    # 用户这条消息也要落库：loop 只写它自己产出的消息，提问由调用方先写
    # （与旧路径的时点一致：先落提问，再跑回答）。重新生成时提问已经在会话里了。
    sink = None if regen else _make_session(view.conv, _title_for(prompt))
    if sink is not None:
        sink.append(user_message)
    else:
        sink = _make_session(view.conv, "")   # 只写这一轮的回答，标题不动

    return {
        "view": view,
        "user_message": user_message,
        "history": history,
        "summary": summary,
        "prompt_input": runtime.prompt_input_for(view),
        "tools": runtime.tools_schema(view, lang),
        "chat_template_kwargs": runtime.thinking_kwargs(view),
        "transport": runtime.make_transport(),
        # 交互式：档位用会话的；需要人工审批的调用会先发 tool.approval 事件，
        # 等前端调 /api/tools/confirm/decide 再继续（loop 负责等，见 agent/loop.py）。
        "executor": runtime.make_executor(view, headless=False, interactive=interactive),
        "summary_up_to": max(0, summary_up_to),
        "session": sink,
    }


def _maybe_summarize(view, history) -> tuple[str, int]:
    """压缩较早的历史；任何一步失败都当作"这轮不压"，不能影响对话本身。"""
    from agent import sessions, summarize

    try:
        meta = sessions.read_meta(view.conv)
        summary = meta.get("summary", "")
        up_to = int(meta.get("summary_up_to") or 0)
        cfg = runtime.chat_cfg()
        used = int(meta.get("ctx_used") or 0) or summarize.estimate_tokens(history, up_to)
        plan = summarize.plan(
            history, summary_up_to=up_to, used=used, limit=runtime.ctx_limit(view),
            threshold=float(cfg.get("sum_threshold") or summarize.DEFAULT_THRESHOLD),
            keep=int(cfg.get("sum_keep") or summarize.DEFAULT_KEEP),
            enabled=cfg.get("summarize") is not False,
        )
        if not plan["should"]:
            return summary, up_to
        body = summarize.build_body(history, start=plan["from"], upto=plan["upto"],
                                    prev_summary=summary)
        if not body:
            return summary, up_to
        text = runtime.make_transport().complete(
            summarize.request_payload(view.alias, body))
        if not text:
            return summary, up_to
        applied = summarize.apply(history, text, plan["upto"])
        sessions.set_summary(view.conv, applied["summary"], applied["summary_up_to"])
        return applied["summary"], applied["summary_up_to"]
    except Exception:  # noqa: BLE001 - 摘要只是优化，失败就别挡对话
        return "", 0


class _SessionSink:
    """把 loop 产出的消息写回会话文件（agent 是写入方）。"""

    def __init__(self, conv: str, title: str = "") -> None:
        self.conv = conv
        self.title = title
        self.written = 0

    def append(self, message: dict) -> None:
        from agent import sessions

        # 标题只跟着第一条消息写一次，之后留空（否则每轮都会覆盖用户改过的标题）
        title = self.title if self.written == 0 else None
        sessions.append(self.conv, message, title=title)
        self.written += 1
        if message.get("interrupted"):
            # 中断轮：提问上也要带标记，否则前端不给「删除这一轮」的入口
            sessions.mark_last_user_interrupted(self.conv)


def _make_session(conv: str, title: str = ""):
    """默认写会话；测试会把它替换成 None（假 handler 不该碰真实会话文件）。"""
    return _SessionSink(conv, title)


def _title_for(prompt: str) -> str:
    """与前端 `autoTitle` 同口径：压空白、截 24 字。"""
    text = " ".join(str(prompt or "").split())
    return text[:24] or "新会话"


def _attachment_images(raw) -> list[str]:
    """`attachments: ["<id>"]` → data URL 列表（服务端编码；坏 id 静默跳过）。"""
    if not isinstance(raw, list) or not raw:
        return []
    from agent import attachments

    return attachments.as_message_images([x for x in raw if isinstance(x, str)][:8])


def _tool_calls(events) -> list[dict]:
    """把 tool.call / tool.result 按 call_id 配成一张表，方便调用方核对。"""
    calls: dict[str, dict] = {}
    for event in events:
        if event.type == "tool.call":
            calls[event.call_id] = {"call_id": event.call_id, "name": event.name,
                                    "arguments": event.arguments, "ok": None, "output": ""}
        elif event.type == "tool.result" and event.call_id in calls:
            calls[event.call_id]["ok"] = event.ok
            calls[event.call_id]["output"] = event.output
            calls[event.call_id]["truncated"] = event.truncated
    return list(calls.values())


def _lang(raw) -> str:
    """工具描述用哪种语言：只认 zh / en，其它一律按中文（不影响任何判定）。"""
    text = str(raw or "").strip().lower()
    return "en" if text.startswith("en") else "zh"


def _int_or(raw, default: int) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


ROUTES = {
    "/api/agent/run": post_0_agent_run,
    "/api/agent/stream": post_1_agent_stream,
    "/api/agent/upload": post_2_agent_upload,
}
