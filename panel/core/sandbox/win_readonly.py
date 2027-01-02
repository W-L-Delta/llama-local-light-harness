# -*- coding: utf-8 -*-
"""自定义工具只读档案的 Windows 资源：只读 AppContainer profile 与工作区外私有 TEMP。

工作区只授予 RX（不可写），Python 运行时/面板代码只读，私有临时目录位于工作区之外并
单独授予写权限，不授予任何网络能力。内存配额由调用方创建 Job Object 时设置。
profile 按工作区缓存、先写状态记录再授权，由 ``WindowsBackend.cleanup`` 统一回收。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping

from .contract import SANDBOX_TMP_PREFIX, SandboxError
from .win_profiles import (
    _PROFILE_PREFIX,
    _Profile,
    _grant,
    _python_dirs,
    _state_add_record,
)
from .win_cleanup import _cleanup_record, _failed_record, _summarize

_RO_PREFIX = _PROFILE_PREFIX + "RO"
_RO_PROFILES: dict[str, tuple[_Profile, dict[str, Any]]] = {}
_RO_LOCK = threading.Lock()


def _within(child: Any, root: Any) -> bool:
    try:
        c = os.path.normcase(os.path.realpath(str(child)))
        r = os.path.normcase(os.path.realpath(str(root)))
        return c == r or c.startswith(r + os.sep)
    except (OSError, ValueError):
        return False


def profile_name(workspace: str) -> str:
    key = os.path.normcase(os.path.abspath(workspace))
    return _RO_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _acl_targets(workspace: str) -> list[str]:
    from . import win_profiles as P
    panel = Path(P.PANEL_DIR)
    targets: list[str] = [workspace, *_python_dirs()]
    if panel.is_dir():
        targets.append(str(panel))
        core = panel / "core"
        if core.is_dir():
            targets.append(str(core))
        try:
            targets.extend(str(path) for path in sorted(panel.glob("*.py")))
        except OSError:
            pass
    return list(dict.fromkeys(item for item in targets if item))


def ensure_profile(workspace: str) -> _Profile:
    """取（或创建）工作区的只读 profile；任何授权失败都回收半成品并 fail-closed。"""
    from . import win_profiles as P
    ws = os.path.normcase(os.path.abspath(workspace))
    if not os.path.isdir(ws):
        raise SandboxError(f"只读档案工作区不存在：{workspace}")
    with _RO_LOCK:
        cached = _RO_PROFILES.get(ws)
        if cached is not None:
            return cached[0]
        name = profile_name(ws)
        sid = P._profile_sid(name)
        record = {
            "name": name, "sid": sid, "workspace": ws, "alias": "", "no_alias": True,
            "acl_targets": _acl_targets(ws),
        }
        prof = _Profile(name=name, sid=sid, workspace=ws, alias="")
        try:
            P._state_add_record(record, mark_created=True)
            P._grant(Path(ws), sid, "(OI)(CI)(RX)")
            for directory in _python_dirs():
                P._grant(Path(directory), sid, "(OI)(CI)(RX)")
            panel = Path(P.PANEL_DIR)
            if panel.is_dir():
                P._grant(panel, sid, "(RX)")
                core = panel / "core"
                if core.is_dir():
                    P._grant(core, sid, "(OI)(CI)(RX)")
                for py_file in sorted(panel.glob("*.py")):
                    P._grant(py_file, sid, "(RX)")
        except Exception:
            try:
                _cleanup_record(record, prune_state=True, delete_alias=False)
            except Exception:  # noqa: BLE001 - 半成品回收失败也不能掩盖原始错误
                pass
            raise
        _RO_PROFILES[ws] = (prof, record)
        return prof


def prepare_temp(workspace: str, profile: _Profile) -> str:
    """在工作区之外创建私有 TEMP 并只给该只读 profile 写权限。"""
    ws = os.path.abspath(workspace)
    try:
        tmp = tempfile.mkdtemp(prefix=SANDBOX_TMP_PREFIX)
    except OSError as exc:
        raise SandboxError(f"只读档案私有临时目录创建失败：{exc}") from exc
    if _within(tmp, ws):
        shutil.rmtree(tmp, ignore_errors=True)
        raise SandboxError(
            "只读档案私有临时目录必须位于工作区之外；当前 TEMP 落在工作区内，拒绝执行")
    try:
        _grant(Path(tmp), profile.sid, "(OI)(CI)M")
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        raise SandboxError(f"只读档案私有临时目录授权失败：{exc}") from exc
    return tmp


def cleanup_profiles() -> dict[str, Any]:
    """回收本进程缓存的只读 profile（幂等、best-effort、不抛异常）。"""
    try:
        with _RO_LOCK:
            items = list(_RO_PROFILES.values())
            _RO_PROFILES.clear()
            results: list[dict[str, Any]] = []
            for _profile, record in items:
                try:
                    results.append(_cleanup_record(
                        record, prune_state=True, delete_alias=False))
                except Exception as exc:  # noqa: BLE001
                    results.append(_failed_record(record, exc))
            return _summarize(results)
    except Exception as exc:  # noqa: BLE001
        out = _summarize([])
        out["errors"].append(f"只读档案清理失败：{type(exc).__name__}: {exc}")
        return out


__all__ = ["cleanup_profiles", "ensure_profile", "prepare_temp", "profile_name"]
