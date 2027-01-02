# -*- coding: utf-8 -*-
"""HTTP 适配：`/api/agent/run`（非流式）与 `/api/agent/stream`（SSE）。

**薄适配层**：这里不推导权限、不写循环、不组装 prompt。权威来自 `agent.view`，
循环在 `agent.loop`，装配在 `agent.runtime`，后台回合登记在 `agent.runs`。
`/stream` 启动后台回合并把当前连接作为第一个订阅者；`/attach` 从事件缓冲续订，
`/cancel` 显式取消，`/runs` 列出活跃回合。请求体里的 `level` / `workspace` / `role`
不会被读取；`_prepare()` 只用 conv/prompt/summary 等字段并从服务端推导权威。
"""

from __future__ import annotations

import dataclasses
import time

from agent import http_support
from agent import runs as agent_runs
from agent import runtime
from agent.prompt import MAX_FILES, attach_files
from agent.loop import run_turn

from .agent_context import post_agent_summary_rollback

MAX_PROMPT = 20000


def post_0_agent_run(h, path, payload, A):  # noqa: N802 - 路由函数命名跟随其它 handler
    """非流式：跑完整个回合，一次性返回收尾消息与事件类型序列。

    与 `/stream` 共用 `agent_runs` 登记表：同会话互斥（409）、容量（503）、
    `/api/agent/cancel` 可停、`/api/agent/runs` 可见；请求线程同步等回合结束。
    注意这里 **不开交互式审批**：非流式请求没法把 `tool.approval` 送到面前，
    等 300 秒票据只会把请求挂死。需要写操作请用 `/api/agent/stream`。
    """
    from agent.cancel import CancelSignal

    try:
        # 先不写提问、也不截断旧回答：拿到回合准入（互斥/容量）之后再落盘。
        ctx = _prepare(payload, interactive=False, persist_user=False)
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)

    signal = CancelSignal()
    ctx["signal"] = signal
    conv = str(getattr(ctx.get("view"), "conv", "") or "")
    model = str(getattr(ctx.get("view"), "alias", "") or "")
    try:
        job = agent_runs.create(conv, model, signal)
    except agent_runs.TurnRejected as exc:
        return h._error(str(exc), exc.status)
    ctx["turn_id"] = job.turn_id
    http_support.bind_run_cursor(ctx, job)
    events: list = []
    committed = False
    try:
        try:
            _commit_start(ctx)
        except Exception as exc:  # noqa: BLE001 - 准入后写入失败：旧历史未丢，明确回 409
            return h._error("无法写入会话：" + str(exc), 409)
        if ctx.get("regen"):
            ctx["summary"], ctx["summary_up_to"] = _summarize_call(
                ctx["view"], ctx["history"], str(ctx.get("lang") or "zh"))
        committed = True
        try:
            for event in run_turn(**_turn_kwargs(ctx)):
                events.append(event)
                job.publish(event)       # /attach 也可重放 /run 的事件缓冲
        except Exception as exc:  # noqa: BLE001 - 控制面异常也走失败收尾，不留孤提问
            detail = "服务端控制面异常：" + str(exc)
            _record_failed_turn(ctx, detail)
            extra = http_support.failure_events(job.turn_id, detail)
            for event in extra:
                job.publish(event)
            events.extend(extra)
        if not events or events[-1].type != "turn.finished":
            detail = "服务端控制面异常：事件流没有终止帧"
            _record_failed_turn(ctx, detail)
            extra = http_support.failure_events(job.turn_id, detail)
            if events and events[-1].type == "error":
                extra = extra[1:]
            for event in extra:
                job.publish(event)
            events.extend(extra)
    finally:
        # 还没真正开始（准入后写会话失败）就归还名额，不留无事件的完成记录
        (agent_runs.finish if committed else agent_runs.drop)(job)
    final = events[-1]
    return h._json({
        "ok": final.finish_reason in ("stop", "length", "tool_calls"),
        "finish_reason": final.finish_reason,
        "message": final.message,
        "usage": final.usage,
        "tool_calls": _tool_calls(events),
        "events": [e.type for e in events],
    })


# SSE 订阅、准入后写入与失败收尾在 agent.http_support；这里保留私有别名。
_serve_job = http_support.serve_job
_commit_start = http_support.commit_start
_record_failed_turn = http_support.record_failed_turn


def _terminal_events(ctx, code: str, message: str, turn_id: str = "",
                     seq_start: int = 0) -> list[dict]:
    """异常收尾的 error + turn.finished(error)；不依赖 Builder 的当前状态。"""
    return http_support.terminal_events(turn_id, code, message, seq_start=seq_start)


def _turn_kwargs(ctx) -> dict:
    """`run_turn` 的参数：准入辅助字段（regen 标记/本轮语言）不传进 loop。"""
    return {key: value for key, value in ctx.items()
            if key not in ("regen", "regen_mark_perm", "lang")}


def _run_background_turn(job, ctx) -> None:
    ctx["turn_id"] = job.turn_id
    http_support.bind_run_cursor(ctx, job)
    try:
        for event in run_turn(**_turn_kwargs(ctx)):
            job.publish(event)
    except Exception as exc:  # noqa: BLE001 - 生产线程不能静默死掉，必须发终止帧
        if job.terminal:
            return
        detail = "服务端控制面异常：" + str(exc)
        _record_failed_turn(ctx, detail)
        for data in _terminal_events(ctx, "agent_internal", detail, job.turn_id,
                                     seq_start=job.count()):
            job.publish(data)


def post_1_agent_stream(h, path, payload, A):  # noqa: N802
    """启动一个服务端后台回合，并把当前 HTTP 请求作为它的第一个 SSE 订阅者。

    落库与生成都在独立线程里；连接断开只结束 `_serve_job` 的订阅，loop 继续跑完并
    正常落库。页面重新加载后用 `/api/agent/attach` 从事件缓冲重放并继续跟随；停止
    必须走 `/api/agent/cancel`。
    """
    from agent.cancel import CancelSignal

    try:
        # 先不写 user：拿到长连接额度后再写，8 个流占满时不会留下孤儿提问。
        ctx = _prepare(payload, persist_user=False)
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)

    signal = CancelSignal()
    ctx["signal"] = signal
    conv = str(getattr(ctx.get("view"), "conv", "") or "")
    model = str(getattr(ctx.get("view"), "alias", "") or "")
    try:
        job = agent_runs.create(conv, model, signal)
    except agent_runs.TurnRejected as exc:
        return h._error(str(exc), exc.status)
    if not h._stream_start():
        agent_runs.drop(job)
        return                       # 长连接额度已满，_stream_start 已经回过 503
    ctx["turn_id"] = job.turn_id
    try:
        # 准入成功后才落盘：普通请求先写提问；regen 此时才截断上一轮回答。
        _commit_start(ctx)
        if ctx.get("regen"):
            ctx["summary"], ctx["summary_up_to"] = _summarize_call(
                ctx["view"], ctx["history"], str(ctx.get("lang") or "zh"))
    except Exception as exc:  # noqa: BLE001 - 已经发过 SSE 头，只能回事件
        for data in _terminal_events(ctx, "session_write_failed",
                                     "无法写入会话：" + str(exc), job.turn_id,
                                     seq_start=job.count()):
            job.publish(data)
        agent_runs.finish(job)
        _serve_job(h, job, 0)
        return
    try:
        agent_runs.launch(job, lambda item: _run_background_turn(item, ctx))
    except Exception as exc:  # noqa: BLE001 - 线程起不来也要给订阅者终止帧
        detail = "服务端控制面异常：" + str(exc)
        _record_failed_turn(ctx, detail)      # 提问已落盘：不能让它孤零零留着
        for data in _terminal_events(ctx, "agent_internal", detail, job.turn_id,
                                     seq_start=job.count()):
            job.publish(data)
        agent_runs.finish(job)
    _serve_job(h, job, 0)


def post_1b_agent_attach(h, path, payload, A):  # noqa: N802
    """订阅已有后台回合：`since` 是已收到的事件数（等价于上一事件 seq），也接受 `since_seq`。"""
    conv = str(payload.get("conv") or "").strip()
    if not conv:
        return h._error("缺少 conv", 400)
    job = agent_runs.get(conv, str(payload.get("turn_id") or "").strip())
    if job is None:
        return h._error("没有可恢复的进行中回合", 404)
    raw_since = payload.get("since")
    if raw_since is None:
        raw_since = payload.get("since_seq")
    if raw_since is None or raw_since == "":
        since = 0
    elif isinstance(raw_since, bool):
        return h._error("since 必须是非负整数", 400)
    elif isinstance(raw_since, int):
        since = raw_since
    elif isinstance(raw_since, str) and raw_since.strip().isascii() \
            and raw_since.strip().isdigit():
        since = int(raw_since.strip())
    else:
        return h._error("since 必须是非负整数", 400)
    if since < 0 or since > job.count():
        return h._error("since 超出范围", 400)
    if not h._stream_start():
        return
    _serve_job(h, job, since)


def post_1c_agent_cancel(h, path, payload, A):  # noqa: N802
    """显式取消当前会话的回合；幂等，供前端「停止」使用而不是断开连接。"""
    conv = str(payload.get("conv") or "").strip()
    if not conv:
        return h._error("缺少 conv", 400)
    job = agent_runs.cancel(conv, str(payload.get("turn_id") or "").strip())
    return h._json({"ok": True, "found": bool(job),
                    "turn_id": job.turn_id if job is not None else ""})


def post_1d_agent_runs(h, path, payload, A):  # noqa: N802
    """列出正在后台生成的回合；刷新后的页面据此恢复忙碌态与订阅。"""
    return h._json({"ok": True, "runs": agent_runs.list_active()})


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
    """手动摘要：浏览器只发 conv（可选 lang），压缩与落库都在服务端。

    与自动摘要共用 `agent.context_compact` 的输入/提示词/记录/落库；失败保留旧摘要。
    """
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    try:
        view = runtime.resolve_view(str(payload.get("conv") or "").strip())
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)
    if agent_runs.active_for(view.conv) is not None:
        # 生成中的 loop 还会继续 append；此时按旧历史写 summary/summaryUpTo 会把两者写乱。
        return h._error("这个会话正在回答，请先停止或等它结束", 409)

    from agent import context_compact

    try:
        result = context_compact.manual_summarize(
            view, lang=context_compact.resolve_lang(payload.get("lang")))
    except context_compact.CompactError as exc:
        if exc.payload is not None:
            return h._json(exc.payload, exc.status)
        return h._error(str(exc), exc.status)
    return h._json({"ok": True, "summary_up_to": result["summary_up_to"],
                    "chars": result["chars"], "summaryMeta": result["summaryMeta"]})


def post_4_agent_delete(h, path, payload, A):  # noqa: N802
    """删除一轮：index 为空=最后一轮；index=某条 user 的下标=那条提问及其中断回答。"""
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    try:
        view = runtime.resolve_view(str(payload.get("conv") or "").strip())
    except runtime.RuntimeError_ as exc:
        return h._error(str(exc), 400)
    if agent_runs.active_for(view.conv) is not None:
        # 生成中删掉正在回答的提问/整轮，后台 loop 还会按旧历史 append，历史会错位。
        return h._error("这个会话正在回答，请先停止或等它结束", 409)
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
    先读存量历史与摘要 → 必要时压缩 →（persist_user 时）把提问写进会话 → 交给 loop。

    `regen` 在这里只做**只读预检**：确认最后一条 user 后面有可丢的回答、复用它的
    提问/附件。真正的截断由 `_commit_start` 在回合准入成功后执行，409/503/400 时
    旧回答必须原样留在磁盘上。
    """
    if not isinstance(payload, dict):
        raise runtime.RuntimeError_("请求体必须是 JSON 对象")
    regen = http_support.flag(payload.get("regen"))
    prompt = str(payload.get("prompt") or "").strip()
    if not regen:
        if not prompt:
            raise runtime.RuntimeError_("缺少 prompt")
        if len(prompt) > MAX_PROMPT:
            raise runtime.RuntimeError_(f"prompt 太长（上限 {MAX_PROMPT} 字符）")

    conv = str(payload.get("conv") or "").strip()
    view = runtime.resolve_view(conv)
    # 技能在回合准备阶段按卡保存的 skills_enabled 组装；缺失/不可读直接抛
    # RuntimeError_ → 400，不落提问、不静默忽略。同一回合内保持不变。
    skill_block = runtime.skill_block_for(view)
    # 运行中 LoRA 缩放只在下一回合开始前、任何模型请求（含自动摘要）之前同步；
    # 失败可见地拒绝本回合，下一条消息重试；未加载项提示写面板日志。
    runtime.sync_lora_for_turn(view)
    from agent.loop_v2 import make_context_ledger

    ledger = make_context_ledger(view)
    if ledger is not None:
        # 摘要先记进同一账本，随后 loop 复用该实例（不重置，也不跨请求共享）。
        view = dataclasses.replace(view, context_ledger=ledger)
    lang = _lang(payload.get("lang"))
    summary_up_to = _int_or(payload.get("summary_up_to"), 0)

    from agent import sessions
    history = sessions.load_messages(view.conv)
    regen_kept: dict | None = None
    if regen:
        # 重新生成：只读预检「最后一条 user + 其后的回答」存在；截断落盘等准入成功。
        last_user = -1
        for index in range(len(history) - 1, -1, -1):
            message = history[index]
            if isinstance(message, dict) and message.get("role") == "user":
                last_user = index
                break
        if last_user < 0 or last_user == len(history) - 1:
            raise runtime.RuntimeError_("没有可重新生成的一轮")
        regen_kept = dict(history[last_user])
        prompt = str(regen_kept.get("content") or "").strip()
        if not prompt:
            raise runtime.RuntimeError_("上一轮提问是空的，无法重新生成")
        # `drop_after_last_user` 会保留最后一条 user；它会被下面的 user_message 重新
        # 加回请求，所以历史里必须去掉它，否则模型会看到两条一样的提问。
        history = history[:last_user]

    if regen:
        # 重新生成的摘要必须基于「截断后的历史」；准入失败时旧回答还在，不能先写摘要。
        # 这里只读旧值，真正的 `_maybe_summarize` 在准入后截断成功再跑（见调用方）。
        meta = sessions.read_meta(view.conv)
        summary = str(meta.get("summary", ""))
        summary_up_to = int(meta.get("summary_up_to") or 0)
    else:
        summary, summary_up_to = _summarize_call(view, history, lang)

    # 文本附件在服务端拼进正文（与旧路径逐字一致），图片走 image_url 分段
    try:
        content = attach_files(prompt, payload.get("files") or [], lang=lang)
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
    if regen_kept is not None:
        # 重新生成通常不重传附件：把原提问里的图片/附件 id 一起带回来。
        kept_ids = regen_kept.get("attachment_ids") or []
        kept_images = regen_kept.get("images") or []
        if kept_ids and "attachment_ids" not in user_message:
            user_message["attachment_ids"] = list(kept_ids)
        if kept_images and "images" not in user_message:
            user_message["images"] = list(kept_images)

    executor = runtime.make_executor(view, headless=False, interactive=interactive)
    tools_schema = runtime.tools_schema(
        view, lang, level=getattr(executor, "cap", view.effective_perm))
    if not interactive and tools_schema:
        # 非流式/无头没有回传 tool.ask 的通道：不把 ask_user 预注册给模型。
        tools_schema = [t for t in tools_schema
                        if str(((t.get("function") or {}).get("name")) or "") != "ask_user"] or None
    # W8：签名按**模型真正收到的工具**算（CLI 无头上限可能更低）；首次只记录，
    # 之后变化才提醒；同时重置本会话「已问过」。放在附件/参数校验之后、写提问之前——
    # 校验失败（如附件过大）不能把这次权限变化「吃掉」。
    change_note = runtime.permission_note_for(
        view, perm=getattr(executor, "cap", view.effective_perm),
        tools=runtime.schema_tool_names(tools_schema), lang=lang)
    # 展示标记只在本轮发生变化时打；给模型的说明则每轮都带：本轮变化用新文案，
    # 其余轮次沿用已持久化的上一条（模型下一轮再被问起时仍能看到）。
    tools_notice = runtime.tools_notice_for(view, change_note, lang=lang)
    tools_notice = runtime.model_tools_notice(tools_notice, lang=lang)

    regen_mark_perm = bool(change_note) and regen
    if change_note and not regen:
        # 纯展示字段：to_api_message 只取 role/content/images，不会发给模型
        user_message["perm_changed"] = True
    # regen 的 perm_changed 标记要等准入成功、旧回答截断后再打到被复用的提问上
    # （见 `_commit_start`）：失败的 regen 请求不能在旧历史上先留下标记。

    # 这条消息也要落库：loop 只写它自己产出的消息，提问由调用方先写。
    # 流式端点会先把长连接额度拿到手（persist_user=False），成功后才写，
    # 避免 503 留下“只有提问、没有回答”的孤儿轮。
    sink = _make_session(view.conv, _title_for(prompt) if not regen else "")
    if sink is not None and not regen:
        # 提交提问时顺带清掉与这次提问一致的旧草稿（见 sessions.append_many）；regen
        # 不写新提问，不动草稿；流式端点稍后由 _commit_start 调 sink.append。
        sink.draft_text = prompt
    if persist_user and not regen and sink is not None:
        sink.append(user_message)

    from agent import attachments

    prompt_input = runtime.prompt_input_for(view)
    if lang and getattr(prompt_input, "lang", "zh") != lang:
        prompt_input = dataclasses.replace(prompt_input, lang=lang)

    return {
        "view": view,
        "user_message": user_message,
        "history": history,
        "summary": summary,
        "prompt_input": prompt_input,
        "skill_block": skill_block,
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
        "regen": regen,
        "regen_mark_perm": regen_mark_perm,
        "lang": lang,
    }


def _maybe_summarize(view, history, *, lang: str = "zh",
                     context_ledger=None) -> tuple[str, int]:
    """压缩较早的历史；任何一步失败都当作「这轮不压」，不能影响对话本身。

    实现下沉到 `agent.context_compact`（自动/手动共用）；失败时必须返回**已经读到
    的**旧摘要/裁剪点，而不是空串，否则一次上游抖动就会把之前压缩掉的历史重新塞
    回上下文。本函数保留原名，便于调用方与既有测试打桩。
    """
    from agent import context_compact

    return context_compact.maybe_summarize(
        view, history, lang=lang, context_ledger=context_ledger)


def _summarize_call(view, history, lang: str) -> tuple[str, int]:
    """按本轮语言与账本调用 `_maybe_summarize`；兼容只接旧参数的测试替身。"""
    import inspect

    fn = _maybe_summarize
    try:
        params = inspect.signature(fn).parameters
        var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        accepts_lang = "lang" in params or var_kw
        accepts_ledger = "context_ledger" in params or var_kw
    except (TypeError, ValueError):
        accepts_lang = accepts_ledger = False
    kwargs: dict = {}
    if accepts_lang:
        kwargs["lang"] = lang
    ledger = getattr(view, "context_ledger", None)
    if accepts_ledger and ledger is not None:
        kwargs["context_ledger"] = ledger
    return fn(view, history, **kwargs)


_SessionSink = http_support.SessionSink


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
    "/api/agent/attach": post_1b_agent_attach,
    "/api/agent/cancel": post_1c_agent_cancel,
    "/api/agent/runs": post_1d_agent_runs,
    "/api/agent/upload": post_2_agent_upload,
    "/api/agent/summarize": post_3_agent_summarize,
    "/api/agent/summary/rollback": post_agent_summary_rollback,
    "/api/agent/delete": post_4_agent_delete,
}
