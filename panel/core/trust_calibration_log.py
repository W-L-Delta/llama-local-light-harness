# -*- coding: utf-8 -*-
"""信任校准的有上限本地日志：默认关闭，只落盘白名单特征/结果/版本。"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from core.trust_calibration import (
    LOG_ENV,
    LOG_MAX_ENV,
    MAX_LOG_ENTRIES,
    HARD_MAX_LOG_ENTRIES,
    _OFF_VALUES,
    _as_int,
    _clean_version,
    _finite_float,
    _round,
    _SAFE_FEATURE_KEYS,
    _SAFE_RESULT_KEYS,
)

_SAFE_TEXT_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,48}$")


def _safe_scalar(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        number = _finite_float(value)
        return _round(number, 4) if number is not None else None
    if isinstance(value, str):
        text = value.strip()
        return text if _SAFE_TEXT_RE.match(text) else ""
    return None


def _log_entry(features, result, version: str) -> dict:
    feature_info = features if isinstance(features, dict) else {}
    result_info = result if isinstance(result, dict) else {}
    safe_features = {}
    for key in _SAFE_FEATURE_KEYS:
        if key in feature_info:
            safe_features[key] = _safe_scalar(feature_info[key])
    safe_result = {}
    for key in _SAFE_RESULT_KEYS:
        if key in result_info:
            safe_result[key] = _safe_scalar(result_info[key])
    return {
        "version": _clean_version(version),
        "features": safe_features,
        "result": safe_result,
    }


class CalibrationLog:
    """显式、可关闭、有上限的本地校准日志。

    默认 ``enabled=False`` 且不写任何文件；只有显式启用并给路径才会落盘。
    每条记录只保留白名单内的特征/结果/版本标量，不含模型路径、工作区或密钥。
    """

    def __init__(self, path=None, enabled: bool = False,
                 max_entries: int = MAX_LOG_ENTRIES):
        self.path = Path(str(path)) if path else None
        self.enabled = bool(enabled)
        self.max_entries = max(
            1, min(HARD_MAX_LOG_ENTRIES,
                   _as_int(max_entries, MAX_LOG_ENTRIES) or MAX_LOG_ENTRIES))
        self._entries: list[dict] = []
        if self.enabled and self.path is not None:
            self._entries = self._read()

    def _read(self) -> list[dict]:
        if self.path is None:
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, UnicodeError):
            return []
        if isinstance(data, dict):
            data = data.get("entries")
        if not isinstance(data, list):
            return []
        out = []
        for entry in data:
            if isinstance(entry, dict):
                out.append(_log_entry(
                    entry.get("features") or {}, entry.get("result") or {},
                    str(entry.get("version") or "")))
        return out[-self.max_entries:]

    @property
    def entries(self) -> list[dict]:
        return list(self._entries)

    def record(self, features, result, version: str = "") -> bool:
        if not self.enabled:
            return False
        entry = _log_entry(features, result, version)
        self._entries.append(entry)
        if len(self._entries) > self.max_entries:
            self._entries = self._entries[-self.max_entries:]
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                text = json.dumps(self._entries, ensure_ascii=False,
                                  sort_keys=True, separators=(",", ":"))
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError:
                return False
        return True


def calibration_log_from_env(env=None):
    """按环境变量启用本地日志；未设置或关闭时返回 None。"""
    source = os.environ if env is None else env
    raw = str(source.get(LOG_ENV) or "").strip()
    if raw.lower() in _OFF_VALUES:
        return None
    max_entries = _as_int(source.get(LOG_MAX_ENV), MAX_LOG_ENTRIES)
    return CalibrationLog(path=raw, enabled=True, max_entries=max_entries)
