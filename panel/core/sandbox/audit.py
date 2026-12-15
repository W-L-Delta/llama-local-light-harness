# -*- coding: utf-8 -*-
"""沙箱审计：级别变更、风险确认、降级拦截、无隔离回落和运行错误。

写入沿用 panel 的统一 auditlog（JSONL + 4MB 轮转）；失败不静默，状态由
/api/state 的审计告警出口暴露。沙箱本身的执行/隔离边界不依赖这个文件。
"""
from __future__ import annotations

from core import auditlog
from core.panelpaths import DATA_DIR

AUDIT_FILE = DATA_DIR / "sandbox.log"
AUDIT_MAX_BYTES = 4 * 1024 * 1024


def write(event: dict) -> dict:
    payload = {"source": "sandbox"}
    payload.update(event or {})
    return auditlog.write(AUDIT_FILE, payload, max_bytes=AUDIT_MAX_BYTES)
