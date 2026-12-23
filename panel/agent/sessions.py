# -*- coding: utf-8 -*-
"""会话写入：agent 侧把消息落到会话文件里（带 CAS 重试）。

设计文档 §5.6：迁移后消息由 agent 写，浏览器只保留草稿/队列/滚动等 UI 状态；
写会话必须走既有 CAS。`panelsess.save_sessions()` 只提供**整包**写，所以这里的做法是：

    读整包（load_sessions）→ 追加消息 → updatedAt 用新的 → baseUpdatedAt 用读到的
    → save_sessions；撞上 SessionConflict 就重读重试

为什么 `updatedAt` 必须换新值：它既是下次 CAS 的基线，也是"别的窗口该重新加载"的信号。
沿用它原来的值会让浏览器的 `syncedAt` 继续匹配，冲突检测形同虚设。

为什么最多重试几次就放弃：另一个窗口在持续写的时候，无脑重试只会把两个窗口都拖慢；
三次之后明确失败，由调用方决定是提示操作者还是丢弃本轮。
"""

from __future__ import annotations

import functools
import secrets
import threading
import time
from typing import Any, Mapping, Sequence

MAX_ATTEMPTS = 3
RETRY_DELAY = 0.05
SUMMARY_HISTORY_MAX = 8     # summaryHistory 保留条数（新的在前，含摘要全文）

# 进程内串行化「读整包 → 改 → 写回」。CAS 保护的是**别的进程/别的窗口**，
# 但它自己的重试成本很高：同一进程里两个线程同时写，一个必然白跑一轮。
# 一个模块级锁把这种内耗消掉，跨进程仍然靠 CAS 兜底。
_WRITE_LOCK = threading.RLock()


def _serialized(fn):
    """把整个「读-改-写」串起来执行（可重入：append → append_many 不会自锁）。"""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _WRITE_LOCK:
            return fn(*args, **kwargs)

    return wrapper


class SessionWriteError(RuntimeError):
    """会话写不进去（不存在 / 反复冲突 / 消息文件损坏拒绝覆盖）。"""


class SessionNotFound(SessionWriteError):
    """目标会话不存在；回滚入口据此把「不存在」与写入失败区分开。"""


def _save(panelsess, payload) -> int:
    """写盘；把「损坏文件拒绝覆盖」（SessionCorrupt）统一转成 SessionWriteError。

    这类失败重试也没用（原文件坏着、不能拿空历史盖掉），不进入 CAS 重试循环。
    """
    try:
        return panelsess.save_sessions(payload)
    except panelsess.SessionCorrupt as exc:
        raise SessionWriteError(str(exc) or "会话消息文件损坏，已拒绝覆盖") from exc


def append(conv_id: str, message: Mapping[str, Any], *,
           attempts: int = MAX_ATTEMPTS, title: str | None = None,
           clear_draft_if: str | None = None) -> dict[str, Any]:
    """往会话末尾追加一条消息，返回 {ok, attempts, bytes}。

    `clear_draft_if` 仅用于提交提问：若会话里保存的输入草稿与这次发出的文本一致
    就一并清空（与消息同一次 CAS 落库），避免回合结束后重新加载把已发送内容带回输入框。
    """
    return append_many(conv_id, [message], attempts=attempts, title=title,
                       clear_draft_if=clear_draft_if)


@_serialized
def append_many(conv_id: str, messages: Sequence[Mapping[str, Any]], *,
                attempts: int = MAX_ATTEMPTS, title: str | None = None,
                clear_draft_if: str | None = None) -> dict[str, Any]:
    """追加多条（一个回合的 assistant/tool 消息），一次 CAS 写完。

    `title` 非空时顺手改会话标题：浏览器在服务端控制面下不再整包写会话，
    标题也得跟着消息一起落库，否则「新会话」永远改不过来。
    `clear_draft_if` 非空且本批含 user 消息时：`conv.draft` 去掉首尾空白后与给定
    文本相同才清空；发送过程中新输入的不同草稿保留。清空与消息同一次写盘。
    """
    from core import panelsess

    conv_key = str(conv_id or "").strip()
    if not conv_key:
        raise SessionWriteError("缺少会话 id")
    pending = [dict(m) for m in messages if isinstance(m, Mapping)]
    if not pending:
        return {"ok": True, "attempts": 0, "bytes": 0}

    last_error = ""
    for attempt in range(1, max(1, int(attempts)) + 1):
        data = panelsess.load_sessions()
        if not isinstance(data, dict):
            raise SessionWriteError("会话存储为空：先在前端建一个会话")
        conv = find_conv(data, conv_key)
        if conv is None:
            raise SessionWriteError(f"会话不存在：{conv_key}")

        bucket = conv.get("messages")
        if not isinstance(bucket, list):
            bucket = []
            conv["messages"] = bucket
        bucket.extend(pending)          # 已经复制过，不会污染调用方
        # 标题只在还是默认值时才写：迁移前 `autoTitle()` 是 `if (c.title === "新会话")`。
        # 无条件写会让「改过的标题」被下一条消息冲掉（2026-12-13 回归）。
        if title and str(conv.get("title") or "").strip() in ("", "新会话"):
            conv["title"] = str(title)[:120]
        # 提问已落库：把与这次提问一致的旧草稿一并清掉（同一次 CAS）；不匹配说明发送中
        # 又输入了新内容，保留新草稿。草稿清空必须落盘，否则回合结束后 loadState 会把它读回。
        if (clear_draft_if is not None
                and any(str(item.get("role") or "") == "user" for item in pending)):
            draft = conv.get("draft")
            if (isinstance(draft, str) and draft.strip()
                    and draft.strip() == str(clear_draft_if).strip()):
                conv["draft"] = ""
        # 上下文占用：旧路径每轮把真实 usage 写回 `conv.ctxUsed`（tools.js:406），
        # 占用环才不会退回字符估算。中断/失败轮没有可用用量，跳过（与旧路径一致）。
        for item in pending:
            if str(item.get("role") or "") != "assistant":
                continue
            if item.get("interrupted") or item.get("failed"):
                continue
            meta = item.get("meta")
            total = int(meta.get("t") or 0) if isinstance(meta, Mapping) else 0
            if total > 0:
                conv["ctxUsed"] = total

        payload = dict(data)
        payload["baseUpdatedAt"] = int(data.get("updatedAt") or 0)
        payload["updatedAt"] = int(time.time() * 1000)
        try:
            size = _save(panelsess, payload)
        except panelsess.SessionConflict as exc:
            last_error = str(exc) or "会话冲突"
            if attempt < attempts:
                time.sleep(RETRY_DELAY * attempt)
            continue
        return {"ok": True, "attempts": attempt, "bytes": int(size or 0)}

    raise SessionWriteError(f"会话在别处被反复修改，写入失败（{last_error or '冲突'}）")


def _summary_meta(conv: Mapping[str, Any]) -> dict[str, Any] | None:
    """当前摘要记录（`summaryMeta`）；缺失/形状不对按 None。"""
    meta = conv.get("summaryMeta")
    return dict(meta) if isinstance(meta, Mapping) else None


def _summary_history(conv: Mapping[str, Any]) -> list[dict[str, Any]]:
    """历史摘要（新的在前、含摘要全文）；坏条目与超量历史在这里收口。"""
    raw = conv.get("summaryHistory")
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, Mapping) and isinstance(item.get("summary"), str) and item.get("summary"):
            out.append(dict(item))
    return out[:SUMMARY_HISTORY_MAX]


def read_meta(conv_id: str) -> dict[str, Any]:
    """读会话的元数据（摘要、裁剪点、占用、摘要记录/历史）；会话不存在返回空字典。"""
    from core import panelsess

    data = panelsess.load_sessions()
    if not isinstance(data, dict):
        return {}
    conv = find_conv(data, str(conv_id or ""))
    if not isinstance(conv, dict):
        return {}
    return {
        "summary": str(conv.get("summary") or ""),
        "summary_up_to": int(conv.get("summaryUpTo") or 0),
        "ctx_used": int(conv.get("ctxUsed") or 0),
        "title": str(conv.get("title") or ""),
        "summary_meta": _summary_meta(conv),
        "summary_history": _summary_history(conv),
    }


@_serialized
def set_summary(conv_id: str, summary: str, summary_up_to: int, *,
                meta: Mapping[str, Any] | None = None,
                attempts: int = MAX_ATTEMPTS) -> dict[str, Any]:
    """写回摘要与裁剪点（CAS）。摘要属于会话级元数据，消息数组不动。

    `meta` 为空保持旧行为：只改 summary/summaryUpTo/ctxUsed=0，不追加历史。
    传入 `meta` 时写入 `summaryMeta`，并把旧 current 放到 `summaryHistory` 最前
    （最多 `SUMMARY_HISTORY_MAX` 条；旧 current 与本次 id 相同则不重复记）。
    `summary`/`upto`/`chars` 以本次写入值为准；写入失败不改变旧值。
    """
    from core import panelsess

    conv_key = str(conv_id or "").strip()
    if not conv_key:
        raise SessionWriteError("缺少会话 id")
    last_error = ""
    for attempt in range(1, max(1, int(attempts)) + 1):
        data = panelsess.load_sessions()
        if not isinstance(data, dict):
            raise SessionWriteError("会话存储为空：先在前端建一个会话")
        conv = find_conv(data, conv_key)
        if conv is None:
            raise SessionWriteError(f"会话不存在：{conv_key}")
        text = str(summary or "")
        upto = max(0, int(summary_up_to or 0))
        record: dict[str, Any] | None = None
        history: list[dict[str, Any]] | None = None
        if meta is not None:
            record = dict(meta)
            record["summary"] = text
            record["upto"] = upto
            record["chars"] = len(text)
            if not str(record.get("id") or "").strip():
                record["id"] = "sum_" + secrets.token_hex(6)
            old_current = _summary_meta(conv)
            old_history = _summary_history(conv)
            carried: list[dict[str, Any]] = []
            if old_current and old_current.get("summary") \
                    and str(old_current.get("id") or "") != str(record["id"]):
                carried.append(old_current)
            history = (carried + old_history)[:SUMMARY_HISTORY_MAX]
        conv["summary"] = text
        conv["summaryUpTo"] = upto
        conv["ctxUsed"] = 0                      # 让占用环按裁剪后的历史重算
        if record is not None:
            conv["summaryMeta"] = record
            conv["summaryHistory"] = history
        payload = dict(data)
        payload["baseUpdatedAt"] = int(data.get("updatedAt") or 0)
        payload["updatedAt"] = int(time.time() * 1000)
        try:
            size = _save(panelsess, payload)
        except panelsess.SessionConflict as exc:
            last_error = str(exc) or "会话冲突"
            if attempt < attempts:
                time.sleep(RETRY_DELAY * attempt)
            continue
        result: dict[str, Any] = {"ok": True, "attempts": attempt, "bytes": int(size or 0)}
        if record is not None:
            result["summaryMeta"] = dict(record)
            result["summaryHistory"] = [dict(item) for item in (history or [])]
        return result
    raise SessionWriteError(f"会话在别处被反复修改，写入失败（{last_error or '冲突'}）")


@_serialized
def rollback_summary(conv_id: str, target_id: str | None = None, *,
                     attempts: int = MAX_ATTEMPTS) -> dict[str, Any]:
    """把当前摘要回滚到 `summaryHistory` 里的一条旧记录（CAS 写，消息数组不动）。

    `target_id` 为空取 `summaryHistory[0]`（最近一条旧摘要）；等于当前
    `summaryMeta.id` 视为幂等 no-op（不写盘，返回当前状态）。回滚后 target 成为
    current，history 只剩 target 之后的更旧记录。无历史/找不到 target 抛
    `ValueError`，会话不存在抛 `SessionNotFound`，写失败抛 `SessionWriteError`。
    """
    from core import panelsess

    conv_key = str(conv_id or "").strip()
    if not conv_key:
        raise ValueError("缺少会话 id")
    wanted = str(target_id or "").strip()
    last_error = ""
    for attempt in range(1, max(1, int(attempts)) + 1):
        data = panelsess.load_sessions()
        if not isinstance(data, dict):
            raise SessionWriteError("会话存储为空：先在前端建一个会话")
        conv = find_conv(data, conv_key)
        if conv is None:
            raise SessionNotFound(f"会话不存在：{conv_key}")
        current = _summary_meta(conv)
        history = _summary_history(conv)
        if wanted:
            if current is not None and str(current.get("id") or "") == wanted:
                return {"ok": True, "attempts": 0, "bytes": 0, "conv": conv_key,
                        "summary": str(conv.get("summary") or ""),
                        "summaryUpTo": max(0, int(conv.get("summaryUpTo") or 0)),
                        "summaryMeta": current,
                        "summaryHistory": [dict(item) for item in history]}
            index = next((i for i, item in enumerate(history)
                          if str(item.get("id") or "") == wanted), -1)
            if index < 0:
                raise ValueError("没有可回滚的历史摘要")
        else:
            if not history:
                raise ValueError("没有可回滚的历史摘要")
            index = 0
        target = dict(history[index])
        text = str(target.get("summary") or "")
        try:
            upto = max(0, int(target.get("upto") or 0))
        except (TypeError, ValueError):
            upto = 0
        target["summary"] = text
        target["upto"] = upto
        tail = [dict(item) for item in history[index + 1:]]
        conv["summary"] = text
        conv["summaryUpTo"] = upto
        conv["ctxUsed"] = 0
        conv["summaryMeta"] = target
        conv["summaryHistory"] = tail
        payload = dict(data)
        payload["baseUpdatedAt"] = int(data.get("updatedAt") or 0)
        payload["updatedAt"] = int(time.time() * 1000)
        try:
            size = _save(panelsess, payload)
        except panelsess.SessionConflict as exc:
            last_error = str(exc) or "会话冲突"
            if attempt < attempts:
                time.sleep(RETRY_DELAY * attempt)
            continue
        return {"ok": True, "attempts": attempt, "bytes": int(size or 0), "conv": conv_key,
                "summary": text, "summaryUpTo": upto, "summaryMeta": dict(target),
                "summaryHistory": [dict(item) for item in tail]}
    raise SessionWriteError(f"会话在别处被反复修改，写入失败（{last_error or '冲突'}）")


@_serialized
def drop_after_last_user(conv_id: str, *, attempts: int = MAX_ATTEMPTS) -> dict[str, Any] | None:
    """重新生成用：删掉最后一条 user 之后的全部消息，返回那条 user 消息。

    返回 None 表示没有可重跑的一轮（空会话 / 只有助手消息）。
    这是"重新生成"在服务端的实现：提问保留、回答连同工具往返一起丢掉，
    然后照常跑一轮——和前端 `regenerateAnswer()` 的 `splice(ui + 1)` 等价。
    """
    from core import panelsess

    conv_key = str(conv_id or "").strip()
    if not conv_key:
        return None
    for attempt in range(1, max(1, int(attempts)) + 1):
        data = panelsess.load_sessions()
        if not isinstance(data, dict):
            return None
        conv = find_conv(data, conv_key)
        bucket = conv.get("messages") if isinstance(conv, dict) else None
        if not isinstance(bucket, list):
            return None
        last_user = -1
        for index in range(len(bucket) - 1, -1, -1):
            message = bucket[index]
            if isinstance(message, dict) and message.get("role") == "user":
                last_user = index
                break
        if last_user < 0:
            return None
        kept = bucket[:last_user + 1]
        if kept == bucket:
            return None                      # 最后一条就是 user，没有可丢的回答
        conv["messages"] = kept
        payload = dict(data)
        payload["baseUpdatedAt"] = int(data.get("updatedAt") or 0)
        payload["updatedAt"] = int(time.time() * 1000)
        try:
            _save(panelsess, payload)
        except panelsess.SessionConflict:
            if attempt < attempts:
                time.sleep(RETRY_DELAY * attempt)
            continue
        return dict(kept[-1])
    return None


@_serialized
def delete_turn(conv_id: str, index: int | None = None, *, attempts: int = MAX_ATTEMPTS) -> dict[str, Any]:
    """删除一轮：index 为空时删最后一条 user 起的整轮；否则删该 user 对应的一轮。

    浏览器的“删除这一轮 / 删除这条提问”以前直接 splice + save()；服务端接管消息后
    必须由这里改文件，否则下一次 loadState 会把删掉的内容又带回来。

    B-04：index 分支只在**当前轮边界**内删除——从该 user 起，删到下一轮 user
    之前（没有下一条就删到末尾）。轮内的回答、工具往返与中断/失败占位一起删；
    不会像旧实现那样一直向后扫到后面某轮的中断占位，把中间的正常轮次一起带走。
    """
    from core import panelsess

    conv_key = str(conv_id or "").strip()
    if not conv_key:
        raise SessionWriteError("缺少会话 id")
    for attempt in range(1, max(1, int(attempts)) + 1):
        data = panelsess.load_sessions()
        if not isinstance(data, dict):
            raise SessionWriteError("会话存储为空：先在前端建一个会话")
        conv = find_conv(data, conv_key)
        if conv is None:
            raise SessionWriteError(f"会话不存在：{conv_key}")
        bucket = conv.get("messages")
        if not isinstance(bucket, list) or not bucket:
            return {"ok": True, "removed": 0, "attempts": attempt}
        if index is None:
            start = -1
            for i in range(len(bucket) - 1, -1, -1):
                if isinstance(bucket[i], dict) and bucket[i].get("role") == "user":
                    start = i
                    break
            if start < 0:
                return {"ok": True, "removed": 0, "attempts": attempt}
            end = len(bucket)
        else:
            start = int(index)
            if start < 0 or start >= len(bucket) or not isinstance(bucket[start], dict) \
                    or bucket[start].get("role") != "user":
                raise SessionWriteError("要删除的提问下标无效")
            # 当前轮边界 = 从 start 起到下一条 user 之前（没有下一条就到最后）。
            # 轮内的回答、工具往返、中断/失败占位都属于这一轮，一起删；绝不越过
            # 下一条 user（旧实现会向后扫到后面某轮的中断占位，把中间正常轮次全删，B-04）。
            end = start + 1
            while end < len(bucket):
                msg = bucket[end]
                if isinstance(msg, dict) and msg.get("role") == "user":
                    break
                end += 1
        removed = end - start
        cut = int(conv.get("summaryUpTo") or 0)
        if cut > start:
            conv["summaryUpTo"] = (cut - removed) if (start + removed <= cut) else start
        conv["messages"] = bucket[:start] + bucket[end:]
        conv["ctxUsed"] = 0
        payload = dict(data)
        payload["baseUpdatedAt"] = int(data.get("updatedAt") or 0)
        payload["updatedAt"] = int(time.time() * 1000)
        try:
            size = _save(panelsess, payload)
        except panelsess.SessionConflict as exc:
            if attempt < attempts:
                time.sleep(RETRY_DELAY * attempt)
                continue
            raise SessionWriteError(f"会话在别处被反复修改，删除失败（{exc}）") from exc
        return {"ok": True, "removed": removed, "attempts": attempt, "bytes": int(size or 0)}
    return {"ok": False, "removed": 0, "attempts": attempts}


@_serialized
def _mark_last_user_flag(conv_id: str, key: str, *, attempts: int = MAX_ATTEMPTS) -> bool:
    """给最后一条 user 消息打一个展示用布尔标记（interrupted / perm_changed 等）。"""
    from core import panelsess

    conv_key = str(conv_id or "").strip()
    if not conv_key:
        return False
    for attempt in range(1, max(1, int(attempts)) + 1):
        data = panelsess.load_sessions()
        if not isinstance(data, dict):
            return False
        conv = find_conv(data, conv_key)
        bucket = conv.get("messages") if isinstance(conv, dict) else None
        if not isinstance(bucket, list):
            return False
        target = None
        for message in reversed(bucket):
            if isinstance(message, dict) and message.get("role") == "user":
                target = message
                break
        if target is None or target.get(key):
            return bool(target)
        target[key] = True
        payload = dict(data)
        payload["baseUpdatedAt"] = int(data.get("updatedAt") or 0)
        payload["updatedAt"] = int(time.time() * 1000)
        try:
            _save(panelsess, payload)
            return True
        except panelsess.SessionConflict:
            if attempt < attempts:
                time.sleep(RETRY_DELAY * attempt)
    return False


def mark_last_user_interrupted(conv_id: str, *, attempts: int = MAX_ATTEMPTS) -> bool:
    """把最后一条 user 消息标成 `interrupted: true`（前端据此允许删除这一轮）。

    旧路径是浏览器在中断时顺手改的；现在写入方在服务端，这一步也得跟过来，
    否则刷新之后「删除这一轮」的入口会消失。
    """
    return _mark_last_user_flag(conv_id, "interrupted", attempts=attempts)


def mark_last_user_perm_changed(conv_id: str, *, attempts: int = MAX_ATTEMPTS) -> bool:
    """给最后一条提问打「本轮工具权限已更新」标记（聊天页画小分隔用，W8-03）。"""
    return _mark_last_user_flag(conv_id, "perm_changed", attempts=attempts)


def find_conv(data: Mapping[str, Any], conv_id: str) -> dict[str, Any] | None:
    """在整包会话里按 id 找会话对象（跨所有工作区）。"""
    for workspace in data.get("workspaces") or []:
        if not isinstance(workspace, dict):
            continue
        for conv in workspace.get("convs") or []:
            if isinstance(conv, dict) and str(conv.get("id") or "") == conv_id:
                return conv
    return None


def load_messages(conv_id: str) -> list[dict[str, Any]]:
    """读某个会话的消息（给 CLI/agent 组装历史用）。"""
    from core import panelsess

    data = panelsess.load_sessions()
    if not isinstance(data, dict):
        return []
    conv = find_conv(data, str(conv_id or ""))
    messages = conv.get("messages") if isinstance(conv, dict) else None
    return [dict(m) for m in messages or [] if isinstance(m, Mapping)]
