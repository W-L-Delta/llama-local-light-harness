# -*- coding: utf-8 -*-
"""checkpoints 的恢复实现（从 checkpoints.py 拆出以保持单文件 <600 行）。

对外公开入口仍是 ``core.checkpoints.undo``；本模块只持有还原路径校验与写回逻辑，
以及 ``_safe_relative`` 等测试会直接引用的辅助。所有存储目录/清理常量都经
``core.checkpoints`` 动态读取，保证测试对 panelpaths.DATA_DIR / 限制常量的 patch 生效。
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import stat
from pathlib import Path

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_WIN_ABS_RE = re.compile(r"^[A-Za-z]:")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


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
    from core.paths import inside

    try:
        root = Path(workspace).expanduser()
        real_root = root.resolve()
        real_target = root.joinpath(*rel.split("/")).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if real_target == real_root or not inside(real_root, real_target):
        return None
    return real_target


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


def _undo_impl(workspace, conv, checkpoint_id) -> dict:
    from core import checkpoints as cp

    conv_id = str(conv or "").strip()
    ws_text = str(workspace or "").strip()
    if not conv_id:
        return {"ok": False, "error": "缺少会话标识（_conv）", "hint": "该工具只能通过面板会话调用：请让操作者在聊天里重试"}
    if not ws_text:
        return {"ok": False, "error": "缺少工作区", "hint": "请先在聊天顶栏选择工作区"}
    ws_key = cp._workspace_key(ws_text)
    want = str(checkpoint_id or "").strip() or "latest"
    root = cp.checkpoints_dir()
    with cp._LOCK:
        cp_id = want
        if want == "latest":
            candidates = []
            for entry in cp._snapshot_dirs(root):
                manifest = cp._load_manifest(entry)
                if manifest is not None and cp._matches(manifest, conv_id, ws_key):
                    candidates.append(cp._snapshot_meta(entry, manifest))
            if not candidates:
                return {"ok": False, "error": "当前会话在这个工作区还没有可恢复的检查点",
                        "hint": "修改/删除已有文件前会自动建立快照；可用 list_checkpoints 查看"}
            candidates.sort(key=cp._sort_key, reverse=True)
            cp_id = candidates[0]["id"]
        elif not _ID_RE.fullmatch(want) or want in (".", ".."):
            return {"ok": False, "error": f"检查点 id 不合法：{want[:160]}",
                    "hint": "用 list_checkpoints 查看当前会话/工作区可用的检查点 id"}
        directory = root / cp_id
        manifest = None
        try:
            if directory.is_dir() and not directory.is_symlink():
                manifest = cp._load_manifest(directory)
        except OSError:
            manifest = None
        if manifest is None or not cp._matches(manifest, conv_id, ws_key):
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


__all__ = ["_atomic_write", "_restore_target", "_safe_relative", "_undo_impl"]
