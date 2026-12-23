# -*- coding: utf-8 -*-
"""上下文归档/回读/摘要事件的轻量 JSONL 记录（便于观测与后续评测）。

只记结构化摘要与计数，不记录工具原文、归档正文或任何凭据；写入失败（磁盘满/权限）
只尝试记一条面板告警，绝不阻断对话或归档流程。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from core.panelpaths import DATA_DIR, log

LOG_FILE = DATA_DIR / "context.log"
MAX_BYTES = 4 * 1024 * 1024
_LOCK = threading.Lock()
_KEEP_FILES = 2          # 当前 + 1 个轮转备份


def _rotate(path: Path) -> None:
    """超过上限后把当前文件挪成 .1（只保留一个备份），失败则忽略。"""
    try:
        if path.exists() and path.stat().st_size >= MAX_BYTES:
            old = path.with_name(path.name + ".1")
            os.replace(path, old)
    except OSError:
        pass


def log_event(event: str, **fields) -> bool:
    """追加一条事件：``{"ts": 浮点时间, "event": 事件, ...fields}``；best-effort。"""
    record: dict = {"ts": round(time.time(), 3), "event": str(event or "")}
    for key, value in fields.items():
        if value is None:
            continue
        record[str(key)] = value
    try:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return False
    try:
        with _LOCK:
            _rotate(LOG_FILE)
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return True
    except OSError as exc:  # noqa: BLE001 - 观测日志失败不能影响主流程
        try:
            log(f"上下文事件日志写入失败（{type(exc).__name__}）：{event}")
        except Exception:  # noqa: BLE001
            pass
        return False
