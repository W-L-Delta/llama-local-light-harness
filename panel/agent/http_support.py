# -*- coding: utf-8 -*-
"""HTTP 回合适配辅助：SSE 帧/订阅、准入后写入、非 transport 异常收尾。

从 `api/agent.py` 拆出，让路由层保持薄；`api/agent.py` re-export 同名私有别名。
这里不推导权限、不跑循环：只做「拿到回合准入之后才写会话」和「异常也要给终止帧」。
"""
from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from typing import Any

from agent.events import ErrorEvent, TurnFinished


def sse_frame(data: dict) -> str:
    return "event: {0}\ndata: {1}\n\n".format(
        data.get("type", "message"), json.dumps(data, ensure_ascii=False, separators=(",", ":")))


class SessionSink:
    """把 loop 产出的消息写回会话文件（agent 是写入方）。"""

    def __init__(self, conv: str, title: str = "") -> None:
        self.conv = conv
        self.title = title
        self.written = 0
        # 本次提交的提问文本（由 _prepare 设置）：首条 user 消息落库时若旧草稿与之一致
        # 就清掉草稿；其他消息/不匹配的新草稿不动。None 表示不清理（regen/CLI 等）。
        self.draft_text: str | None = None
        # 落库成功后的回调：运行登记表据此推进 attach 游标（已落库的事件数）。
        self._persist_listener = None

    def set_persist_listener(self, listener) -> None:
        """设置落库成功回调；旧调用方不设置时保持无副作用。"""
        self._persist_listener = listener if callable(listener) else None

    def _notify_persisted(self) -> None:
        callback = self._persist_listener
        if callback is None:
            return
        try:
            callback()
        except Exception:  # noqa: BLE001 - 观测回调失败不影响消息落库
            pass

    def append(self, message: dict) -> None:
        from agent import sessions

        # 标题只跟着第一条消息写一次，之后留空（否则每轮都会覆盖改过的标题）
        title = self.title if self.written == 0 else None
        clear_draft = (self.draft_text if self.written == 0
                       and str(message.get("role") or "") == "user" else None)
        sessions.append(self.conv, message, title=title, clear_draft_if=clear_draft)
        self.written += 1
        self._notify_persisted()
        if message.get("interrupted") or message.get("failed"):
            # 中断 / 失败都要让提问能「删除这一轮」：旧路径失败时也会给提问打这个标记
            sessions.mark_last_user_interrupted(self.conv)

    def append_many(self, messages) -> None:
        """一轮 assistant(tool_calls)+tool… 一次 CAS 原子写（`loop_messages._persist_round`）。"""
        from agent import sessions

        items = [dict(m) for m in messages if isinstance(m, Mapping)]
        if not items:
            return
        title = self.title if self.written == 0 else None
        sessions.append_many(self.conv, items, title=title)
        self.written += len(items)
        self._notify_persisted()
        if any(m.get("interrupted") or m.get("failed") for m in items):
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


def terminal_events(turn_id: str, code: str, message: str, seq_start: int = 0) -> list[dict]:
    """异常收尾的 error + turn.finished(error)；不依赖 Builder 的当前状态。"""
    turn = turn_id or ("t_err_" + secrets.token_hex(3))
    detail = str(message)[:300]
    return [
        {"type": "error", "proto": 2, "seq": int(seq_start) + 1, "turn_id": turn,
         "agent_id": "root",
         "code": code, "message": detail,
         "error_id": "e_" + secrets.token_hex(3)},
        {"type": "turn.finished", "proto": 2, "seq": int(seq_start) + 2, "turn_id": turn,
         "agent_id": "root",
         "finish_reason": "error",
         "message": {"role": "assistant", "content": "", "failed": True, "failure": detail},
         "usage": None},
    ]


def serve_job(h, job, since: int = 0) -> None:
    """把后台回合的事件镜像给一条 SSE 连接；写失败只退订，不取消生成。"""
    cursor = max(0, int(since))
    try:
        while True:
            gone = getattr(h, "_client_gone", None)
            if callable(gone):
                try:
                    if gone():
                        return
                except Exception:  # noqa: BLE001 - 探活失败按断开处理
                    return
            batch, done = job.wait_events(cursor, 0.2)
            for data in batch:
                if not h._stream_write(sse_frame(data)):
                    return
                cursor += 1
            if done and cursor >= job.count():
                return
    finally:
        h._stream_end()


def flag(raw: Any) -> bool:
    """解析请求里的布尔开关（当前用于 regen）：`"false"` 不能当 True。"""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw == 1
    if isinstance(raw, str):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    return False


def bind_run_cursor(ctx: Mapping[str, Any], job: Any) -> None:
    """把回合的落库游标接到 sink：在写入消息前启用追踪（从 0 起），每次落库推进。"""
    session = ctx.get("session") if isinstance(ctx, Mapping) else None
    setter = getattr(session, "set_persist_listener", None)
    enable = getattr(job, "enable_persisted_cursor", None)
    if not callable(setter) or not callable(enable):
        return
    enable()
    setter(lambda: job.mark_persisted())


def commit_start(ctx: Mapping[str, Any]) -> None:
    """准入成功后的会话写入：regen 截断上一轮回答；普通请求写入提问。

    必须在 `agent_runs.create` 成功（stream 还要拿到长连接额度）之后调用：准入或
    校验失败时，磁盘上的旧回答必须原样保留。
    """
    from agent import sessions

    view = ctx["view"]
    if ctx.get("regen"):
        kept = sessions.drop_after_last_user(view.conv)
        if kept is None:
            raise sessions.SessionWriteError("没有可重新生成的一轮")
        if ctx.get("regen_mark_perm"):
            try:
                sessions.mark_last_user_perm_changed(view.conv)
            except Exception:  # noqa: BLE001 - 展示标记失败不影响重跑
                pass
        return
    session = ctx.get("session")
    if session is not None:
        session.append(ctx["user_message"])


def record_failed_turn(ctx: Mapping[str, Any], detail: str) -> bool:
    """非 transport 异常：补一条 failed 占位（_SessionSink 会顺手标 user interrupted）。"""
    session = ctx.get("session") if isinstance(ctx, Mapping) else None
    if session is None:
        return False
    from agent.loop_messages import _failed_message

    try:
        session.append(_failed_message(str(detail)))
        return True
    except Exception:  # noqa: BLE001 - 会话也写不进去时只能保留原错误
        return False


def failure_events(turn_id: str, detail: str) -> list:
    """`/api/agent/run` 异常时的 error + turn.finished(error) 事件对象（进响应形状）。"""
    from agent.loop_messages import _failed_message

    return [
        ErrorEvent(code="agent_internal", message="服务端控制面失败",
                   error_id="e_" + secrets.token_hex(2)),
        TurnFinished(turn_id=turn_id, finish_reason="error",
                     message=_failed_message(str(detail)), usage=None),
    ]
