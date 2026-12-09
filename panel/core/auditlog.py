# -*- coding: utf-8 -*-
"""审计日志统一写入：失败必须可见，并能被调用方用来 fail closed（v0.3 / 审计 S4）。

以前 `approval._audit` 和 `shellguard.audit` 各自 `try/except/pass`：审计写不进去时
没有任何出口，「审计已经失效」这件事用户看不到、测试也看不到。现在统一到这里：

- `write()` **绝不抛**，返回 `{ok, error, path}`；失败时写 stderr + `panel.log`，
  并记进 `_STATUS`；
- `status()` / `warning()` 给 `/api/state` 用；同一路径后来写成功会清掉该路径的失败；
- 高风险操作（shell / 删除 / 工作区外写）由 `ctl.exec_tool` 按返回值决定 **fail closed**：
  写不下审计就不执行（报告见 P §5.1）。

注意：这里只保证「记录这件事本身不会静默失败」，不是沙箱，也不防篡改——审计文件
仍在面板数据目录里，能改文件的人同样能改它。
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

from core.panelpaths import log

MAX_BYTES = 4 << 20          # 单个审计文件 4MB 轮转（与 shellguard 原实现一致）
_LOCK = threading.Lock()     # 轮转 + 追加要串行，否则并发写可能把新文件转走
_STATUS: dict[str, dict] = {}


def _rotate(path: Path, max_bytes: int) -> None:
    """超过上限就改名成 `.1`（不是删掉——删掉等于丢历史）。"""
    try:
        if path.exists() and path.stat().st_size > max_bytes:
            backup = path.with_suffix(path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            path.rename(backup)
    except OSError:
        pass


def write(path, event: dict, *, max_bytes: int = MAX_BYTES) -> dict:
    """追加一条 JSONL。返回 {ok, error, path}，**不抛异常**。

    路径由调用方传入（`approval.AUDIT_FILE` / `shellguard.AUDIT_FILE` 都可被测试
    patch），这个模块只负责「写 + 失败可见」。
    """
    target = Path(path)
    record = {"ts": round(time.time(), 3), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    record.update(event or {})
    try:
        with _LOCK:
            _rotate(target, max_bytes)
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001  审计失败不能把工具调用搞崩
        error = f"{type(exc).__name__}: {exc}"
        _STATUS[str(target)] = {"ok": False, "path": str(target),
                                "at": time.time(), "error": error}
        _complain(f"审计日志写入失败：{target}（{error}）")
        return {"ok": False, "error": error, "path": str(target)}
    _STATUS[str(target)] = {"ok": True, "path": str(target),
                            "at": time.time(), "error": ""}
    return {"ok": True, "error": "", "path": str(target)}


def _complain(message: str) -> None:
    """stderr + panel.log 双通道；两条都失败也不能抛。"""
    try:
        print(f"[panel] {message}", file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001  pythonw 下 stderr 可能是 None
        pass
    try:
        log(message)
    except Exception:  # noqa: BLE001
        pass


def status() -> dict:
    """最近一次失败的路径与原因；全部正常时返回 ok=True。"""
    bad = [item for item in _STATUS.values() if not item.get("ok")]
    if not bad:
        return {"ok": True, "path": "", "at": 0, "error": ""}
    latest = max(bad, key=lambda item: float(item.get("at") or 0))
    return dict(latest)


def warning() -> str:
    """`/api/state.audit_warning` 用的一句话；正常时为空串。"""
    info = status()
    if info.get("ok"):
        return ""
    return (f"审计日志不可写：{info.get('path')}（{info.get('error')}）；"
            "shell / 删除 / 工作区外写已被拒绝，其余操作照常但可能缺少审计记录")
