# -*- coding: utf-8 -*-
"""ask_user 的一次性提问票据（进程内，等待中的回合专用）。

和审批票据是两件事：
- 审批问的是「允不允许做这个有副作用的操作」，只有 allow/deny；
- ask_user 问的是「请给模型一个回答」，带自由文本，没有授权语义。
因此不复用 approval 的 granted/asked 账本，也不把回答内容写进审批审计。
票据只活在当前面板进程里；重启、断线或超时后旧票据自动失效，不回放回答。
"""
from __future__ import annotations

import json
import secrets
import threading
import time

ASK_TTL = 300.0
MAX_TICKETS = 64
MAX_QUESTION = 500
MAX_OPTIONS = 6
MAX_OPTION = 80
MAX_ANSWER = 2000

_LOCK = threading.Lock()
_TICKETS: dict[str, dict] = {}


def validate_args(args: dict | None) -> tuple[str, list[str], str]:
    """校验 ask_user 的 question/options，返回 (question, options, error)。"""
    if not isinstance(args, dict):
        return "", [], "参数必须是对象"
    question = str(args.get("question") or "").strip()
    if not question:
        return "", [], "question 不能为空"
    if len(question) > MAX_QUESTION:
        return "", [], f"question 太长（上限 {MAX_QUESTION} 字）"
    raw = args.get("options")
    if raw is None:
        raw = []
    if not isinstance(raw, (list, tuple)):
        return "", [], "options 必须是字符串数组"
    options: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            return "", [], "options 必须是字符串数组"
        value = item.strip()
        if not value:
            return "", [], "options 里不能有空选项"
        if len(value) > MAX_OPTION:
            return "", [], f"单个选项太长（上限 {MAX_OPTION} 字）"
        if value in options:
            return "", [], "options 里有重复选项"
        options.append(value)
    if len(options) == 1:
        return "", [], "options 要么不提供，要么至少给 2 个（上限 6 个）"
    if len(options) > MAX_OPTIONS:
        return "", [], f"options 最多 {MAX_OPTIONS} 个"
    return question, options, ""


def _prune_locked(now: float) -> None:
    for tid in [k for k, v in _TICKETS.items() if float(v.get("expires") or 0) <= now]:
        _TICKETS.pop(tid, None)


def request(conv: str, question: str, options: list[str] | None = None) -> dict:
    """签发一次性提问票据。返回 {ok, ticket, expires_at} 或 {ok: False, error}。"""
    conv = str(conv or "").strip()
    question, options, error = validate_args({"question": question,
                                               "options": options or []})
    if error:
        return {"ok": False, "error": error}
    if not conv:
        return {"ok": False, "error": "缺少会话 id，无法向用户提问"}
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        if len(_TICKETS) >= MAX_TICKETS:
            return {"ok": False, "error": "待回答的问题太多，请稍后重试"}
        tid = secrets.token_hex(12)
        _TICKETS[tid] = {
            "conv": conv, "question": question, "options": list(options),
            "created": now, "expires": now + ASK_TTL, "status": "pending",
            "answer": "",
        }
    return {"ok": True, "ticket": tid, "expires_at": int(now + ASK_TTL)}


def answer(ticket: str, payload: str, *, cancel: bool = False) -> dict:
    """提交用户回答；一张票只能成功提交一次。"""
    tid = str(ticket or "").strip()
    if not tid:
        return {"ok": False, "error": "缺少提问票据"}
    text = str(payload or "").strip()
    if not cancel:
        if not text:
            return {"ok": False, "error": "回答不能为空"}
        if len(text) > MAX_ANSWER:
            return {"ok": False, "error": f"回答太长（上限 {MAX_ANSWER} 字）"}
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        rec = _TICKETS.get(tid)
        if not rec:
            return {"ok": False, "error": "这个问题已失效（过期或已处理），请重新让模型提问"}
        if rec.get("status") != "pending":
            return {"ok": False, "error": "这个问题已经回答或取消了"}
        rec["status"] = "cancelled" if cancel else "answered"
        rec["answer"] = "" if cancel else text
    return {"ok": True, "status": rec["status"]}


def wait_answer(ticket: str, timeout: float = ASK_TTL, step: float = 0.05,
                should_stop=None) -> dict:
    """等用户回答/取消；返回 {status: answered|cancelled|timeout|gone|aborted, answer}。

    `wait_answer` 取走票据（一次性）；调用方必须把返回值转成同 call_id 的
    tool.result，不能让它悬挂在事件流里。
    """
    tid = str(ticket or "").strip()
    if not tid:
        return {"status": "gone", "answer": ""}
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        now = time.time()
        with _LOCK:
            rec = _TICKETS.get(tid)
            if not rec:
                return {"status": "gone", "answer": ""}
            status = str(rec.get("status") or "pending")
            if status in ("answered", "cancelled"):
                _TICKETS.pop(tid, None)
                return {"status": status, "answer": str(rec.get("answer") or "")}
            if now > float(rec.get("expires") or 0) or now > deadline:
                _TICKETS.pop(tid, None)
                return {"status": "timeout", "answer": ""}
        if should_stop is not None:
            try:
                if should_stop():
                    with _LOCK:
                        _TICKETS.pop(tid, None)
                    return {"status": "aborted", "answer": ""}
            except Exception:  # noqa: BLE001 - 回调坏了就当没取消
                pass
        time.sleep(max(0.01, float(step)))


def snapshot() -> dict:
    """调试/测试用：当前未完成的提问数。"""
    with _LOCK:
        _prune_locked(time.time())
        return {"pending": len(_TICKETS)}


def _dumps(value) -> str:  # pragma: no cover - 留给调试
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
