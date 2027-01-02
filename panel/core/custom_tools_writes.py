# -*- coding: utf-8 -*-
"""自定义工具 ``writes`` 声明的落地辅助：声明路径解析、调用前快照与产物观察。

边界：

- 只按 manifest 的 ``writes.params`` 解析实参里声明的路径；仅工作区内（相对路径或
  工作区内绝对路径），越界、符号链接逃逸、空值一律不入目标清单。
- 只有 ``writes.snapshot=true`` 才请求快照；快照复用 ``core.checkpoints.snapshot_paths``，
  只备份工作区内已存在的普通文件（新建/目录/超过单文件上限按既有规则跳过）。
- 请求快照且确有已存在文件却无法建立（如缺少会话 id、读盘失败、超限）时返回错误，
  调用方必须拒绝执行；不能把未完成的快照报告成成功。
- 产物只报告声明路径中本次调用后确实新建或内容/状态发生变化的普通文件；失败调用
  不报告产物。未声明路径的任意代码行为不在观察范围内，也不据此宣称只读。
"""
from __future__ import annotations

import hashlib
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.paths import resolve_path

MAX_HASH_BYTES = 1024 * 1024


def snapshot_requested(record: Mapping[str, Any]) -> bool:
    """作者是否在 manifest 的 ``writes.snapshot`` 请求调用前自动快照。"""
    writes = record.get("writes") if isinstance(record, Mapping) else None
    return bool(writes.get("snapshot")) if isinstance(writes, Mapping) else False


def declared_write_targets(record: Mapping[str, Any], args: Any,
                           workspace: Any) -> list[str]:
    """按 ``writes.params`` 解析出工作区内的目标路径（相对 POSIX 路径）。"""
    if not isinstance(record, Mapping) or not isinstance(args, Mapping):
        return []
    writes = record.get("writes")
    params = writes.get("params") if isinstance(writes, Mapping) else None
    if not isinstance(params, (list, tuple)):
        return []
    ws = str(workspace or "").strip()
    if not ws:
        return []
    try:
        root = Path(ws).resolve()
    except OSError:
        return []
    targets: list[str] = []
    for key in params:
        if not isinstance(key, str):
            continue
        raw = args.get(key)
        values = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple)) else []
        for value in values:
            if not isinstance(value, str) or not value.strip():
                continue
            try:
                target = resolve_path(ws, value, allow_outside=False)
                relative = target.resolve().relative_to(root).as_posix()
            except (PermissionError, ValueError, OSError):
                continue
            if relative and relative not in targets:
                targets.append(relative)
    return targets


def _write_params(record: Mapping[str, Any]) -> list[str]:
    writes = record.get("writes") if isinstance(record, Mapping) else None
    params = writes.get("params") if isinstance(writes, Mapping) else None
    return list(params) if isinstance(params, (list, tuple)) else []


def _fingerprint(path: Path) -> dict[str, Any] | None:
    """普通文件的轻量指纹；不存在/目录/特殊文件返回 None。"""
    try:
        info = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    signature: dict[str, Any] = {"size": info.st_size, "mtime_ns": info.st_mtime_ns}
    if info.st_size <= MAX_HASH_BYTES:
        try:
            signature["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except OSError:
            signature["sha256"] = ""
    return signature


def observe_targets(workspace: Any, targets: list[str]) -> dict[str, Any]:
    """观察声明目标当前状态（相对路径 -> 指纹或 None）。"""
    out: dict[str, Any] = {}
    for relative in targets:
        try:
            target = resolve_path(workspace, relative, allow_outside=False)
        except (PermissionError, ValueError, OSError):
            out[relative] = None
            continue
        out[relative] = _fingerprint(target)
    return out


def prepare_writes(record: Mapping[str, Any], args: Any, workspace: Any,
                   conv: str = "", *, trial: bool = False) -> dict[str, Any]:
    """执行前准备：解析目标、记录前态、按声明建立保存点。"""
    params = _write_params(record)
    state: dict[str, Any] = {
        "declared": bool(params),
        "targets": [],
        "before": {},
        "snapshot": None,
        "error": "",
    }
    if not params or not isinstance(args, Mapping):
        return state
    targets = declared_write_targets(record, args, workspace)
    state["targets"] = targets
    state["before"] = observe_targets(workspace, targets)
    if not snapshot_requested(record):
        return state
    if trial:
        state["snapshot"] = {"requested": True, "status": "skipped_trial"}
        return state
    if not targets:
        state["snapshot"] = {"requested": True, "status": "no_targets"}
        return state
    conv_id = str(conv or "").strip()
    if not conv_id:
        if any(value is not None for value in state["before"].values()):
            state["error"] = "请求调用前快照，但缺少会话 id，已拒绝执行"
            state["snapshot"] = {"requested": True, "status": "failed",
                                 "error": "缺少会话 id"}
        else:
            state["snapshot"] = {"requested": True, "status": "no_existing_files"}
        return state
    try:
        from core import checkpoints
        snap = checkpoints.snapshot_paths(
            str(record.get("name") or ""), workspace, targets,
            dict(args), conv=conv_id)
    except Exception as exc:  # noqa: BLE001 - 快照异常一律 fail closed
        snap = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if isinstance(snap, Mapping) and snap.get("ok") is False:
        message = str(snap.get("error") or "快照失败")
        state["error"] = f"调用前快照失败，已拒绝执行：{message}"
        state["snapshot"] = {"requested": True, "status": "failed", "error": message}
    elif isinstance(snap, Mapping):
        state["snapshot"] = {
            "requested": True,
            "status": "created",
            "id": str(snap.get("id") or ""),
            "files": [str(item) for item in (snap.get("files") or [])],
            "bytes": int(snap.get("bytes") or 0),
            "skipped": list(snap.get("skipped") or []),
        }
    else:
        state["snapshot"] = {
            "requested": True,
            "status": "not_created",
            "reason": "没有可备份的已存在普通文件（新建/目录/越界/超过单文件上限都会跳过）",
        }
    return state


def finish_writes(state: Mapping[str, Any], workspace: Any,
                  ok: bool) -> tuple[bool | None, list[str]]:
    """执行后收尾：返回 (changed, artifacts)。无法观察时 changed 为 None。"""
    targets = [str(item) for item in (state.get("targets") or [])]
    if not state.get("declared") or not targets:
        return None, []
    if not ok:
        return False, []
    before = state.get("before") if isinstance(state.get("before"), Mapping) else {}
    after = observe_targets(workspace, targets)
    changed = False
    artifacts: list[str] = []
    for relative in targets:
        if before.get(relative) == after.get(relative):
            continue
        changed = True
        if after.get(relative) is not None:
            artifacts.append(relative)
    return changed, artifacts


__all__ = [
    "MAX_HASH_BYTES", "declared_write_targets", "finish_writes", "observe_targets",
    "prepare_writes", "snapshot_requested",
]
