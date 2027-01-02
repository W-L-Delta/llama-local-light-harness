# -*- coding: utf-8 -*-
"""摘要触发与调用链：自动（阈值）与手动共用同一输入、提示词、记录与落库。

从 `api/agent.py` 下沉而来：不 import api/http，只依赖 agent 层的
`runtime` / `sessions` / `summarize` / `context_log`，便于单测注入替身。
自动摘要失败一律吞掉并返回已读到的旧摘要/裁剪点；手动摘要通过 `CompactError`
把状态码与载荷交回路由层。`context.log` 只记计数/耗时/错误类型，不记摘要正文。
"""

from __future__ import annotations

import secrets
import time
from typing import Any, Mapping, Sequence

from agent import context_log as _context_log
from agent import runtime as _runtime
from agent import sessions as _sessions
from agent import summarize as _summarize
from agent.context_ledger import ContextLedger


class CompactError(RuntimeError):
    """手动摘要失败：携带 HTTP 状态与（可选）响应载荷，由路由层原样返回。"""

    def __init__(self, message: str, status: int = 400,
                 payload: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.status = int(status)
        self.payload = dict(payload) if payload is not None else None


def new_summary_id() -> str:
    """摘要记录 id：`sum_` + 12 位十六进制（同会话内足以避免碰撞）。"""
    return "sum_" + secrets.token_hex(6)


def _norm_lang(raw: Any) -> str:
    return "en" if str(raw or "").strip().lower().startswith("en") else "zh"


def resolve_lang(raw: Any = None, *, default: str = "zh") -> str:
    """摘要语言：显式请求值优先；缺省读会话索引 `settings.language`；再回落 default。"""
    text = str(raw or "").strip()
    if text:
        return _norm_lang(text)
    try:
        from core import panelsess

        index = panelsess.load_index()
        settings = index.get("settings") if isinstance(index, dict) else None
        language = ""
        if isinstance(settings, dict):
            language = str(settings.get("language") or "").strip()
        if language:
            return _norm_lang(language)
    except Exception:  # noqa: BLE001 - 读设置失败不影响摘要
        pass
    return _norm_lang(default)


def _attempt_fields(view, *, reason: str, lang: str) -> dict[str, Any]:
    return {
        "conv": str(getattr(view, "conv", "") or ""),
        "reason": reason,
        "from": 0,
        "upto": 0,
        "used": 0,
        "limit": 0,
        "lang": lang,
        "model": str(getattr(view, "alias", "") or ""),
    }


def _log_compact(log, fields: Mapping[str, Any], *, started: float, ok: bool,
                 error: str = "") -> None:
    """写一条 `compact` 事件（只记计数/耗时/错误类型，不记摘要正文）。"""
    record = dict(fields)
    record["ok"] = bool(ok)
    record["ms"] = int(max(0.0, time.monotonic() - started) * 1000)
    if error:
        record["error"] = str(error)
    try:
        log.log_event("compact", **record)
    except Exception:  # noqa: BLE001 - 观测失败不影响摘要主流程
        pass


def _est_before(sm, history: Sequence[Mapping[str, Any]]) -> int:
    """压缩前估算：全史 `estimate_tokens(history, 0)`。"""
    return int(sm.estimate_tokens(history, 0))


def _est_after(sm, history: Sequence[Mapping[str, Any]], upto: int, summary: str) -> int:
    """压缩后估算：保留区 `estimate_tokens(history, upto)` + 摘要正文估算。"""
    summary_msg = [{"role": "system", "content": str(summary or "")}]
    return int(sm.estimate_tokens(history, upto) + sm.estimate_tokens(summary_msg))


def _thinking_off(rt, view) -> dict | None:
    """摘要用的关思考 kwargs；运行时/卡片不支持时返回 None（请求体不带该键）。"""
    fn = getattr(rt, "thinking_off_kwargs", None)
    if not callable(fn):
        return None
    try:
        out = fn(view)
    except Exception:  # noqa: BLE001 - 摘要可降级，不因思考开关探测失败而中断
        return None
    return dict(out) if isinstance(out, Mapping) and out else None


def _ledger_for(view, ledger=None):
    """自动摘要用的账本：显式注入 > view.context_ledger > 按真实 n_ctx 独立实例。"""
    if ledger is not None:
        return ledger
    existing = getattr(view, "context_ledger", None)
    if existing is not None:
        return existing
    actual = int(getattr(view, "actual_ctx", 0) or 0)
    if actual <= 0:
        return None
    return ContextLedger(
        actual, max_tokens=getattr(view, "max_tokens", None),
        tier=str(getattr(view, "tools_tier", "t3") or "t3"), n_ctx_source="props")


def _history_prompt(history, upto: int, summary: str) -> tuple[int, list[dict[str, str]]]:
    """活动历史（摘要点之后）与已有摘要的字符数、图片附件清单。"""
    rows = list(history or ())
    start = max(0, min(int(upto or 0), len(rows)))
    chars = len(str(summary or ""))
    images: list[dict[str, str]] = []
    for message in rows[start:]:
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        for call in message.get("tool_calls") or ():
            function = call.get("function") if isinstance(call, Mapping) else None
            arguments = function.get("arguments") if isinstance(function, Mapping) else ""
            chars += len(str(arguments or "")) + 40
        ids = message.get("attachment_ids") or ()
        if isinstance(ids, str):
            ids = (ids,)
        if isinstance(ids, (list, tuple)) and ids:
            images.extend({"attachment_id": str(x)} for x in ids if str(x or ""))
            continue
        legacy = message.get("images") or ()
        if isinstance(legacy, str):
            legacy = (legacy,)
        if isinstance(legacy, (list, tuple)):
            images.extend({"path": "legacy-image"} for _ in legacy)
    return chars, images


def _ledger_target_chars(sm, ledger) -> int:
    """ContextLedger 的摘要目标 token → 摘要目标字符（夹在摘要器兼容上限内）。"""
    window = getattr(ledger, "window", None)
    tokens = int(getattr(window, "summary_target_tokens", 0) or 0)
    try:
        chars = int(tokens * float(getattr(ledger, "chars_per_token", 0) or 0))
    except (TypeError, ValueError):
        chars = 0
    if chars <= 0:
        return 0
    low = int(getattr(sm, "TARGET_MIN", 300))
    high = int(getattr(sm, "TARGET_MAX", 1500))
    return max(low, min(high, chars))


def _message_chars(messages) -> int:
    chars = 0
    for message in messages or ():
        if isinstance(message, Mapping):
            content = message.get("content")
            chars += len(content) if isinstance(content, str) else 0
    return chars


def _complete_result(transport, payload) -> tuple[str, Mapping[str, Any] | None]:
    """摘要上游返回正文；可选 usage 来自 (text, usage) 或 transport.last_usage。"""
    raw = transport.complete(payload)
    usage = None
    if isinstance(raw, tuple) and len(raw) == 2 and isinstance(raw[1], Mapping):
        text, usage = raw[0], raw[1]
    else:
        text = raw
        candidate = getattr(transport, "last_usage", None)
        if isinstance(candidate, Mapping):
            usage = candidate
    return str(text or ""), usage


def _note_summary_cost(ledger, usage, payload, text) -> None:
    """摘要请求成本记入预检同一账本；真实 usage 缺失时按字符估算并标记 estimated。"""
    if ledger is None:
        return
    keys = ("prompt_tokens", "completion_tokens", "total_tokens", "total")
    actual = isinstance(usage, Mapping) and any(key in usage for key in keys)
    try:
        ledger.note_summary_cost(
            usage if actual else None,
            prompt_chars=_message_chars(payload.get("messages")),
            completion_chars=len(str(text or "")),
            estimated=False if actual else True,
        )
    except Exception:  # noqa: BLE001 - 记账失败不能影响摘要主流程
        pass


def _report(report: dict[str, Any] | None, **fields: Any) -> None:
    """把本次摘要的结果/原因写回调用方（可选；只用于观测，不改变返回值）。"""
    if isinstance(report, dict):
        report.update(fields)


def maybe_summarize(view, history: Sequence[Mapping[str, Any]], *, lang: str = "zh",
                    sessions=None, summarize=None, runtime=None, log=None,
                    transport=None, now_ms: int | None = None,
                    context_ledger=None, force: bool = False, extra_tokens: int = 0,
                    keep_bonus: int = 0, summary_hint: str | None = None,
                    up_to_hint: int | None = None,
                    report: dict[str, Any] | None = None) -> tuple[str, int]:
    """阈值触发自动摘要；任何失败都返回已读到的旧摘要/裁剪点，不挡对话。

    可选参数供 loop 中途降级复用：force 忽略阈值、extra_tokens 把 system/tools
    等额外占用计入预检、keep_bonus 保留进行中的提问回合、hints 传当前内存摘要，
    report 收集本次结果与失败原因（只给调用方观测，不改变返回值语义）。
    """
    sessions = sessions or _sessions
    sm = summarize or _summarize
    rt = runtime or _runtime
    log = log or _context_log
    summary = ""
    up_to = 0
    started = time.monotonic()
    ledger = _ledger_for(view, context_ledger)
    fields = _attempt_fields(view, reason="threshold", lang=lang)
    _report(report, reason="", attempted=False, ok=False, forced=bool(force))
    if force:
        fields["forced"] = True
    try:
        meta = sessions.read_meta(view.conv)
        summary = str(meta.get("summary", ""))
        up_to = int(meta.get("summary_up_to") or 0)
        if summary_hint is not None:
            summary = str(summary_hint)
        if up_to_hint is not None:
            up_to = max(0, min(int(up_to_hint), len(history)))
        cfg = rt.chat_cfg() or {}
        used = int(meta.get("ctx_used") or 0) or sm.estimate_tokens(history, up_to)
        limit = int(rt.ctx_limit(view) or 0)
        keep = max(1, int(cfg.get("sum_keep") or sm.DEFAULT_KEEP) + int(keep_bonus or 0))
        enabled = cfg.get("summarize") is not False
        target = 0
        if ledger is not None:
            chars, images = _history_prompt(history, up_to, summary)
            check = ledger.check_window(prompt_chars=chars, images=images,
                                        pending_tokens=int(extra_tokens or 0))
            fields.update({"ledger_action": check.action, "ledger_reason": check.reason,
                           "projected_prompt_tokens": check.projected_prompt_tokens,
                           "summary_target_tokens": check.summary_target_tokens})
            cut = sm.split_index(history, sm.effective_keep(history, keep))
            wanted = enabled and (bool(force) or check.action in ("compress", "trim", "error"))
            plan = {"should": bool(wanted and cut > up_to), "from": up_to,
                    "upto": cut if cut > up_to else up_to, "used": used, "limit": limit}
            target = _ledger_target_chars(sm, ledger)
            if not plan["should"]:
                why = ("disabled" if not enabled else
                       ("no_new_content" if cut <= up_to else "below_threshold"))
                _report(report, reason=why, action=check.action)
                return summary, up_to
        else:
            plan = sm.plan(
                history, summary_up_to=up_to, used=used, limit=limit,
                threshold=float(cfg.get("sum_threshold") or sm.DEFAULT_THRESHOLD),
                keep=keep, enabled=enabled,
            )
            if not plan["should"]:
                _report(report, reason="disabled" if not enabled else "not_planned")
                return summary, up_to
        fields.update({"from": int(plan.get("from") or 0),
                       "upto": int(plan.get("upto") or 0),
                       "used": used, "limit": limit})
        _report(report, attempted=True, reason="planned", from_=int(plan.get("from") or 0),
                upto=int(plan.get("upto") or 0))
        body = sm.build_body(history, start=plan["from"], upto=plan["upto"],
                             prev_summary=summary, lang=lang)
        if not body:
            _log_compact(log, fields, started=started, ok=False, error="empty_body")
            _report(report, reason="empty_body")
            return summary, up_to
        target = target or sm.summary_target_chars(limit)
        payload = sm.request_payload(view.alias, body, lang=lang, target_chars=target,
                                     chat_template_kwargs=_thinking_off(rt, view))
        if transport is None:
            transport = rt.make_transport(base=rt.server_base_for(view))
        text, usage = _complete_result(transport, payload)
        _note_summary_cost(ledger, usage, payload, text)
        if not text:
            _log_compact(log, fields, started=started, ok=False, error="empty_summary")
            _report(report, reason="empty_summary")
            return summary, up_to
        applied = sm.apply(history, text, plan["upto"])
        est_before = _est_before(sm, history)
        est_after = _est_after(sm, history, applied["summary_up_to"], applied["summary"])
        record = sm.build_meta(
            summary_id=new_summary_id(), from_index=plan["from"],
            upto=applied["summary_up_to"], summary=applied["summary"],
            model=str(getattr(view, "alias", "") or ""), lang=lang,
            reason="threshold", est_before=est_before, est_after=est_after,
            used=used, limit=limit, created_at=now_ms,
        )
        sessions.set_summary(view.conv, applied["summary"], applied["summary_up_to"],
                             meta=record)
        fields.update({"est_before": est_before, "est_after": est_after,
                       "summary_chars": len(applied["summary"])})
        _log_compact(log, fields, started=started, ok=True)
        _report(report, reason="applied", ok=True,
                est_before=est_before, est_after=est_after,
                summary_chars=len(applied["summary"]))
        return applied["summary"], applied["summary_up_to"]
    except Exception as exc:  # noqa: BLE001 - 摘要只是优化，失败不能挡对话
        _log_compact(log, fields, started=started, ok=False, error=type(exc).__name__)
        _report(report, reason="error", error=type(exc).__name__)
        return summary, up_to


def manual_summarize(view, *, lang: str = "zh", sessions=None, summarize=None,
                     runtime=None, log=None, transport=None,
                     now_ms: int | None = None) -> dict[str, Any]:
    """手动摘要：与自动共用 build_body/request_payload/meta/set_summary，`reason=manual`。

    失败抛 `CompactError`（带 HTTP 状态与可选响应载荷）；成功返回
    `{summary, summary_up_to, chars, summaryMeta}`。
    """
    sessions = sessions or _sessions
    sm = summarize or _summarize
    rt = runtime or _runtime
    log = log or _context_log
    started = time.monotonic()
    conv = str(getattr(view, "conv", "") or "")
    fields = _attempt_fields(view, reason="manual", lang=lang)
    history = sessions.load_messages(conv)
    meta = sessions.read_meta(conv)
    up_to = max(0, min(int(meta.get("summary_up_to") or 0), len(history)))
    cfg = rt.chat_cfg() or {}
    keep = max(1, int(cfg.get("sum_keep") or sm.DEFAULT_KEEP))
    cut = sm.split_index(history, sm.effective_keep(history, keep))
    limit = int(rt.ctx_limit(view) or 0)
    used = int(meta.get("ctx_used") or 0) or sm.estimate_tokens(history, up_to)
    fields.update({"from": up_to, "upto": cut, "used": used, "limit": limit})
    if cut <= up_to:
        _log_compact(log, fields, started=started, ok=False, error="no_new_content")
        raise CompactError("没有可摘要的新内容（保留最近几轮）", 400,
                           {"ok": False, "error": "没有可摘要的新内容（保留最近几轮）",
                            "summary_up_to": up_to})
    body = sm.build_body(history, start=up_to, upto=cut,
                         prev_summary=str(meta.get("summary") or ""), lang=lang)
    if not body:
        _log_compact(log, fields, started=started, ok=False, error="empty_body")
        raise CompactError("没有可摘要的新内容", 400,
                           {"ok": False, "error": "没有可摘要的新内容"})
    target = sm.summary_target_chars(limit)
    payload = sm.request_payload(view.alias, body, lang=lang, target_chars=target,
                                 chat_template_kwargs=_thinking_off(rt, view))
    try:
        if transport is None:
            transport = rt.make_transport(base=rt.server_base_for(view))
        text = transport.complete(payload)
    except Exception as exc:  # noqa: BLE001 - 上游失败是 502
        _log_compact(log, fields, started=started, ok=False, error=type(exc).__name__)
        raise CompactError("摘要请求失败：" + str(exc), 502) from exc
    if not text:
        _log_compact(log, fields, started=started, ok=False, error="empty_summary")
        raise CompactError("摘要结果为空，稍后再试", 400,
                           {"ok": False, "error": "摘要结果为空，稍后再试"})
    applied = sm.apply(history, text, cut)
    est_before = _est_before(sm, history)
    est_after = _est_after(sm, history, applied["summary_up_to"], applied["summary"])
    record = sm.build_meta(
        summary_id=new_summary_id(), from_index=up_to, upto=applied["summary_up_to"],
        summary=applied["summary"], model=str(getattr(view, "alias", "") or ""),
        lang=lang, reason="manual", est_before=est_before, est_after=est_after,
        used=used, limit=limit, created_at=now_ms,
    )
    try:
        sessions.set_summary(conv, applied["summary"], applied["summary_up_to"], meta=record)
    except Exception as exc:  # noqa: BLE001 - 写入失败明确回 409
        _log_compact(log, fields, started=started, ok=False, error=type(exc).__name__)
        raise CompactError("摘要写入会话失败：" + str(exc), 409) from exc
    fields.update({"est_before": est_before, "est_after": est_after,
                   "summary_chars": len(applied["summary"])})
    _log_compact(log, fields, started=started, ok=True)
    return {"summary": applied["summary"], "summary_up_to": applied["summary_up_to"],
            "chars": len(applied["summary"]), "summaryMeta": record}
