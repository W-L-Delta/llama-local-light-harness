# -*- coding: utf-8 -*-
"""上下文诊断与摘要回滚接口。

- `GET /api/agent/context?conv=`：当前摘要、摘要记录/历史、归档索引（仅元数据）、
  上下文占用与触发配置；只读、只针对本会话；
- `GET /api/agent/archive?conv=&ref=&offset=&limit=`：按归档 ref 分页读原文（界面用，
  元数据/正文来自 `agent.context_archive`）；
- `POST /api/agent/summary/rollback {conv, id?}`：把当前摘要回滚到历史记录（CAS 写，
  经 `agent.sessions.rollback_summary`）。

这些接口受既有 Host/Origin/token 保护；不接受路径参数，不跨会话，不返回归档正文
（上下文概览只列元数据；原文只经 ref/分页接口）。
"""

from __future__ import annotations

import time
from typing import Any

from agent import context_log, sessions, summarize

DEFAULT_ARCHIVE_LIMIT = 4000
ARCHIVE_LIST_LIMIT = 100


def _query(query: Any, key: str) -> str:
    """从 GET query（`parse_qs` 的 dict[str, list[str]]）取第一个值。"""
    if not isinstance(query, dict):
        return ""
    values = query.get(key)
    if isinstance(values, (list, tuple)):
        return str(values[0]) if values else ""
    return str(values or "")


def _int_query(query: Any, key: str, default: int) -> int:
    raw = _query(query, key).strip()
    if raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("参数不合法") from exc


def _archive_enabled(cfg: Any) -> bool:
    """`[chat] context_archive` 开关（只表示新输出是否归档）；缺省/空值按开。"""
    raw = cfg.get("context_archive", True) if isinstance(cfg, dict) else True
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip().lower() not in ("false", "0", "no", "off")
    return bool(raw)


def get_agent_context(h, path, query, A):
    """会话上下文概览：摘要/元数据/历史、归档索引（仅元数据）、占用与触发配置。"""
    conv = _query(query, "conv").strip()
    if not conv:
        return h._error("缺少 conv", 400)
    meta = sessions.read_meta(conv)
    if not meta:
        return h._error("会话不存在", 404)
    archives: list[dict[str, Any]] = []
    try:
        from agent import context_archive

        entries = context_archive.list_entries(conv, limit=ARCHIVE_LIST_LIMIT)
        if isinstance(entries, list):
            archives = entries
    except Exception:  # noqa: BLE001 - 归档索引读失败不能拖垮上下文概览
        archives = []
    limit = 0
    cfg: dict[str, Any] = {}
    try:
        from agent import runtime

        view = runtime.resolve_view(conv)
        limit = int(runtime.ctx_limit(view) or 0)
    except Exception:  # noqa: BLE001 - 模型卡/配置缺失时上限未知按 0
        limit = 0
    try:
        from agent import runtime

        cfg = runtime.chat_cfg() or {}
    except Exception:  # noqa: BLE001 - 配置读取失败按默认展示
        cfg = {}
    try:
        threshold = float(cfg.get("sum_threshold") or summarize.DEFAULT_THRESHOLD)
    except (TypeError, ValueError):
        threshold = summarize.DEFAULT_THRESHOLD
    try:
        keep = int(cfg.get("sum_keep") or summarize.DEFAULT_KEEP)
    except (TypeError, ValueError):
        keep = summarize.DEFAULT_KEEP
    return h._json({
        "ok": True,
        "conv": conv,
        "summary": str(meta.get("summary") or ""),
        "summaryUpTo": int(meta.get("summary_up_to") or 0),
        "summaryMeta": meta.get("summary_meta") or None,
        "summaryHistory": list(meta.get("summary_history") or []),
        "ctxUsed": int(meta.get("ctx_used") or 0),
        "ctxLimit": limit,
        "sumThreshold": threshold,
        "sumKeep": keep,
        "archiveEnabled": _archive_enabled(cfg),
        "archives": archives,
    })


def get_agent_archive(h, path, query, A):
    """按 ref 分页读归档原文（界面查看器用）；失败统一 `{error}`。"""
    conv = _query(query, "conv").strip()
    ref = _query(query, "ref").strip()
    if not conv:
        return h._error("缺少 conv", 400)
    if not ref:
        return h._error("缺少 ref", 400)
    try:
        offset = _int_query(query, "offset", 0)
        limit = _int_query(query, "limit", DEFAULT_ARCHIVE_LIMIT)
    except ValueError as exc:
        return h._error(str(exc), 400)
    try:
        from agent import context_archive
    except Exception:  # noqa: BLE001 - 归档模块不可用按不存在处理
        return h._error("归档不存在或已过期", 404)
    try:
        result = context_archive.read_entry(conv, ref, offset, limit)
    except Exception:  # noqa: BLE001 - 读取异常不暴露细节
        return h._error("归档不存在或已过期", 404)
    if not isinstance(result, dict):
        return h._error("归档不存在或已过期", 404)
    if result.get("ok"):
        return h._json(result)
    message = str(result.get("error") or "")
    if str(result.get("code") or "") == "bad_args":
        return h._error(message or "参数不合法", 400)
    return h._error(message or "归档不存在或已过期", 404)


def _log_rollback(log, conv: str, summary_id: str, *, started: float, ok: bool,
                  error: str = "") -> None:
    fields: dict[str, Any] = {"conv": conv, "ok": bool(ok),
                              "ms": int(max(0.0, time.monotonic() - started) * 1000)}
    if summary_id:
        fields["id"] = summary_id
    if error:
        fields["error"] = error
    try:
        log.log_event("rollback", **fields)
    except Exception:  # noqa: BLE001 - 观测失败不影响回滚
        pass


def post_agent_summary_rollback(h, path, payload, A):
    """摘要回滚：`id` 缺省回上一条；无历史/找不到 → 400，写入失败 → 409。"""
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    conv = str(payload.get("conv") or "").strip()
    if not conv:
        return h._error("缺少 conv", 400)
    raw_id = payload.get("id")
    if raw_id is not None and not isinstance(raw_id, str):
        return h._error("id 必须是字符串", 400)
    target_id = str(raw_id or "").strip()
    started = time.monotonic()
    try:
        result = sessions.rollback_summary(conv, target_id or None)
    except (ValueError, sessions.SessionNotFound) as exc:
        _log_rollback(context_log, conv, target_id, started=started, ok=False,
                      error=type(exc).__name__)
        return h._error(str(exc), 400)
    except sessions.SessionWriteError as exc:
        _log_rollback(context_log, conv, target_id, started=started, ok=False,
                      error=type(exc).__name__)
        return h._error("摘要回滚写入失败：" + str(exc), 409)
    except Exception as exc:  # noqa: BLE001 - 未预期异常明确回 500
        _log_rollback(context_log, conv, target_id, started=started, ok=False,
                      error=type(exc).__name__)
        return h._error("摘要回滚失败：" + str(exc), 500)
    meta = result.get("summaryMeta") if isinstance(result.get("summaryMeta"), dict) else None
    effective = str((meta or {}).get("id") or target_id or "")
    _log_rollback(context_log, conv, effective, started=started, ok=True)
    return h._json({
        "ok": True,
        "conv": conv,
        "summary": str(result.get("summary") or ""),
        "summaryUpTo": int(result.get("summaryUpTo") or 0),
        "summaryMeta": meta,
        "summaryHistory": list(result.get("summaryHistory") or []),
    })
