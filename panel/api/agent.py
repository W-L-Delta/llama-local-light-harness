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
import time

from agent import runtime
from agent.events import encode
from agent.prompt import MAX_FILES, attach_files
from agent.loop import run_turn

MAX_PROMPT = 20000


def post_0_agent_run(h, path, payload, A):  # noqa: N802 - 路由函数命名跟随其它 handler
    """非流式：跑完整个回合，一次性返回收尾消息与事件类型序列。

    注意这里 **不开交互式审批**：非流式请求没法把 `tool.approval` 送到面前，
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
    "中断"占位写进会话，下次打开还能看到半截回答。
    """
    from agent.cancel import CancelSignal

    try:
        # 先不写 user：拿到长连接额度后再写，8 个流占满时不会留下孤儿提问。
        ctx = _prepare(payload, persist_user=False)
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)

    signal = CancelSignal()
    ctx["signal"] = signal
    regen = bool(payload.get("regen")) if isinstance(payload, dict) else False
    if not h._stream_start():
        return                       # 长连接额度已满，_stream_start 已经回过 503
    write_ok = True
    stop_watch = None
    # 审批等待/工具执行期间没有事件可写，单靠 _stream_write 发现不了客户端关页；
    # 独立探活线程在 FIN 到达时打取消信号，让 loop 尽快收尾。
    try:
        import threading

        if hasattr(h, "_client_gone"):
            stop_watch = threading.Event()

            def _watch_client() -> None:
                while not stop_watch.wait(0.5):
                    try:
                        if h._client_gone():
                            signal.abort("客户端断开")
                            return
                    except Exception:  # noqa: BLE001 - 探活失败就退出，不影响主流程
                        return

            threading.Thread(target=_watch_client, daemon=True, name="agent-client-watch").start()
    except Exception:  # noqa: BLE001 - 线程起不来不能挡住这一轮
        stop_watch = None
    try:
        if not regen and ctx.get("session") is not None:
            try:
                ctx["session"].append(ctx["user_message"])
            except Exception as exc:  # noqa: BLE001 - 已经发过 SSE 头，只能回事件
                _emit_terminal(h, ctx, "session_write_failed",
                               "无法写入会话：" + str(exc))
                return
        for event in run_turn(**ctx):
            if not write_ok:
                continue             # 已经断了：只排空，不再写
            frame = "event: {0}\ndata: {1}\n\n".format(
                event.type, json.dumps(encode(event), ensure_ascii=False, separators=(",", ":")))
            if not h._stream_write(frame):
                write_ok = False
                signal.abort("客户端断开")
    except Exception as exc:  # noqa: BLE001 - 流已开始，必须给客户端一个终止事件
        if write_ok:
            _emit_terminal(h, ctx, "agent_internal", "服务端控制面异常：" + str(exc))
    finally:
        if stop_watch is not None:
            stop_watch.set()
        h._stream_end()


def _emit_terminal(h, ctx, code: str, message: str) -> None:
    """在已经发过 SSE 头之后补一个 error + turn.finished(error)。

    不依赖 loop 的 Builder（生成器可能已经抛错），直接按协议发两帧；
    客户端 agent-render 会正常走错误收尾。
    """
    import secrets

    view = ctx.get("view")
    turn = "t_err_" + secrets.token_hex(3)
    error_id = "e_" + secrets.token_hex(3)
    error = {
        "type": "error", "code": code, "message": str(message)[:300], "error_id": error_id,
    }
    finished = {
        "type": "turn.finished", "turn_id": turn, "finish_reason": "error",
        "message": {"role": "assistant", "content": "", "failed": True,
                    "failure": str(message)[:300]},
        "usage": None,
    }
    for event in (error, finished):
        try:
            h._stream_write("event: {0}\ndata: {1}\n\n".format(
                event["type"], json.dumps(event, ensure_ascii=False, separators=(",", ":"))))
        except Exception:  # noqa: BLE001 - 客户端已经走了
            return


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


def post_3_agent_summarize(h, path, payload, A):  # noqa: N802
    """手动摘要：浏览器只发 conv，压缩与落库都在服务端。

    这是旧 `summarize.js` 的服务端替代：不再让浏览器直连 `/v1`、也不再整包写会话。
    """
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    try:
        view = runtime.resolve_view(str(payload.get("conv") or "").strip())
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)

    from agent import sessions, summarize

    history = sessions.load_messages(view.conv)
    meta = sessions.read_meta(view.conv)
    up_to = max(0, min(int(meta.get("summary_up_to") or 0), len(history)))
    keep = max(1, int(runtime.chat_cfg().get("sum_keep") or summarize.DEFAULT_KEEP))
    cut = summarize.split_index(history, keep)
    if cut <= up_to:
        return h._json({"ok": False, "error": "没有可摘要的新内容（保留最近几轮）",
                        "summary_up_to": up_to}, 400)
    body = summarize.build_body(history, start=up_to, upto=cut,
                                prev_summary=str(meta.get("summary") or ""))
    if not body:
        return h._json({"ok": False, "error": "没有可摘要的新内容"}, 400)
    try:
        text = runtime.make_transport(base=runtime.server_base_for(view)).complete(
            summarize.request_payload(view.alias, body))
    except Exception as exc:  # noqa: BLE001 - 摘要失败是 502，不是 500
        return h._error("摘要请求失败：" + str(exc), 502)
    if not text:
        return h._json({"ok": False, "error": "摘要结果为空，稍后再试"}, 400)
    applied = summarize.apply(history, text, cut)
    try:
        sessions.set_summary(view.conv, applied["summary"], applied["summary_up_to"])
    except Exception as exc:  # noqa: BLE001 - 摘要写失败要明确返回，不要 500
        return h._error("摘要写入会话失败：" + str(exc), 409)
    return h._json({"ok": True, "summary_up_to": applied["summary_up_to"],
                    "chars": len(applied["summary"])})


def post_4_agent_delete(h, path, payload, A):  # noqa: N802
    """删除一轮：index 为空=最后一轮；index=某条 user 的下标=那条提问及其中断回答。"""
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    try:
        view = runtime.resolve_view(str(payload.get("conv") or "").strip())
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)
    from agent import sessions

    raw_index = payload.get("index")
    index = None
    if raw_index is not None:
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            return h._error("index 必须是整数", 400)
    try:
        result = sessions.delete_turn(view.conv, index)
    except sessions.SessionWriteError as exc:
        return h._error(str(exc), 409)
    return h._json({"ok": True, **result})


# ---------------------------------------------------------------- 内部


def _prepare(payload, *, interactive: bool = True, persist_user: bool = True) -> dict:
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
    # 旧版本只持久化了 perm_changed 展示标记、没有 toolsNotice。只有这种「曾经真正
    # 提醒过但说明没落盘」的会话才需要补发；新会话首轮只记录 toolsSig，第二轮没有
    # 工具变化时不该凭空多出一条状态说明。
    had_perm_marker = any(bool(m.get("perm_changed")) for m in history if isinstance(m, dict))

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
        # `drop_after_last_user` 保留最后一条 user；它会被下面的 user_message 重新加回
        # 请求，所以历史里必须去掉，否则模型会看到两条一样的提问。
        if history and str(history[-1].get("role") or "") == "user":
            history = history[:-1]

    summary, summary_up_to = _maybe_summarize(view, history)

    # 文本附件在服务端拼进正文（与旧路径逐字一致），图片走 image_url 分段
    try:
        content = attach_files(prompt, payload.get("files") or [])
    except ValueError as exc:
        raise runtime.RuntimeError_(str(exc)) from exc

    # `at` = 实际发出去/被模型收到的时间（迁移前是浏览器 `Date.now()`，tools.js:294）；
    # 少了它，气泡底栏的「发出时间」会整条消失。
    user_message: dict = {"role": "user", "content": content,
                          "at": int(time.time() * 1000)}
    files_meta = _files_meta(payload.get("files"))
    if files_meta:
        # 纯展示用：气泡下面的「📄 名称（N 字）」芯片；正文已经在 content 里
        user_message["files"] = files_meta
    attachment_ids = _attachment_ids(payload.get("attachments"))
    if attachment_ids:
        from agent import attachments

        user_message["attachment_ids"] = attachment_ids
        refs = attachments.as_message_refs(attachment_ids)
        if refs:
            # 页面显示用轻量 URL；真正给模型的 data URL 在 assemble 时由 resolver 生成。
            user_message["images"] = refs
    if regen:
        # 重新生成通常不重传附件：把原提问里的图片/附件 id 一起带回来。
        kept_ids = kept.get("attachment_ids") or []
        kept_images = kept.get("images") or []
        if kept_ids and "attachment_ids" not in user_message:
            user_message["attachment_ids"] = list(kept_ids)
        if kept_images and "images" not in user_message:
            user_message["images"] = list(kept_images)

    executor = runtime.make_executor(view, headless=False, interactive=interactive)
    tools_schema = runtime.tools_schema(
        view, lang, level=getattr(executor, "cap", view.effective_perm))
    # W8：签名按**模型真正收到的工具**算（CLI 无头上限可能更低）；首次只记录，
    # 之后变化才提醒；同时重置本会话「已问过」。放在附件/参数校验之后、写提问之前——
    # 校验失败（如附件过大）不能把这次权限变化「吃掉」。
    change_note = runtime.permission_note_for(
        view, perm=getattr(executor, "cap", view.effective_perm),
        tools=runtime.schema_tool_names(tools_schema))
    # 展示标记只在本轮发生变化时打；给模型的说明则每轮都带：本轮变化用新文案，
    # 其余轮次沿用已持久化的上一条（模型下一轮再被问起时仍能看到）。
    tools_notice = runtime.tools_notice_for(view, change_note)
    if change_note == "" and view.tools_sig and not view.tools_notice and tools_notice:
        if had_perm_marker:
            # 旧版本只存了展示标记、没存 toolsNotice：把当前有效工具状态补成持久说明。
            runtime.remember_tools_notice(view, tools_notice)
        else:
            # 新会话没有发生过工具变化：不凭空注入一条状态说明。
            tools_notice = ""
    tools_notice = runtime.model_tools_notice(tools_notice)

    if change_note:
        if regen:
            # 重新生成不新增提问：标记打到会话里那条被复用的提问上（刷新后仍能画分隔）
            try:
                sessions.mark_last_user_perm_changed(view.conv)
            except Exception:  # noqa: BLE001 - 展示标记失败不影响请求
                pass
        else:
            # 纯展示字段：to_api_message 只取 role/content/images，不会发给模型
            user_message["perm_changed"] = True

    # 这条消息也要落库：loop 只写它自己产出的消息，提问由调用方先写。
    # 流式端点会先把长连接额度拿到手（persist_user=False），成功后才写，
    # 避免 503 留下“只有提问、没有回答”的孤儿轮。
    sink = _make_session(view.conv, _title_for(prompt) if not regen else "")
    if persist_user and not regen and sink is not None:
        sink.append(user_message)

    from agent import attachments

    return {
        "view": view,
        "user_message": user_message,
        "history": history,
        "summary": summary,
        "prompt_input": runtime.prompt_input_for(view),
        "tools": tools_schema,
        "chat_template_kwargs": runtime.thinking_kwargs(view),
        "transport": runtime.make_transport(base=runtime.server_base_for(view)),
        "image_resolver": attachments.data_url,
        # 交互式：档位用会话的；需要人工审批的调用会先发 tool.approval 事件，
        # 等前端调 /api/tools/confirm/decide 再继续（loop 负责等，见 agent/loop.py）。
        "executor": executor,
        "perm_note": tools_notice,
        "summary_up_to": max(0, summary_up_to),
        "session": sink,
    }


def _maybe_summarize(view, history) -> tuple[str, int]:
    """压缩较早的历史；任何一步失败都当作"这轮不压"，不能影响对话本身。

    失败时必须返回**已经读到的**旧摘要/裁剪点，而不是空串：否则一次上游抖动就会
    把之前压缩掉的历史重新塞回上下文，反而更容易超限。
    """
    from agent import sessions, summarize

    summary = ""
    up_to = 0
    try:
        meta = sessions.read_meta(view.conv)
        summary = str(meta.get("summary", ""))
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
        text = runtime.make_transport(base=runtime.server_base_for(view)).complete(
            summarize.request_payload(view.alias, body))
        if not text:
            return summary, up_to
        applied = summarize.apply(history, text, plan["upto"])
        sessions.set_summary(view.conv, applied["summary"], applied["summary_up_to"])
        return applied["summary"], applied["summary_up_to"]
    except Exception:  # noqa: BLE001 - 摘要只是优化，失败就别挡对话
        return summary, up_to


class _SessionSink:
    """把 loop 产出的消息写回会话文件（agent 是写入方）。"""

    def __init__(self, conv: str, title: str = "") -> None:
        self.conv = conv
        self.title = title
        self.written = 0

    def append(self, message: dict) -> None:
        from agent import sessions

        # 标题只跟着第一条消息写一次，之后留空（否则每轮都会覆盖改过的标题）
        title = self.title if self.written == 0 else None
        sessions.append(self.conv, message, title=title)
        self.written += 1
        if message.get("interrupted") or message.get("failed"):
            # 中断 / 失败都要让提问能「删除这一轮」：旧路径失败时也会给提问打这个标记
            sessions.mark_last_user_interrupted(self.conv)

    def rollback_user(self) -> bool:
        """请求还没真正开始就被中止：删掉刚写的提问（旧 `rollbackBeforeStart()`）。

        只有「这一轮除了提问什么都没写」时才回滚；已经写了回答/工具消息就保持现状，
        避免把真实历史删掉。
        """
        if self.written != 1:
            return False
        from agent import sessions

        try:
            sessions.delete_turn(self.conv)
        except Exception:  # noqa: BLE001 - 回滚失败就保留提问，不影响收尾
            return False
        self.written = 0
        return True


def _make_session(conv: str, title: str = ""):
    """默认写会话；测试会把它替换成 None（假 handler 不该碰真实会话文件）。"""
    return _SessionSink(conv, title)


def _title_for(prompt: str) -> str:
    """与前端 `autoTitle` 同口径：压空白、截 24 字。"""
    text = " ".join(str(prompt or "").split())
    return text[:24] or "新会话"


def _attachment_ids(raw) -> list[str]:
    """`attachments: ["<id>"]` → 合法的 id 列表（最多 8 个；坏 id 静默跳过）。

    只传 id，不在这里编码 data URL：会话文件里也只存 id + 页面 URL，
    真正的 base64 在 prompt.to_api_message 里由 resolver 现算。
    """
    if not isinstance(raw, list) or not raw:
        return []
    from agent import attachments

    out: list[str] = []
    for item in raw[:8]:
        if not isinstance(item, str):
            continue
        key = item.strip().lower()
        if attachments.path_for(key) is not None:
            out.append(key)
    return out


def _files_meta(raw) -> list[dict]:
    """文本附件的展示元数据 `[{name, chars}]`（旧路径只用于气泡下的文件芯片）。

    与 `prompt.attach_files` 同一口径：最多 `MAX_FILES`，非对象跳过，`text` 不是字符串
    就按空正文算（attach_files 也会照样拼一个空围栏）。正文已经在 `content` 里。
    """
    out: list[dict] = []
    for item in list(raw or [])[:MAX_FILES]:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        name = str(item.get("name") or "").strip() or "附件"
        out.append({"name": name, "chars": len(text) if isinstance(text, str) else 0})
    return out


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
    "/api/agent/summarize": post_3_agent_summarize,
    "/api/agent/delete": post_4_agent_delete,
}
