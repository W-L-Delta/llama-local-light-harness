# -*- coding: utf-8 -*-
"""全局 Skill 清单与文件管理（内置只读 + 上传的单个 .md）。

存储口径与 ``panelpaths.DATA_DIR`` / ``modelsidecar.DATA_DIR`` 一致：
``LLAMA_PANEL_DATA`` 可覆盖数据根，技能管理目录是 ``<数据根>/skills``。
内置技能随 TLH 发布，位于 ``panel/skills/*.md``，不允许编辑/删除/覆盖；
上传的副本按正文 sha256 命名（全局只保存一份内容），模型卡只保存 ID 列表。
本模块不依赖工具/权限/信任体系，也从不删除操作者的原始 .md 文件。
"""
from __future__ import annotations

import hashlib, json, os, re, stat, threading  # noqa: E401 - 标准库短导入
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path

from core import atomicfile
from core.skill_doc import filename_stem, parse_skill_text

PANEL_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("LLAMA_PANEL_DATA", str(PANEL_DIR / "data")))
SKILLS_DIR = DATA_DIR / "skills"
BUILTIN_DIR = PANEL_DIR / "skills"
MANIFEST_NAME = "index.json"

MAX_SKILL_BYTES = 2 * 1024 * 1024      # 读取上限（流式累计判断），正文不设窄上限
PREVIEW_CHARS = 200
CHUNK = 64 * 1024
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")

SKILL_BLOCK_HEADER = "【已启用技能】"
SKILL_BLOCK_NOTE = "以下技能由操作者在模型卡中显式启用，作为独立于模型卡提示词的附加指令："
SKILL_ITEM_TEMPLATE = "=== 技能：{name} ===\n{body}"

_LOCK = threading.RLock()


class SkillError(Exception):
    """技能清单/文件/配置错误；``status`` 供 API 映射 400/404。"""

    def __init__(self, message: str, *, code: str = "skill_error", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = int(status)


# ---------------------------------------------------------------- 路径 / 清单


def _manifest_path() -> Path:
    return SKILLS_DIR / MANIFEST_NAME

def _user_path(ident: str) -> Path:
    return SKILLS_DIR / (ident + ".md")


def _builtin_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return (slug[:48].strip("-") or "skill")


def _builtin_id(filename: str) -> str:
    return "builtin_" + _builtin_slug(Path(filename).stem)


def _builtin_sources() -> list[tuple[str, Path]]:
    directory = BUILTIN_DIR
    try:
        if not directory.is_dir():
            return []
        files = sorted((p for p in directory.iterdir()
                        if p.is_file() and p.suffix.lower() == ".md"),
                       key=lambda p: p.name.lower())
    except OSError as exc:
        raise SkillError("无法读取内置技能目录：" + str(exc),
                         code="builtin_dir_unreadable") from exc
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for path in files:
        ident = _builtin_id(path.name)
        if ident in seen:
            raise SkillError("内置技能 ID 冲突：" + ident, code="builtin_id_conflict")
        seen.add(ident)
        out.append((ident, path))
    return out


def _read_manifest() -> dict[str, dict]:
    path = _manifest_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SkillError("无法读取技能清单：" + str(exc),
                         code="manifest_unreadable") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SkillError("技能清单 index.json 已损坏，请检查或删除后重试：" + str(exc),
                         code="manifest_corrupt") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items", {}), dict):
        raise SkillError("技能清单格式不对：items 必须是对象", code="manifest_corrupt")
    out: dict[str, dict] = {}
    for ident, meta in (data.get("items") or {}).items():
        ident = str(ident)
        if not ID_RE.match(ident) or ident.startswith("builtin_"):
            raise SkillError("技能清单条目的 ID 不合法：" + ident, code="manifest_corrupt")
        if not isinstance(meta, dict) or not isinstance(meta.get("filename"), str):
            raise SkillError("技能清单条目损坏：" + ident, code="manifest_corrupt")
        out[ident] = {"filename": meta.get("filename") or "",
                      "imported_at": str(meta.get("imported_at") or "")}
    return out


def _write_manifest(items: dict[str, dict]) -> None:
    atomicfile.write_json(_manifest_path(), {"version": 1, "items": items})

# ---------------------------------------------------------------- 读取 / 解析


def _read_data(path: Path, *, display: str, label: str = "技能文件") -> bytes:
    """限额读取（64 KB 分块累计），缺失/不可读/超限都抛 SkillError。"""
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise SkillError(f"{label}缺失：{display}", code="missing_file", status=404) from exc
    except OSError as exc:
        raise SkillError(f"{label}不可读：{display}（{exc}）",
                         code="unreadable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise SkillError(f"{label}不是普通文件：{display}", code="not_file")
    chunks: list[bytes] = []
    total = 0
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_SKILL_BYTES:
                    raise SkillError(
                        f"{label}超过上限（{MAX_SKILL_BYTES // 1024} KB）：{display}",
                        code="too_large")
                chunks.append(chunk)
    except SkillError:
        raise
    except OSError as exc:
        raise SkillError(f"{label}不可读：{display}（{exc}）", code="unreadable") from exc
    return b"".join(chunks)


def _decode_text(data: bytes, *, display: str, label: str = "技能文件") -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SkillError(f"{label}不是有效的 UTF-8 文本：{display}",
                         code="invalid_utf8") from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _read_text(path: Path, *, display: str, label: str = "技能文件") -> str:
    return _decode_text(_read_data(path, display=display, label=label),
                        display=display, label=label)


def _item(ident: str, filename: str, source: str, text: str,
          *, include_body: bool) -> dict:
    parsed = parse_skill_text(text, filename)
    body = parsed["body"]
    out = {"id": ident, "name": parsed["name"], "description": parsed["description"],
           "source": source, "filename": filename, "body_chars": len(body),
           "body_preview": body[:PREVIEW_CHARS], "parse_error": parsed["parse_error"],
           "read_error": "", "file_exists": True, "readonly": source == "builtin"}
    if include_body:
        out["body"] = body
    return out


def _error_item(ident: str, filename: str, source: str, message: str,
                *, file_exists: bool) -> dict:
    return {"id": ident, "name": filename_stem(filename), "description": "",
            "source": source, "filename": filename, "body_chars": 0,
            "body_preview": "", "parse_error": "", "read_error": message,
            "file_exists": bool(file_exists), "readonly": source == "builtin"}


def _builtin_items(include_body: bool) -> list[dict]:
    out: list[dict] = []
    for ident, path in _builtin_sources():
        filename = path.name
        try:
            text = _read_text(path, display=filename, label="内置技能文件")
        except SkillError as exc:
            out.append(_error_item(ident, filename, "builtin", str(exc),
                                   file_exists=exc.code != "missing_file"))
            continue
        out.append(_item(ident, filename, "builtin", text, include_body=include_body))
    return out


def _user_items(manifest: dict[str, dict], include_body: bool) -> list[dict]:
    out: list[dict] = []
    for ident, meta in manifest.items():
        filename = meta.get("filename") or (ident + ".md")
        try:
            text = _read_text(_user_path(ident), display=filename)
        except SkillError as exc:
            out.append(_error_item(ident, filename, "user", str(exc),
                                   file_exists=exc.code != "missing_file"))
            continue
        out.append(_item(ident, filename, "user", text, include_body=include_body))
    out.sort(key=lambda item: (str(item["name"]).casefold(), item["id"]))
    return out

# ---------------------------------------------------------------- 清单查询


def list_items(include_body: bool = False) -> list[dict]:
    """全局技能清单：内置在前（文件名序），上传项按显示名/ID 排序。"""
    with _LOCK:
        manifest = _read_manifest()
        items = _builtin_items(include_body=include_body)
        items.extend(_user_items(manifest, include_body=include_body))
        if include_body:
            items = [dict(item, body=item.get("body", "")) for item in items]
        return items


def get_item(ident: str) -> dict:
    """取单个技能的完整信息（含 body）；未知 ID/缺失文件抛 SkillError。"""
    ident = str(ident or "").strip()
    if not ident or not ID_RE.match(ident):
        raise SkillError("技能 ID 不合法：" + ident, code="bad_id", status=404)
    with _LOCK:
        builtins = dict(_builtin_sources())
        if ident in builtins:
            path = builtins[ident]
            text = _read_text(path, display=path.name, label="内置技能文件")
            return _item(ident, path.name, "builtin", text, include_body=True)
        manifest = _read_manifest()
        meta = manifest.get(ident)
        if meta is None:
            raise SkillError("技能不存在：" + ident, code="not_found", status=404)
        filename = meta.get("filename") or (ident + ".md")
        text = _read_text(_user_path(ident), display=filename)
        return _item(ident, filename, "user", text, include_body=True)

def _parse_id_list(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts: list = re.split(r"[,\r\n]+", raw)
    elif isinstance(raw, (list, tuple, set, frozenset)):
        parts = list(raw)
    else:
        parts = [raw]
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        ident = str(part or "").strip()
        if ident and ident not in seen:
            seen.add(ident)
            out.append(ident)
    return out


def _ids_from_argument(value) -> list[str]:
    if isinstance(value, Mapping):
        if "skills_enabled" in value:
            return _parse_id_list(value.get("skills_enabled"))
        if "ids" in value:
            return _parse_id_list(value.get("ids"))
        return []
    return _parse_id_list(value)

def card_selection(values: dict, role: str) -> dict:
    """读取模型卡配置段里保存的 skills_enabled（base→[gpu]），返回原始顺序 IDs。"""
    from config import model_section

    if not isinstance(values, Mapping):
        return {"ids": []}
    section = model_section(role)
    sec = values.get(section)
    if not isinstance(sec, Mapping):
        return {"ids": []}
    return {"ids": _parse_id_list(sec.get("skills_enabled", ""))}


def _resolve_specs(ids: list[str]) -> list[dict]:
    """按清单的固定顺序取启用项正文；未知/缺失/不可读/空正文抛 SkillError。"""
    with _LOCK:
        ordered = list_items(include_body=False)
        known = {item["id"] for item in ordered}
        missing = [ident for ident in ids if ident not in known]
        if missing:
            raise SkillError("启用的技能不存在或文件缺失：" + "、".join(missing),
                             code="unknown_skill", status=404)
        wanted = set(ids)
        specs: list[dict] = []
        for meta in ordered:
            if meta["id"] not in wanted:
                continue
            item = get_item(meta["id"])
            if not str(item.get("body") or "").strip():
                raise SkillError("技能正文为空，无法注入：" + meta["id"],
                                 code="empty_body")
            specs.append(item)
        return specs


def enabled_specs(values: dict, role: str) -> list[dict]:
    """这张卡已启用的技能规格（含 body），按固定注入顺序；无启用返回 []。"""
    ids = card_selection(values, role)["ids"]
    if not ids:
        return []
    return _resolve_specs(ids)


def build_skill_block(ids_or_card) -> str:
    """按固定顺序把启用技能拼成 system 的独立技能段；无启用返回空串。

    ``ids_or_card`` 可以是 ID 列表/逗号串/集合，或含 ``skills_enabled`` /
    ``ids`` 的映射（例如 build_models 的卡）。frontmatter 字段与 description
    不进入上下文，只含固定标题、每项名称与正文。
    """
    ids = _ids_from_argument(ids_or_card)
    if not ids:
        return ""
    specs = _resolve_specs(ids)
    parts = [SKILL_BLOCK_HEADER, SKILL_BLOCK_NOTE]
    for spec in specs:
        name = " ".join(str(spec.get("name") or spec["id"]).split())
        parts.append(SKILL_ITEM_TEMPLATE.format(name=name, body=spec["body"]))
    return "\n\n".join(parts)

# ---------------------------------------------------------------- 导入 / 删除


def _failure(raw: str, name: str, code: str, message: str, **extra) -> dict:
    out = {"ok": False, "input": raw, "path": raw, "name": name,
           "code": code, "error": message}
    out.update(extra)
    return out


def _content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def _existing_names(manifest: dict[str, dict], new_name: str, new_filename: str,
                    new_hash: str) -> dict | None:
    """同名不同内容冲突检查（内置 + 已有上传项）；返回冲突项或 None。"""
    folded = new_name.casefold()
    filename_folded = new_filename.casefold()
    for ident, path in _builtin_sources():
        try:
            text = _read_text(path, display=path.name, label="内置技能文件")
        except SkillError:
            continue
        parsed = parse_skill_text(text, path.name)
        if _content_hash(text) == new_hash:
            return {"id": ident, "name": parsed["name"], "filename": path.name,
                    "same_content": True}
        if parsed["name"].casefold() == folded or path.name.casefold() == filename_folded:
            return {"id": ident, "name": parsed["name"], "filename": path.name,
                    "same_content": False}
    for ident, meta in manifest.items():
        filename = meta.get("filename") or (ident + ".md")
        if filename.casefold() == filename_folded:
            try:
                parsed = parse_skill_text(
                    _read_text(_user_path(ident), display=filename), filename)
                existing_name = parsed["name"]
            except SkillError:
                existing_name = filename_stem(filename)
            return {"id": ident, "name": existing_name, "filename": filename,
                    "same_content": False}
        try:
            text = _read_text(_user_path(ident), display=filename)
        except SkillError:
            continue
        parsed = parse_skill_text(text, filename)
        if parsed["name"].casefold() == folded:
            return {"id": ident, "name": parsed["name"], "filename": filename,
                    "same_content": _content_hash(text) == new_hash}
    return None


def _import_one(raw) -> dict:
    if not isinstance(raw, (str, Path)) or not str(raw).strip():
        return _failure(str(raw), "", "bad_path", "路径为空或类型不合法")
    display = str(raw)
    src = Path(str(raw))
    name = src.name or display
    stem = src.stem or name
    if src.suffix.lower() != ".md":
        return _failure(display, stem, "not_md", "只接受 .md 文件：" + name)
    try:
        info = src.stat()
    except FileNotFoundError:
        return _failure(display, stem, "missing", "文件不存在：" + display)
    except OSError as exc:
        return _failure(display, stem, "unreadable", f"无法读取 {display}：{exc}")
    if not stat.S_ISREG(info.st_mode):
        return _failure(display, stem, "not_file", "不是普通文件：" + display)
    try:
        data = _read_data(src, display=display, label="上传文件")
    except SkillError as exc:
        return _failure(display, stem, exc.code, str(exc))
    if not data:
        return _failure(display, stem, "empty", "空文件不允许上传：" + name)
    try:
        text = _decode_text(data, display=display, label="上传文件")
    except SkillError as exc:
        return _failure(display, stem, exc.code, str(exc))
    if not text.strip():
        return _failure(display, stem, "empty", "空文件不允许上传：" + name)
    parsed = parse_skill_text(text, name)
    if not parsed["body"].strip():
        return _failure(display, stem, "empty_body",
                        "技能正文为空（只有 frontmatter 或空白）：" + name)
    ident = _content_hash(text)
    manifest = _read_manifest()
    if ident in manifest:
        meta = manifest[ident]
        target = _user_path(ident)
        try:
            current = _read_text(target, display=meta.get("filename") or name)
        except SkillError:
            current = None
        restored = False
        if current != text:
            try:
                SKILLS_DIR.mkdir(parents=True, exist_ok=True)
                _write_file_atomic(target, text.encode("utf-8"))
                restored = True
            except OSError as exc:
                return _failure(display, stem, "store_error",
                                "重建技能文件失败：" + str(exc))
        return {"ok": True, "id": ident, "input": display, "path": display,
                "name": parsed["name"], "filename": meta.get("filename") or name,
                "source": "user", "duplicate": True, "created": False,
                "restored": restored, "body_chars": len(parsed["body"]),
                "message": ("相同内容已存在，已重建缺失的技能文件" if restored
                            else "相同内容已存在，未重复保存")}
    conflict = _existing_names(manifest, parsed["name"], name, ident)
    if conflict is not None:
        if conflict.get("same_content"):
            return _failure(display, stem, "duplicate_builtin" if conflict["id"].startswith(
                "builtin_") else "duplicate",
                f"与已有技能「{conflict['name']}」内容相同，未重复保存",
                conflict_id=conflict["id"])
        return _failure(
            display, stem, "name_conflict",
            f"已有同名技能「{conflict['name']}」但内容不同：请改名后重新上传，"
            f"或先删除旧条目（{conflict['id']}）",
            conflict_id=conflict["id"], conflict_name=conflict["name"])
    target = _user_path(ident)
    try:
        SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        _write_file_atomic(target, text.encode("utf-8"))
        manifest[ident] = {
            "filename": name,
            "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        _write_manifest(manifest)
    except (OSError, SkillError) as exc:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return _failure(display, stem, "store_error", "保存技能失败：" + str(exc))
    return {"ok": True, "id": ident, "input": display, "path": display,
            "name": parsed["name"], "filename": name, "source": "user",
            "duplicate": False, "created": True,
            "body_chars": len(parsed["body"]),
            "message": "已加入全局技能，未在任何卡启用"}


def _write_file_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        atomicfile.replace_with_retry(str(tmp), path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def import_paths(paths) -> list[dict]:
    """逐个导入服务端已选路径；每项返回独立结果，坏文件不影响同批有效项。"""
    if paths is None:
        return []
    if isinstance(paths, (str, Path)):
        paths = [paths]
    results: list[dict] = []
    with _LOCK:
        for raw in paths:
            try:
                results.append(_import_one(raw))
            except Exception as exc:  # noqa: BLE001 - 批次里单项异常不能吞掉其余项
                results.append(_failure(str(raw), "", "store_error",
                                        "导入失败：" + str(exc)))
    return results


def _affected_cards(values: dict, ident: str) -> list[dict]:
    from config import model_section
    from modelcards import all_roles

    roles = all_roles(values or {})
    affected: list[dict] = []
    for role, info in roles.items():
        section = model_section(role)
        sec = values.get(section) if isinstance(values, Mapping) else None
        if not isinstance(sec, Mapping):
            continue
        if ident in _parse_id_list(sec.get("skills_enabled", "")):
            affected.append({"role": role,
                             "label": str((info or {}).get("label") or role)})
    return affected


def cleanup_refs(ident: str) -> list[dict]:
    """从所有模型卡段的 skills_enabled 移除该 ID；返回被清理的卡（role/label）。"""
    from config import parse_conf, update_conf

    ident = str(ident or "").strip()
    if not ident:
        return []
    values = parse_conf()
    try:
        affected = _affected_cards(values, ident)
    except Exception as exc:  # noqa: BLE001 - 配置/卡槽读取失败必须可见
        raise SkillError("读取模型卡引用失败：" + str(exc),
                         code="cleanup_failed") from exc
    if not affected:
        return []
    updates: dict[str, dict[str, str]] = {}
    for item in affected:
        from config import model_section

        section = model_section(item["role"])
        sec = values.get(section) or {}
        remaining = [x for x in _parse_id_list(sec.get("skills_enabled", ""))
                     if x != ident]
        updates[section] = {"skills_enabled": ",".join(remaining)}
    try:
        update_conf(updates)
    except Exception as exc:  # noqa: BLE001
        raise SkillError("清理模型卡技能引用失败：" + str(exc),
                         code="cleanup_failed") from exc
    return affected


def delete_item(ident: str, confirm: bool = False) -> dict:
    """删除上传的技能；有卡引用且未确认时返回 need_confirm/affected（不删除）。"""
    ident = str(ident or "").strip()
    if not ident:
        raise SkillError("缺少技能 ID", code="bad_id")
    with _LOCK:
        if ident.startswith("builtin_"):
            raise SkillError("内置技能只读，不能删除：" + ident,
                             code="builtin_readonly")
        manifest = _read_manifest()
        if ident not in manifest:
            raise SkillError("技能不存在：" + ident, code="not_found", status=404)
        affected = _references(ident)
        if affected and not confirm:
            return {"ok": False, "need_confirm": True, "id": ident,
                    "affected": affected}
        cleaned = cleanup_refs(ident) if affected else []
        target = _user_path(ident)
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            raise SkillError("删除技能文件失败：" + str(exc),
                             code="delete_failed") from exc
        manifest.pop(ident, None)
        try:
            _write_manifest(manifest)
        except (OSError, SkillError) as exc:
            raise SkillError("更新技能清单失败：" + str(exc),
                             code="delete_failed") from exc
        return {"ok": True, "need_confirm": False, "id": ident,
                "affected": cleaned or affected, "removed": True}


def _references(ident: str) -> list[dict]:
    try:
        from config import parse_conf

        return _affected_cards(parse_conf(), ident)
    except Exception as exc:  # noqa: BLE001
        raise SkillError("读取模型卡引用失败：" + str(exc),
                         code="cleanup_failed") from exc
