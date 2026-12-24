# -*- coding: utf-8 -*-
"""检查点 / 撤销（checkpoint / undo）——写操作前的自动快照与恢复（2026-12-23 新工具批次 A 节）。

- 自动快照不占模型调用：lead 在 ctl.exec_tool 批准后、执行前调用 snapshot_before(tool, args,
  workspace, level, conv)。只快照工作区内**已存在**的普通文件；新建文件不备份，undo 也不删除它。
- 存储 panelpaths.DATA_DIR / "checkpoints" / <id> / {manifest.json, files/<sha256>}；DATA_DIR 动态读取。
- 保留：每会话 20 份 / 整个目录 ≤128MB / 超过 14 天清理 / 单文件 >16MB 跳过（都不阻断原工具）。
- 快照失败绝不抛给调用方（返回 None 或 {"ok": False, ...}）；恢复时 manifest 路径重新校验，
  拒绝绝对路径 / .. / 盘符 / 越界，且只认本会话本工作区。

公开 API：snapshot_before(tool, args, workspace, level="write", conv="") -> dict|None；
list_checkpoints(workspace, conv, limit=10) -> list[dict]；undo(workspace, conv, checkpoint_id="latest")
-> dict；prune(now=None) -> dict；checkpoints_dir() -> Path。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import stat
import threading
import time
from pathlib import Path

from core import panelpaths
from core.paths import inside, resolve_path
from core.sandbox.contract import SANDBOX_TMP_PREFIX

__all__ = ["MAX_AGE_SECONDS", "MAX_FILE_BYTES", "MAX_PER_CONV", "MAX_TOTAL_BYTES",
           "SNAPSHOT_TOOLS", "VERSION", "checkpoints_dir", "list_checkpoints", "prune",
           "snapshot_before", "undo"]

VERSION = 1
MAX_PER_CONV = 20                      # 每会话最多保留的快照份数
MAX_TOTAL_BYTES = 128 * 1024 * 1024    # 整个 checkpoints 目录的字节上限
MAX_AGE_SECONDS = 14 * 24 * 60 * 60    # 超过 14 天的快照清理掉
MAX_FILE_BYTES = 16 * 1024 * 1024      # 单文件 >16MB 跳过快照
DEFAULT_LIMIT, MIN_LIMIT, MAX_LIMIT = 10, 1, 20
_STALE_STAGING_SECONDS = 60 * 60

# 需要自动快照的工具 -> 参数里「可能被改/删/移动的已存在文件」（write_file append 共用 path）
SNAPSHOT_TARGETS: dict[str, tuple[str, ...]] = {
    "write_file": ("path",), "edit_file": ("path",), "apply_patch": ("path",),
    "delete_file": ("path",), "move_file": ("path", "destination"), "download_file": ("dest_path",),
}
SNAPSHOT_TOOLS = tuple(SNAPSHOT_TARGETS)

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_WIN_ABS_RE = re.compile(r"^[A-Za-z]:")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_LOCK = threading.RLock()
# 同一毫秒内连续快照时保证 created_at 严格递增（否则 latest/列表按随机 id 破平局会选错）。
_LAST_CREATED_AT = 0.0


# ---- 路径 / 会话辅助 ----
def checkpoints_dir() -> Path:
    """快照根目录：动态读 panelpaths.DATA_DIR / "checkpoints"。"""
    return Path(panelpaths.DATA_DIR) / "checkpoints"


def _norm_workspace(workspace) -> str:
    """写进 manifest 的工作区：尽量规范化成绝对真实路径。"""
    raw = str(workspace or "").strip()
    if not raw:
        return ""
    try:
        return str(Path(raw).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return raw


def _workspace_key(workspace) -> str:
    """比较工作区是否同一处：真实路径 + normcase（Windows 大小写/斜杠不敏感）。"""
    text = _norm_workspace(workspace)
    if not text:
        return ""
    try:
        text = os.path.realpath(text)
    except (OSError, ValueError):
        pass
    return os.path.normcase(os.path.normpath(text))


def _safe_relative(rel) -> str | None:
    """把 manifest 里的 path 校验成安全的工作区相对 POSIX 路径；不安全返回 None。

    拒绝非字符串 / 空 / 控制字符 / 超长 / 绝对路径（``/`` ``\\`` 开头或盘符）/ 任何 ``..``
    段；Windows 下再拒绝 ``:``（防 NTFS 备用数据流、盘符相对路径）。反斜杠按分隔符处理。
    """
    if not isinstance(rel, str) or not rel or len(rel) > 1024:
        return None
    if any(ch in rel for ch in ("\x00", "\n", "\r")):
        return None
    if rel.startswith(("/", "\\")) or _WIN_ABS_RE.match(rel):
        return None
    parts = [part for part in re.split(r"[\\/]+", rel) if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    if os.name == "nt" and any(":" in part for part in parts):
        return None
    return "/".join(parts)


def _restore_target(workspace: str, rel: str) -> Path | None:
    """manifest 里的安全相对路径 -> 工作区内真实目标（符号链接逃逸直接拒绝）。"""
    try:
        root = Path(workspace).expanduser()
        real_root = root.resolve()
        real_target = root.joinpath(*rel.split("/")).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if real_target == real_root or not inside(real_root, real_target):
        return None
    return real_target


def _relative_posix(target: Path, root: Path) -> str | None:
    """target 相对 root 的 POSIX 相对路径；不在 root 内 / 是 root 本身时返回 None。"""
    try:
        rel = os.path.relpath(os.path.abspath(str(target)), os.path.abspath(str(root)))
    except (OSError, ValueError):
        return None
    if not rel or rel == "." or os.path.isabs(rel):
        return None
    parts = Path(rel).parts
    if not parts or parts[0] == "..":
        return None
    return "/".join(parts)


# ---- 快照目标收集与读取 ----
def _snapshot_candidates(tool: str, args: dict, workspace: str):
    """挑出本次工具调用会动到的、工作区内已存在的普通文件 -> [(rel, target, stat)]。"""
    keys = SNAPSHOT_TARGETS.get(tool)
    if not keys or not isinstance(args, dict):
        return []
    root = Path(workspace).expanduser()
    real_root = Path(_norm_workspace(workspace))
    out, seen = [], set()
    for key in keys:
        raw = args.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            target = resolve_path(workspace, raw, allow_outside=True)
            real_target = target.resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if not inside(real_root, real_target):  # full 权限写工作区外：跳过、不报错
            continue
        rel = _relative_posix(target, root)
        if rel is None or any(part.startswith(SANDBOX_TMP_PREFIX) for part in rel.split("/")):
            continue
        try:
            st = target.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):  # 目录 / 空目录 / 特殊文件都跳过
            continue
        dedupe = os.path.normcase(str(real_target))
        if dedupe not in seen:
            seen.add(dedupe)
            out.append((rel, target, st))
    return out


def _read_target(rel: str, target: Path, st: os.stat_result):
    """读一个候选文件 -> (entry, data, reason)；entry 为 None 时 reason 说明跳过原因。"""
    if st.st_size > MAX_FILE_BYTES:
        return None, None, "oversize"
    try:
        data = target.read_bytes()
    except OSError as exc:
        return None, None, f"read_error: {type(exc).__name__}: {exc}"
    if len(data) > MAX_FILE_BYTES:
        return None, None, "oversize"
    entry = {"path": rel, "existed": True, "sha256": hashlib.sha256(data).hexdigest(),
             "size": len(data), "mode": stat.S_IMODE(st.st_mode)}
    return entry, data, ""


# ---- 存储读写 ----
def _new_checkpoint_id(created_at=None) -> str:
    ts = time.time() if created_at is None else float(created_at)
    return f"cp-{time.strftime('%Y%m%d-%H%M%S', time.localtime(ts))}-{secrets.token_hex(2)}"


def _write_json(path: Path, payload: dict) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(3)}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _write_snapshot(workspace: str, conv: str, tool: str, pairs: list, created_at: float) -> dict:
    """把已读好的 [(entry, data)] 落盘成一个快照目录（先写临时目录再原子改名）。"""
    root = checkpoints_dir()
    root.mkdir(parents=True, exist_ok=True)
    final = stage = None
    for _ in range(32):
        cp_id = _new_checkpoint_id(created_at)
        final = root / cp_id
        stage = root / f".tmp-{cp_id}-{secrets.token_hex(3)}"
        if not final.exists() and not stage.exists():
            break
    else:
        raise OSError("无法生成唯一的检查点 id")
    try:
        files_dir = stage / "files"
        files_dir.mkdir(parents=True)
        for entry, data in pairs:
            blob = files_dir / entry["sha256"]
            if not blob.exists():
                blob.write_bytes(data)
        manifest = {"v": VERSION, "id": cp_id, "conv": conv,
                    "workspace": _norm_workspace(workspace), "tool": tool,
                    "created_at": round(float(created_at), 3),
                    "files": [dict(entry) for entry, _data in pairs]}
        _write_json(stage / "manifest.json", manifest)
        os.replace(stage, final)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return manifest


def _load_manifest(directory: Path) -> dict | None:
    """读 manifest 并做最小结构校验；坏文件返回 None（视为不存在，不抛）。"""
    try:
        data = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    conv, ws, files, created = data.get("conv"), data.get("workspace"), data.get("files"), data.get("created_at")
    if not isinstance(conv, str) or not conv.strip() or not isinstance(ws, str) or not ws.strip():
        return None
    if not isinstance(files, list) or isinstance(created, bool) or not isinstance(created, (int, float)):
        return None
    try:
        created_f = float(created)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(created_f) or created_f <= 0:
        return None
    return data


def _dir_bytes(directory: Path) -> int:
    """快照目录里 files/ 下实际占用的字节数（不计软链）。"""
    total = 0
    files_dir = directory / "files"
    try:
        if files_dir.is_symlink() or not files_dir.is_dir():
            return 0
        for item in files_dir.iterdir():
            try:
                if not item.is_symlink() and item.is_file():
                    total += item.stat().st_size
            except OSError:
                continue
    except OSError:
        return total
    return total


def _remove_dir(directory: Path) -> bool:
    shutil.rmtree(directory, ignore_errors=True)
    return not directory.exists()


def _snapshot_dirs(root: Path) -> list[Path]:
    """checkpoints 根下的快照目录（忽略临时目录 / 软链 / 非目录）。"""
    try:
        entries = list(root.iterdir())
        return [e for e in entries if not e.name.startswith(".") and not e.is_symlink() and e.is_dir()]
    except OSError:
        return []


def _snapshot_meta(directory: Path, manifest: dict) -> dict:
    return {"dir": directory, "id": directory.name, "conv": manifest["conv"],
            "workspace": manifest["workspace"],
            "tool": manifest.get("tool") if isinstance(manifest.get("tool"), str) else "",
            "created_at": float(manifest["created_at"]), "bytes": _dir_bytes(directory)}


def _sort_key(snap: dict):
    return (snap["created_at"], snap["id"])


def _matches(manifest: dict, conv: str, ws_key: str) -> bool:
    return manifest["conv"] == conv and _workspace_key(manifest["workspace"]) == ws_key


# ---- 保留策略 ----
def _prune_locked(now=None) -> dict:
    """按「14 天 / 每会话 20 份 / 总大小 128MB」清理；调用方必须已持有 _LOCK。"""
    root = checkpoints_dir()
    removed: list[str] = []
    ts = time.time() if now is None else float(now)
    if not root.is_dir():
        return {"ok": True, "removed": removed, "kept": [], "count": 0, "bytes": 0}
    snaps = []
    for directory in _snapshot_dirs(root):
        manifest = _load_manifest(directory)
        if manifest is not None:
            snaps.append(_snapshot_meta(directory, manifest))
    snaps.sort(key=_sort_key, reverse=True)  # 新 -> 旧

    alive = []  # 1) 过期（严格超过 14 天）
    for snap in snaps:
        if ts - snap["created_at"] > MAX_AGE_SECONDS:
            if _remove_dir(snap["dir"]):
                removed.append(snap["id"])
        else:
            alive.append(snap)

    by_conv: dict[str, list[dict]] = {}  # 2) 每会话最多 MAX_PER_CONV 份（保留最新）
    for snap in alive:
        by_conv.setdefault(snap["conv"], []).append(snap)
    kept: list[dict] = []
    for items in by_conv.values():
        kept.extend(items[:MAX_PER_CONV])
        for snap in items[MAX_PER_CONV:]:
            if _remove_dir(snap["dir"]):
                removed.append(snap["id"])

    kept.sort(key=_sort_key, reverse=True)  # 3) 总大小 ≤ MAX_TOTAL_BYTES：保留最新、从最旧删
    total = sum(snap["bytes"] for snap in kept)
    survivors = []
    for snap in reversed(kept):
        if total > MAX_TOTAL_BYTES:
            if _remove_dir(snap["dir"]):
                removed.append(snap["id"])
                total -= snap["bytes"]
        else:
            survivors.append(snap)
    survivors.reverse()
    return {"ok": True, "removed": removed, "kept": [s["id"] for s in survivors],
            "count": len(survivors), "bytes": total}


def prune(now=None) -> dict:
    """清理过期 / 超量 / 超总大小的快照；返回 {ok, removed, kept, count, bytes}，不抛。"""
    try:
        ts = time.time() if now is None else float(now)
        with _LOCK:
            root = checkpoints_dir()
            stale: list[str] = []
            try:
                entries = list(root.iterdir()) if root.is_dir() else []
            except OSError:
                entries = []
            for entry in entries:  # 崩溃残留的 .tmp-* 超过 1 小时清掉
                if not entry.name.startswith(".tmp-"):
                    continue
                try:
                    if not entry.is_symlink() and entry.is_dir() and ts - entry.stat().st_mtime > _STALE_STAGING_SECONDS:
                        if _remove_dir(entry):
                            stale.append(entry.name)
                except OSError:
                    continue
            result = _prune_locked(ts)
            result["removed"] = stale + list(result.get("removed") or [])
            return result
    except Exception as exc:  # noqa: BLE001 - 清理失败不能把工具/快照搞崩
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "removed": [], "kept": [], "count": 0, "bytes": 0}


# ---- 自动快照入口（lead 在 ctl.exec_tool 批准后、执行前调用） ----
def snapshot_before(tool, args, workspace, level="write", conv="") -> dict | None:
    """写操作前自动快照；返回快照信息 dict、``None``（没有可备份文件）或 ``{"ok": False}``。

    只处理 write_file / edit_file / apply_patch / delete_file / move_file，只备份工作区内
    **已存在**的普通文件（单文件 >16MB 跳过）；新建 / 目录 / 空目录 / 越界 / 无会话 id 返回
    None；任何异常内部吞掉，只返回 ``{"ok": False, "error": ...}``，**绝不抛**。
    """
    global _LAST_CREATED_AT
    tool_name = str(tool or "").strip()
    try:
        conv_id = str(conv or "").strip()
        workspace_text = str(workspace or "").strip()
        if not conv_id or not workspace_text or tool_name not in SNAPSHOT_TARGETS or not isinstance(args, dict):
            return None
        if tool_name == "download_file" and args.get("overwrite") is not True:
            return None
        candidates = _snapshot_candidates(tool_name, args, workspace_text)
        if not candidates:
            return None
        pairs, skipped = [], []
        for rel, target, st in candidates:
            entry, data, reason = _read_target(rel, target, st)
            if entry is None or data is None:
                skipped.append({"path": rel, "reason": reason})
            else:
                pairs.append((entry, data))
        if not pairs:
            # 全部只是「超过 16MB 跳过」属于正常跳过；读盘失败才算快照失败。
            if any(item["reason"] != "oversize" for item in skipped):
                return {"ok": False, "tool": tool_name, "error": "快照读取失败", "skipped": skipped}
            return None
        total = sum(entry["size"] for entry, _data in pairs)
        if total > MAX_TOTAL_BYTES:
            return {"ok": False, "tool": tool_name, "skipped": skipped,
                    "error": f"本次快照 {total} 字节超过总上限 {MAX_TOTAL_BYTES} 字节，已跳过"}
        with _LOCK:
            # 先按 manifest 毫秒精度四舍五入再比较（.0009/.0014 都 round 成 .001 也必须递增）。
            created = round(time.time(), 3)
            if created <= _LAST_CREATED_AT:
                created = round(_LAST_CREATED_AT + 0.001, 3)
            _LAST_CREATED_AT = created
            manifest = _write_snapshot(workspace_text, conv_id, tool_name, pairs, created)
            try:
                pruned = list(_prune_locked().get("removed") or [])
            except Exception:  # noqa: BLE001 - 清理失败只影响占用，不算快照失败
                pruned = []
        return {"ok": True, "id": manifest["id"], "tool": tool_name, "conv": conv_id,
                "created_at": manifest["created_at"], "bytes": total, "skipped": skipped,
                "files": [e["path"] for e, _d in pairs], "pruned": pruned}
    except Exception as exc:  # noqa: BLE001 - 快照失败绝不能影响原工具
        return {"ok": False, "tool": tool_name, "error": f"{type(exc).__name__}: {exc}"}


# ---- 查询 / 恢复 ----
def list_checkpoints(workspace, conv, limit=DEFAULT_LIMIT) -> list[dict]:
    """列出本会话本工作区的快照（新→旧）。limit=None 不截断，否则夹到 1..20。"""
    conv_id = str(conv or "").strip()
    ws_key = _workspace_key(workspace)
    if not conv_id or not ws_key:
        return []
    root = checkpoints_dir()
    items: list[dict] = []
    try:
        if not root.is_dir():
            return []
        with _LOCK:
            for directory in _snapshot_dirs(root):
                manifest = _load_manifest(directory)
                if manifest is None or not _matches(manifest, conv_id, ws_key):
                    continue
                files = []
                for item in manifest.get("files") or []:
                    if not isinstance(item, dict):
                        continue
                    rel, size = item.get("path"), item.get("size")
                    ok_size = isinstance(size, int) and not isinstance(size, bool) and size >= 0
                    files.append({"path": rel if isinstance(rel, str) else str(rel),
                                  "size": size if ok_size else 0})
                items.append({"id": directory.name, "conv": conv_id, "workspace": manifest["workspace"],
                              "tool": manifest.get("tool") if isinstance(manifest.get("tool"), str) else "",
                              "created_at": float(manifest["created_at"]), "files": files,
                              "bytes": sum(f["size"] for f in files)})
    except OSError:
        return []
    items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    if limit is not None:
        try:
            value = int(limit)
        except (TypeError, ValueError):
            value = DEFAULT_LIMIT
        items = items[:max(MIN_LIMIT, min(MAX_LIMIT, value))]
    return items


def _atomic_write(target: Path, data: bytes, mode=None) -> None:
    """同目录临时文件 + os.replace；恢复原文件权限（失败忽略）。"""
    tmp = target.parent / f".undo-{secrets.token_hex(6)}.tmp"
    try:
        tmp.write_bytes(data)
        if os.name == "nt" and target.exists() and not target.is_symlink():
            # Windows 上目标只读时 os.replace 会失败：先去掉只读位（随后按 mode 还原）。
            with contextlib.suppress(OSError):
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    if isinstance(mode, int) and not isinstance(mode, bool) and 0 <= mode <= 0o777:
        with contextlib.suppress(OSError):
            os.chmod(target, mode)


def undo(workspace, conv, checkpoint_id="latest") -> dict:
    """把快照里的文件内容恢复回工作区（只认本会话本工作区；不删除新建文件）；不抛。"""
    try:
        return _undo_impl(workspace, conv, checkpoint_id)
    except Exception as exc:  # noqa: BLE001 - handler 兜底，不让异常穿透
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "restored": [], "warnings": []}


def _undo_impl(workspace, conv, checkpoint_id) -> dict:
    conv_id = str(conv or "").strip()
    ws_text = str(workspace or "").strip()
    if not conv_id:
        return {"ok": False, "error": "缺少会话标识（_conv）", "hint": "该工具只能通过面板会话调用：请让操作者在聊天里重试"}
    if not ws_text:
        return {"ok": False, "error": "缺少工作区", "hint": "请先在聊天顶栏选择工作区"}
    ws_key = _workspace_key(ws_text)
    want = str(checkpoint_id or "").strip() or "latest"
    root = checkpoints_dir()
    with _LOCK:
        cp_id = want
        if want == "latest":
            candidates = []
            for entry in _snapshot_dirs(root):
                manifest = _load_manifest(entry)
                if manifest is not None and _matches(manifest, conv_id, ws_key):
                    candidates.append(_snapshot_meta(entry, manifest))
            if not candidates:
                return {"ok": False, "error": "当前会话在这个工作区还没有可恢复的检查点",
                        "hint": "修改/删除已有文件前会自动建立快照；可用 list_checkpoints 查看"}
            candidates.sort(key=_sort_key, reverse=True)
            cp_id = candidates[0]["id"]
        elif not _ID_RE.fullmatch(want) or want in (".", ".."):
            return {"ok": False, "error": f"检查点 id 不合法：{want[:160]}",
                    "hint": "用 list_checkpoints 查看当前会话/工作区可用的检查点 id"}
        directory = root / cp_id
        manifest = None
        try:
            if directory.is_dir() and not directory.is_symlink():
                manifest = _load_manifest(directory)
        except OSError:
            manifest = None
        if manifest is None or not _matches(manifest, conv_id, ws_key):
            # 不区分「不存在」与「不属于你」，避免泄露别的会话的快照存在。
            return {"ok": False, "error": "检查点不存在，或不属于当前会话/当前工作区",
                    "hint": "用 list_checkpoints 查看当前会话/工作区可用的检查点 id"}
        files = manifest.get("files") or []
        if not files:
            return {"ok": False, "error": f"检查点 {cp_id} 里没有文件记录",
                    "hint": "换一个 list_checkpoints 列出的检查点，或让工具重新修改文件生成快照"}

        # 1) 先把所有要恢复的 blob 读进内存并校验（后面写盘失败也能继续处理其它文件）。
        plan, warnings = [], []
        for item in files:
            if not isinstance(item, dict):
                warnings.append("清单里有一项格式不对，已跳过")
                continue
            cleaned = _safe_relative(item.get("path"))
            if cleaned is None:
                warnings.append(f"跳过 {str(item.get('path'))[:160]}：恢复路径不在工作区内（可能是绝对路径或含 ..）")
                continue
            real = _restore_target(ws_text, cleaned)
            if real is None:
                warnings.append(f"跳过 {cleaned}：恢复路径越出工作区或无法解析")
                continue
            digest = str(item.get("sha256") or "").strip().lower()
            if not _SHA_RE.fullmatch(digest):
                warnings.append(f"跳过 {cleaned}：清单里的 sha256 不合法")
                continue
            blob = directory / "files" / digest
            try:
                if blob.is_symlink() or not blob.is_file():
                    warnings.append(f"跳过 {cleaned}：快照内容文件缺失")
                    continue
                data = blob.read_bytes()
            except OSError as exc:
                warnings.append(f"跳过 {cleaned}：读取快照失败（{type(exc).__name__}）")
                continue
            if hashlib.sha256(data).hexdigest() != digest:
                warnings.append(f"跳过 {cleaned}：快照内容校验失败（可能已损坏）")
                continue
            try:
                if real.is_dir():
                    warnings.append(f"跳过 {cleaned}：目标当前是目录")
                    continue
            except OSError:
                pass
            plan.append((cleaned, real, data, item.get("mode")))

        # 2) 写回。只动 plan 里的文件；新建 / 未记录的文件一律不碰。
        restored = []
        for cleaned, real, data, mode in plan:
            try:
                real.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write(real, data, mode)
            except OSError as exc:
                warnings.append(f"跳过 {cleaned}：写入失败（{type(exc).__name__}: {exc}）")
                continue
            restored.append({"path": cleaned, "size": len(data)})

        result = {"ok": bool(restored), "id": cp_id,
                  "tool": manifest.get("tool") if isinstance(manifest.get("tool"), str) else "",
                  "created_at": float(manifest["created_at"]),
                  "restored": restored, "warnings": warnings}
        if not restored:
            result["error"] = "没有文件被恢复（所有条目都被跳过，或快照为空）"
            result["hint"] = "检查 manifest/快照文件是否被改动、工作区是否可写；未改动的文件保持原样"
        return result
