# -*- coding: utf-8 -*-
"""工具结果信封的统一填充规则（changed / effect_hash / meta）。

只做辅助计算，不执行工具、不改 output 文本：
- 只读/不改变状态的调用 -> changed=False；
- 带文件目标的写调用 -> 对比执行前后目标指纹得到 changed，effect_hash 取写后状态；
- 其它写调用 -> 优先采用 handler 自报；没有可靠证据时 changed=None（不虚报），
  少量可验证的 action/输出（git 提交、待办更新、恢复快照等）由文本结果派生；
- 失败结果 -> changed=False、meta.status=error；若前后状态确有差异，另记
  meta.observed_change=True，不把失败伪装成成功。

目标指纹：文件用 size/mtime_ns，≤1MB 的普通文件附带内容 SHA256 前缀；目录用
最多 500 项的条目摘要。目标解析失败或没有工作区时不推断 changed。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

from core import tool_metadata

HASH_LEN = 16
HASH_FILE_MAX_BYTES = 1_048_576
MAX_DIR_ENTRIES = 500


def digest_text(text):
    """稳定短哈希（UTF-8，16 位十六进制）。"""
    return hashlib.sha256(str(text or "").encode("utf-8", "replace")).hexdigest()[:HASH_LEN]


def _resolve_target(workspace, raw):
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        path = Path(text).expanduser()
        if not path.is_absolute():
            if not str(workspace or "").strip():
                return None
            path = Path(workspace) / path
        return Path(os.path.abspath(str(path)))
    except (OSError, RuntimeError, ValueError):
        return None


def _fingerprint(path):
    try:
        stat = path.lstat()
    except OSError:
        return {"exists": False, "path": str(path)}
    if path.is_symlink():
        return {"exists": True, "path": str(path), "kind": "symlink", "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns}
    if path.is_dir():
        rows = []
        try:
            items = sorted(path.iterdir(), key=lambda item: item.name)
            for child in items[:MAX_DIR_ENTRIES]:
                try:
                    child_stat = child.lstat()
                    kind = "d" if child.is_dir() else ("l" if child.is_symlink() else "f")
                    rows.append([child.name, kind, child_stat.st_size, child_stat.st_mtime_ns])
                except OSError:
                    rows.append([child.name, "?", 0, 0])
        except OSError:
            items, rows = [], []
        blob = json.dumps(rows, ensure_ascii=True, separators=(",", ":"))
        return {"exists": True, "path": str(path), "kind": "dir", "entries": len(items),
                "sampled": len(rows),
                "digest": digest_text(blob)}
    if path.is_file():
        sig = {"exists": True, "path": str(path), "kind": "file", "size": stat.st_size,
               "mtime_ns": stat.st_mtime_ns}
        if stat.st_size <= HASH_FILE_MAX_BYTES:
            try:
                sig["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()[:HASH_LEN]
            except OSError:
                pass
        return sig
    return {"exists": True, "path": str(path), "kind": "other", "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns}


def _observe(name, args, workspace):
    specs = tool_metadata.effect_paths(name, args)
    if not specs:
        return None
    out = {}
    for label, raw in specs:
        path = _resolve_target(workspace, raw)
        if path is not None:
            out[label] = _fingerprint(path)
    return out or None


def capture(name, args, workspace):
    """执行前捕获文件目标指纹；只读调用/没有目标返回 None。"""
    if not tool_metadata.mutates_call(name, args):
        return None
    return _observe(name, args, workspace)


def _capture_after(name, args, workspace, before):
    if before is None:
        return None
    return _observe(name, args, workspace)


def _output_text(result):
    if isinstance(result, Mapping):
        value = result.get("output")
        return value if isinstance(value, str) else ""
    return str(result or "")


def _derive_changed(name, args, result):
    """少数可从成功结果文本/参数明确判断的写调用；无法判断返回 None。"""
    text = _output_text(result)
    action = str(args.get("action") or "").strip().lower() if isinstance(args, Mapping) else ""
    if name in ("git_commit", "git_clone", "run_in_background"):
        return True
    if name == "git_branch":
        return True   # list 已在 mutates_call 里判为只读
    if name == "stop_background":
        if "停止请求已发出" in text:
            return True
        match = re.search(r"^status:\s*([A-Za-z_]+)", text, re.MULTILINE)
        if match:
            return match.group(1) == "cancelled"
        return None
    if name == "clipboard":
        return True   # read/get 已在 mutates_call 里判为只读
    if name == "schedule":
        if action in ("add", "remove"):
            return True
        if action in ("pause", "resume"):
            if "本来" in text:
                return False
            if "已暂停" in text or "已恢复" in text:
                return True
        return None
    if name == "todo_write":
        if action != "set":
            return False
        if "清单未变化" in text:
            return False
        if "已更新" in text:
            return True
        return None
    if name == "undo":
        match = re.search(r"恢复\s*(\d+)\s*个文件", text)
        return int(match.group(1)) > 0 if match else None
    return None


def changed_for(name, args, ok, result, before, after):
    """返回 (changed, 来源)。ok=False 时一律 False；其余不虚报。"""
    if not ok:
        return False, "failed"
    reported = result.get("changed") if isinstance(result, Mapping) else None
    if isinstance(reported, bool):
        return reported, "reported"
    if not tool_metadata.mutates_call(name, args):
        return False, "read_only"
    if before is not None and after is not None:
        return before != after, "observed"
    derived = _derive_changed(name, args, result)
    if derived is not None:
        return derived, "derived"
    return None, "unknown"


def _effect_digest(name, changed, after, text, result):
    if after:
        payload = {"tool": name, "changed": changed, "targets": after}
        blob = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        return digest_text(blob)
    if text:
        return digest_text(text)
    if isinstance(result, Mapping):
        small = {key: result.get(key) for key in ("ok", "tool", "images") if key in result}
        return digest_text(json.dumps(small, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
    return digest_text("")


def finalize(result, *, name, meta_name, args, workspace, before, elapsed_ms, kind,
             truncated=False):
    """就地补全结果字典的信封字段并返回同一个 dict（保持旧字段与 output 文本）。"""
    ok = result.get("ok") is True
    text = _output_text(result)
    after = _capture_after(meta_name, args, workspace, before)
    observed = (before is not None and after is not None and before != after)
    if ok:
        changed, source = changed_for(meta_name, args, True, result, before, after)
        result["changed"] = changed
        if not str(result.get("effect_hash") or ""):
            result["effect_hash"] = _effect_digest(meta_name, changed, after, text, result)
        status = "ok"
    else:
        source = "failed"
        result["changed"] = False
        if not str(result.get("effect_hash") or ""):
            error_text = str(result.get("error") or "") + "\n" + str(result.get("hint") or "")
            result["effect_hash"] = digest_text(error_text)
        status = "error"
    handler_meta = result.get("meta") if isinstance(result.get("meta"), Mapping) else {}
    meta = dict(handler_meta)
    meta.setdefault("tool", name)
    meta.setdefault("kind", kind or "other")
    meta["status"] = status
    meta["elapsed_ms"] = max(0, int(elapsed_ms or 0))
    meta["truncated"] = bool(truncated)
    meta["changed_source"] = source
    if meta_name != name:
        meta.setdefault("canonical_tool", meta_name)
    if not ok and observed:
        meta["observed_change"] = True
    result["meta"] = meta
    return result


def render_meta(name, ok, truncated, changed, *, archive_ref="", meta=None):
    """Executor 渲染层汇总 meta：保留工具/信封字段，并写入最终截断/归档状态。"""
    out = dict(meta or {})
    out.setdefault("tool", name)
    out.setdefault("status", "ok" if ok else "error")
    out["truncated"] = bool(truncated)
    if archive_ref:
        out["archive_ref"] = archive_ref
    if "changed_source" not in out:
        if not ok:
            out["changed_source"] = "failed"
        elif isinstance(changed, bool):
            out["changed_source"] = "reported"
        else:
            out["changed_source"] = "default"
    return out


def read_only_meta(name):
    return {"tool": name, "status": "ok", "truncated": False,
            "changed_source": "read_only"}


def pending_meta(name, kind):
    return {"tool": name, "status": "pending", "pending_kind": kind,
            "truncated": False, "changed_source": "not_executed"}


__all__ = ["HASH_FILE_MAX_BYTES", "capture", "changed_for", "digest_text", "finalize",
           "read_only_meta", "render_meta", "pending_meta"]
