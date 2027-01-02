# -*- coding: utf-8 -*-
"""全局 LoRA 清单：TLH 管理的适配器副本 + manifest + 模型卡选择读取。

数据根与 ``panelpaths.DATA_DIR`` / ``modelsidecar.DATA_DIR`` 同口径
（``LLAMA_PANEL_DATA`` 可覆盖），管理目录为 ``<DATA_DIR>/loras``：
* ``loras/files/<id>.gguf`` —— TLH 自己的副本，不依赖源路径；
* ``loras/manifest.json``   —— 全局清单；
* ``loras/.locks/lora.lock`` —— 跨进程锁（与组件锁目录不冲突）；
* ``loras/tmp/``            —— 流式导入的临时文件，结束即清理。

导入只接受 ``.gguf``，逐项校验/报错；相同内容按 sha256 去重；同名不同内容拒绝
覆盖；元数据读不到不拒绝上传。删除只删 TLH 副本与清单项，不删源文件；若被卡片
启用，先返回受影响卡并 ``need_confirm``，确认后再清理所有卡上的引用与缩放。
本模块只写配置，不重启运行时，也不触碰已加载进程内存。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import config
from core import atomicfile, card_loraconf, panelpaths
from core.card_loraconf import (  # noqa: F401 - 便于调用方从这里取同一套规则
    DEFAULT_SCALE, ID_RE, LORA_ENABLED_KEY, LORA_SCALES_KEY, ScaleError,
    normalize_scale, parse_id_tokens, parse_scales,
)
from core.component_errors import ComponentBusy
from core.component_locks import FileLock
from core.paths import normalize_raw

MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
FILES_DIR = "files"
LOCK_DIR = ".locks"
LOCK_NAME = "lora.lock"
TMP_DIR = "tmp"
CHUNK_SIZE = 1024 * 1024
HASH_PREFIX_LEN = 16
MAX_NAME_LEN = 200
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_PREFIX = "lora_"

# 测试/嵌入用：注入 LoRA 数据根（None = 跟随 LLAMA_PANEL_DATA / panelpaths.DATA_DIR）。
_OVERRIDE_ROOT: Path | None = None


class LoraError(Exception):
    """LoRA 清单操作错误；``status`` 供 HTTP 层映射 400/404/409。"""

    def __init__(self, message: str, status: int = 400, code: str = "lora_error"):
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)


def set_data_dir(base_data_dir) -> None:
    """把数据根临时指到 ``<base_data_dir>/loras``（传 None 恢复默认口径）。"""
    global _OVERRIDE_ROOT
    _OVERRIDE_ROOT = None if base_data_dir is None else Path(base_data_dir) / "loras"


def data_dir() -> Path:
    """LoRA 管理目录：默认 ``<LLAMA_PANEL_DATA 或 panelpaths.DATA_DIR>/loras``。"""
    if _OVERRIDE_ROOT is not None:
        return Path(_OVERRIDE_ROOT)
    env = os.environ.get("LLAMA_PANEL_DATA")
    base = Path(env) if env else Path(panelpaths.DATA_DIR)
    return base / "loras"


def manifest_path() -> Path:
    return data_dir() / MANIFEST_NAME


def files_dir() -> Path:
    return data_dir() / FILES_DIR


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _locked(timeout: float = 120.0):
    lock_path = data_dir() / LOCK_DIR / LOCK_NAME
    try:
        with FileLock(lock_path, timeout=timeout):
            yield
    except ComponentBusy as exc:
        raise LoraError("LoRA 清单正被另一个操作占用，请稍后重试", 409, "busy") from exc


def _clean_entry(raw_id, raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    lid = str(raw.get("id") or raw_id or "").strip()
    if not ID_RE.match(lid) or not lid.startswith(_ID_PREFIX):
        return None
    sha = str(raw.get("sha256") or "").strip().lower()
    if not _SHA_RE.match(sha):
        return None
    try:
        size = max(0, int(raw.get("size") or 0))
    except (TypeError, ValueError):
        size = 0
    name = str(raw.get("name") or "").strip()[:MAX_NAME_LEN] or (lid + ".gguf")
    fname = Path(str(raw.get("file") or "")).name
    if not fname or fname in (".", "..") or not fname.lower().endswith(".gguf"):
        fname = lid + ".gguf"
    return {
        "id": lid,
        "name": name,
        "file": fname,
        "size": size,
        "sha256": sha,
        "created_at": str(raw.get("created_at") or ""),
        "base": str(raw.get("base") or ""),
        "arch": str(raw.get("arch") or ""),
    }


def _load_manifest(root: Path) -> dict:
    """读清单；缺失/损坏/形状异常都安全回退为空清单，不让接口崩溃。"""
    path = root / MANIFEST_NAME
    data = None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    items: dict[str, dict] = {}
    raw_items = data.get("items") if isinstance(data, dict) else None
    if isinstance(raw_items, dict):
        pairs = [(str(k), v) for k, v in raw_items.items()]
    elif isinstance(raw_items, list):
        pairs = [(str(v.get("id") or ""), v) for v in raw_items if isinstance(v, dict)]
    else:
        pairs = []
    for raw_id, raw_entry in pairs:
        entry = _clean_entry(raw_id, raw_entry)
        if entry is not None:
            items[entry["id"]] = entry
    return {"version": MANIFEST_VERSION, "items": items}


def _write_manifest(root: Path, manifest: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    items = manifest.get("items") if isinstance(manifest, dict) else {}
    ordered = {key: items[key] for key in sorted(items or {})}
    atomicfile.write_json(root / MANIFEST_NAME, {"version": MANIFEST_VERSION, "items": ordered})


def _view(entry: dict, root: Path) -> dict:
    target = root / FILES_DIR / entry["file"]
    exists = target.is_file()
    return {
        "id": entry["id"],
        "name": entry["name"],
        "file": entry["file"],
        # 路径始终是期望的 TLH 管理副本绝对路径；缺失时 file_exists=False 标记
        "path": str(target.resolve()),
        "size": entry["size"],
        "sha256": entry["sha256"],
        "created_at": entry.get("created_at") or "",
        "base": entry.get("base") or "",
        "arch": entry.get("arch") or "",
        "file_exists": exists,
        "missing": not exists,
        "status": "ok" if exists else "missing",
    }


def list_items() -> list[dict]:
    """全部全局 LoRA 条目（含 file_exists/missing/status），按显示名排序。"""
    root = data_dir()
    manifest = _load_manifest(root)
    views = [_view(entry, root) for entry in manifest["items"].values()]
    views.sort(key=lambda item: (str(item.get("name") or "").casefold(), item["id"]))
    return views


def get_item(id) -> dict | None:
    """按 ID 取单个条目（视图形状同 list_items）；不存在返回 None。"""
    key = str(id or "").strip()
    if not key:
        return None
    root = data_dir()
    entry = _load_manifest(root)["items"].get(key)
    return _view(entry, root) if entry is not None else None


def validate_enabled(ids) -> dict:
    """校验一批 LoRA ID 是否都在全局清单里。

    返回 ``{"ok": bool, "known": [...], "unknown": [...], "invalid": [...]}``；
    ``unknown`` 是格式合法但清单里没有，``invalid`` 是格式非法。不检查文件是否存在。
    """
    tokens = parse_id_tokens(ids)
    manifest = _load_manifest(data_dir())
    known, unknown, invalid = [], [], []
    seen: set[str] = set()
    for token in tokens:
        if token in seen:
            continue
        seen.add(token)
        if not ID_RE.match(token) or not token.startswith(_ID_PREFIX):
            invalid.append(token)
        elif token in manifest["items"]:
            known.append(token)
        else:
            unknown.append(token)
    return {"ok": not unknown and not invalid, "known": known,
            "unknown": unknown, "invalid": invalid}


def card_selection(values, role) -> dict:
    """这张卡启用的 LoRA 与生效缩放（values=None 时自行 parse_conf）。"""
    if values is None:
        values = config.parse_conf()
    return card_loraconf.card_selection(values, role)


def enabled_specs(values, role) -> list[dict]:
    """这张卡已启用 LoRA 的完整规格，供启动器/推荐/精调复用。

    每项：id/name/path(绝对路径，TLH 副本)/size/scale/file_exists/sha256，
    另附 missing/unknown。未知 ID 也会返回（path=""、file_exists=False），
    由消费方显式报错，不静默丢弃。
    """
    if values is None:
        values = config.parse_conf()
    section = config.model_section(role)
    data = card_loraconf.read_card_lora(values, section)
    root = data_dir()
    manifest = _load_manifest(root)
    out: list[dict] = []
    for lid in data["lora_enabled"]:
        scale = data["lora_scales"].get(lid, DEFAULT_SCALE)
        entry = manifest["items"].get(lid)
        if entry is None:
            out.append({"id": lid, "name": lid, "path": "", "size": 0, "scale": scale,
                        "file_exists": False, "sha256": "", "missing": True, "unknown": True})
            continue
        view = _view(entry, root)
        out.append({"id": lid, "name": view["name"], "path": view["path"],
                    "size": view["size"], "scale": scale,
                    "file_exists": view["file_exists"], "sha256": view["sha256"],
                    "missing": not view["file_exists"], "unknown": False})
    return out


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _copy_with_hash(src: Path, dst: Path) -> str:
    digest = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            chunk = fin.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            fout.write(chunk)
        fout.flush()
        try:
            os.fsync(fout.fileno())
        except OSError:
            pass
    return digest.hexdigest()


def _metadata_hints(path: Path):
    """尽力读基座/架构提示；任何失败都返回空串，绝不拒绝导入。"""
    try:
        from core.gguf import gguf_meta
        meta = gguf_meta(str(path)) or {}
    except Exception:  # noqa: BLE001 - 元数据只是提示
        return "", ""
    arch = str(meta.get("arch") or "")[:80]
    base = str(meta.get("basename") or meta.get("name") or "")[:200]
    return base, arch


def _find_by_sha(manifest: dict, sha: str) -> dict | None:
    for entry in manifest["items"].values():
        if entry.get("sha256") == sha:
            return entry
    return None


def _find_by_name(manifest: dict, name: str) -> dict | None:
    key = name.casefold()
    for entry in manifest["items"].values():
        if str(entry.get("name") or "").casefold() == key:
            return entry
    return None


def _new_id(manifest: dict, sha: str) -> str:
    length = HASH_PREFIX_LEN
    while length <= len(sha):
        candidate = _ID_PREFIX + sha[:length]
        existing = manifest["items"].get(candidate)
        if existing is None or existing.get("sha256") == sha:
            return candidate
        length += 4
    return _ID_PREFIX + sha


def _err(raw, code: str, message: str, **extra) -> dict:
    result = {"path": "" if raw is None else str(raw), "ok": False, "error": message, "code": code}
    result.update(extra)
    return result


def _import_one(raw) -> dict:
    if not isinstance(raw, (str, os.PathLike)) or not str(raw).strip():
        return _err(raw, "empty_path", "缺少文件路径")
    raw_text = str(raw).strip()
    normalized = normalize_raw(raw_text)
    if not normalized:
        return _err(raw_text, "empty_path", "缺少文件路径")
    src = config.resolve_path(normalized)
    try:
        is_dir = src.is_dir()
        exists = src.exists()
        is_file = src.is_file()
    except OSError as exc:
        return _err(raw_text, "unreadable", "无法读取文件：" + str(exc))
    if is_dir:
        return _err(raw_text, "not_file", "不是文件（是目录）：" + raw_text)
    if not exists:
        return _err(raw_text, "missing", "文件不存在：" + raw_text)
    if not is_file:
        return _err(raw_text, "not_file", "不是普通文件：" + raw_text)
    if src.suffix.lower() != ".gguf":
        return _err(raw_text, "not_gguf", "只接受 .gguf 文件：" + src.name)
    try:
        size = src.stat().st_size
    except OSError as exc:
        return _err(raw_text, "unreadable", "无法读取文件：" + str(exc))
    if size <= 0:
        return _err(raw_text, "empty", "文件为空：" + src.name)
    try:
        digest = _hash_file(src)
    except OSError as exc:
        return _err(raw_text, "unreadable", "无法读取文件：" + str(exc))

    root = data_dir()
    files = root / FILES_DIR
    tmp_dir = root / TMP_DIR
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(tmp_dir), prefix="lora-", suffix=".part")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        try:
            copied = _copy_with_hash(src, tmp_path)
        except OSError as exc:
            return _err(raw_text, "unreadable", "无法复制文件：" + str(exc))
        if copied != digest:
            return _err(raw_text, "source_changed", "源文件在导入期间发生变化，请重试：" + src.name)
        with _locked():
            manifest = _load_manifest(root)
            existing = _find_by_sha(manifest, digest)
            if existing is not None:
                target = files / existing["file"]
                if not target.is_file():
                    # 清单条目在但副本丢了：用这次导入的同一内容把副本补回去
                    files.mkdir(parents=True, exist_ok=True)
                    os.replace(str(tmp_path), str(target))
                return {"path": raw_text, "ok": True, "id": existing["id"],
                        "name": existing["name"], "deduplicated": True,
                        "item": _view(existing, root)}
            name = src.name[:MAX_NAME_LEN]
            conflict = _find_by_name(manifest, name)
            if conflict is not None:
                return _err(raw_text, "name_conflict",
                            f"已存在同名 LoRA：{name}（内容不同）；请改名或先删除旧条目",
                            id=conflict["id"], name=conflict["name"])
            files.mkdir(parents=True, exist_ok=True)
            lid = _new_id(manifest, digest)
            fname = lid + ".gguf"
            target = files / fname
            os.replace(str(tmp_path), str(target))
            base, arch = _metadata_hints(target)
            entry = {"id": lid, "name": name, "file": fname, "size": size, "sha256": digest,
                     "created_at": _now_iso(), "base": base, "arch": arch}
            manifest["items"][lid] = entry
            _write_manifest(root, manifest)
            return {"path": raw_text, "ok": True, "id": lid, "name": name,
                    "deduplicated": False, "item": _view(entry, root)}
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def import_paths(paths) -> list[dict]:
    """导入一批 .gguf：返回逐项结果，单项失败不影响同批其他文件。

    每项：``{"path", "ok": True, "id", "name", "deduplicated", "item"}`` 或
    ``{"path", "ok": False, "error", "code"}``（同名冲突另带已存在的 id/name）。
    """
    if isinstance(paths, (str, os.PathLike)):
        items = [paths]
    else:
        try:
            items = list(paths)
        except TypeError:
            items = [paths]
    results: list[dict] = []
    for raw in items:
        try:
            results.append(_import_one(raw))
        except LoraError as exc:
            results.append(_err(raw, exc.code, str(exc)))
        except OSError as exc:
            results.append(_err(raw, "io_error", "文件读写出错：" + str(exc)))
        except Exception as exc:  # noqa: BLE001 - 单条失败不影响同批其他文件
            results.append(_err(raw, "import_failed", "导入失败：" + str(exc)))
    return results


def update_scale(role, id, scale) -> dict:
    """只写这张卡 lora_scales 里该 ID 的缩放值。

    不提交/不修改 lora_enabled、其他卡段字段、其他 ID 的缩放值；不触发重启。
    返回 ``{"role", "section", "id", "scale", "lora_scales"}``。
    """
    role_name = str(role or "").strip().lower()
    key = str(id or "").strip()
    if not role_name:
        raise LoraError("缺少模型卡", 400, "bad_request")
    if not key:
        raise LoraError("缺少 LoRA ID", 400, "bad_request")
    try:
        value = normalize_scale(scale)
    except ValueError as exc:
        raise LoraError(str(exc), 400, "bad_scale") from exc
    if not ID_RE.match(key) or not key.startswith(_ID_PREFIX):
        raise LoraError("LoRA ID 格式非法：" + key, 400, "bad_request")
    root = data_dir()
    with _locked():
        manifest = _load_manifest(root)
        if key not in manifest["items"]:
            raise LoraError("未知 LoRA：" + key, 404, "not_found")
        with config.CONF_LOCK:
            values = config.parse_conf()
            from modelcards_roles import all_roles
            if role_name not in all_roles(values):
                raise LoraError("未知模型卡：" + role_name, 404, "not_found")
            section = config.model_section(role_name)
            raw_scales = config.cfg_get(values, section, LORA_SCALES_KEY, "")
            new_text = card_loraconf.merge_scale_text(raw_scales, key, value)
            try:
                config.update_conf({section: {LORA_SCALES_KEY: new_text}})
            except (ValueError, OSError) as exc:
                raise LoraError("写入模型卡配置失败：" + str(exc), 400, "config_failed") from exc
            new_scales = parse_scales(new_text)[0]
            return {"role": role_name, "section": section, "id": key,
                    "scale": value, "lora_scales": new_scales}


def delete_item(id, confirm: bool = False) -> dict:
    """删除全局 LoRA 条目及其 TLH 副本（不删源文件）。

    若被模型卡启用且 ``confirm=False``：返回
    ``{"ok": False, "need_confirm": True, "id", "name", "affected": [{"role","label"}], ...}``
    且不做任何改动。``confirm=True``（或未被启用）时清理所有卡段的引用与缩放，
    删除副本与清单项，返回 ``{"ok": True, "deleted", "affected", "cards_updated", ...}``。
    """
    key = str(id or "").strip()
    if not key:
        raise LoraError("缺少 LoRA ID", 400, "bad_request")
    root = data_dir()
    with _locked():
        manifest = _load_manifest(root)
        entry = manifest["items"].get(key)
        if entry is None:
            raise LoraError("未知 LoRA：" + key, 404, "not_found")
        with config.CONF_LOCK:
            values = config.parse_conf()
            from modelcards_roles import all_roles
            roles = all_roles(values)
            affected = []
            for role_name, info in roles.items():
                section = config.model_section(role_name)
                data = card_loraconf.read_card_lora(values, section)
                if key in data["lora_enabled"]:
                    affected.append({"role": role_name,
                                     "label": str(info.get("label") or role_name)})
            if affected and not confirm:
                return {
                    "ok": False, "need_confirm": True, "id": key, "name": entry["name"],
                    "affected": affected,
                    "message": (f"该 LoRA 正被 {len(affected)} 张模型卡启用；确认后将从这些卡"
                                "移除引用并删除 TLH 管理的副本（不删除原始文件）。"),
                }
            section_to_role = {config.model_section(r): r for r in roles}
            updates: dict[str, dict] = {}
            cards_updated: list[str] = []
            for section, table in values.items():
                if not isinstance(table, dict):
                    continue
                raw_enabled = config.cfg_get(values, section, LORA_ENABLED_KEY, "")
                enabled = card_loraconf.parse_id_list(raw_enabled)
                sec_updates: dict[str, str] = {}
                if key in enabled:
                    sec_updates[LORA_ENABLED_KEY] = ",".join([x for x in enabled if x != key])
                new_text = card_loraconf.remove_scale_text(
                    config.cfg_get(values, section, LORA_SCALES_KEY, ""), key)
                if new_text is not None:
                    sec_updates[LORA_SCALES_KEY] = new_text
                if sec_updates:
                    updates[section] = sec_updates
                    cards_updated.append(section_to_role.get(section, section))
            if updates:
                try:
                    config.update_conf(updates)
                except (ValueError, OSError) as exc:
                    raise LoraError("清理模型卡配置失败：" + str(exc), 400, "config_failed") from exc
            target = root / FILES_DIR / entry["file"]
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise LoraError("删除 LoRA 副本失败：" + entry["file"] + "：" + str(exc),
                                400, "delete_failed") from exc
            manifest["items"].pop(key, None)
            _write_manifest(root, manifest)
            return {"ok": True, "deleted": key, "name": entry["name"],
                    "affected": affected, "cards_updated": cards_updated,
                    "removed_refs": bool(updates)}


__all__ = [
    "LoraError", "ScaleError", "DEFAULT_SCALE", "ID_RE", "MANIFEST_NAME",
    "data_dir", "set_data_dir", "manifest_path", "files_dir",
    "list_items", "get_item", "import_paths", "delete_item",
    "card_selection", "enabled_specs", "update_scale", "validate_enabled",
    "normalize_scale", "parse_id_tokens", "parse_scales",
]
