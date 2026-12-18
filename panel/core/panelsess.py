# -*- coding: utf-8 -*-
"""会话 / 资料持久化与 ini 视图（从 app.py 抽出）。

v0.2.5 起存储拆成两层，写入粒度对齐到「单个会话」：

    panel/data/chat-sessions.json           索引：settings + 工作区/会话元数据 + updatedAt（不存消息）
    panel/data/session-messages/<id>.json   单个会话的消息体（自带 wsId/title，索引丢了也能重建）

前端仍然整包 POST，后端对比指纹后只重写真正变化的会话文件，索引最后写；
读端把两层拼回旧形状，前端与 /api/sessions 的契约完全不变。

几条硬约定（见 tests/test_panelsess_store.py）：
- 写顺序：先会话文件、后索引；任一会话写失败就直接抛错，索引不动（前端会重试）。
- 索引写成功之后才清理孤儿会话文件，删除的文件先进 backups/deleted/ 留一手。
- 会话 id 必须是安全路径段（防 `../`），不合法的一律跳过并记日志。
- 旧版单文件（会话里带 messages）首次读到时就地迁移，原文件留一份 .legacy-<时间>.json。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import tools as local_tools
from config import ROOT, parse_conf, cfg_get
from core.panelpaths import DATA_DIR, SESS_FILE, log, IS_WIN
from core.workspace import normalize_workspace
from models import as_int

SESS_VERSION = 1

SESS_BACKUP_DIR = DATA_DIR / "backups"
MSG_DIR = DATA_DIR / "session-messages"
DELETED_DIR = SESS_BACKUP_DIR / "deleted"
BACKUP_KEEP = 20          # 索引快照份数
DELETED_KEEP = 200        # 被删会话文件的留档份数
LEGACY_KEEP = 3           # 迁移时保留的旧单文件份数

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 会话元数据放索引，消息体放单独文件；两边用同一份键定义，避免漂移
# toolsSig / toolsNotice 是服务端自有的权限/工具签名与给模型的权限说明（W8），
# 浏览器不参与计算，合并 UI 状态时保留磁盘值。
_META_KEYS = ("title", "createdAt", "perm", "autoApprove", "trustAsked",
              "draft", "model", "userPick", "ctxUsed", "queue", "toolsSig", "toolsNotice")

_SESS_LOCK = threading.Lock()


class SessionConflict(ValueError):
    """客户端基于旧版本会话快照写入：拒绝整包覆盖，避免另一个窗口的新会话被归档。"""
"""写锁：多标签页 / 外壳同时保存时串行化，避免索引与文件互相踩。"""

_FINGERPRINTS: dict[str, str] = {}
"""会话 id → 最近一次成功写盘的指纹；重启后为空，第一次保存会补写一轮。"""

_INDEX_FP = ""
"""索引（不含 updatedAt）的指纹，用来决定要不要留一份备份。"""


# --------------------------------------------------------------------------
# 基础读写
# --------------------------------------------------------------------------
def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        # Windows：目标文件正被另一个线程读时 os.replace 会 WinError 5
        # （Python 的 open 不带 FILE_SHARE_DELETE）。并发跑会话时会偶发
        # （2026-12-13 CI 六线程用例抓到），读是瞬时的，短暂重试即可。
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _conv_file(cid: str) -> Path:
    return MSG_DIR / f"{cid}.json"


def _valid_id(cid: str) -> bool:
    return bool(_ID_RE.match(cid))


# --------------------------------------------------------------------------
# 形状转换
# --------------------------------------------------------------------------
def _iter_convs(payload: dict):
    """遍历合法会话：(ws_id, conv, conv_id)。不合法/重复的会话跳过并记日志。"""
    seen: set[str] = set()
    for w in payload.get("workspaces") or []:
        if not isinstance(w, dict):
            continue
        ws_id = str(w.get("id") or "")
        for conv in w.get("convs") or []:
            if not isinstance(conv, dict):
                continue
            cid = str(conv.get("id") or "")
            if not _valid_id(cid):
                log(f"会话 id 不合法，已跳过：{cid[:40]!r}")
                continue
            if cid in seen:
                log(f"会话 id 重复，已跳过：{cid}")
                continue
            seen.add(cid)
            yield ws_id, conv, cid


def _conv_meta(conv: dict, cid: str) -> dict:
    meta = {"id": cid}
    for key in _META_KEYS:
        if key in conv:
            meta[key] = conv[key]
    return meta


def _find_conv_meta(index: dict, conv_id: str) -> dict | None:
    """在索引里按会话 id 找到它的元数据字典；找不到返回 None。"""
    for workspace in index.get("workspaces") or []:
        if not isinstance(workspace, dict):
            continue
        for conv in workspace.get("convs") or []:
            if isinstance(conv, dict) and str(conv.get("id") or "") == str(conv_id or ""):
                return conv
    return None


def set_conv_tools_state(conv_id: str, signature: str,
                         notice: str | None = None) -> bool:
    """只改会话元数据里的 `toolsSig` 和（可选）`toolsNotice`（W8）。

    `notice=None` 表示只更新签名、保留已有提醒（例如只改了信任/询问/限额，
    权限和工具名单没有变化，上一条权限说明仍然准确）；传空串表示清除提醒。

    故意 **不更新** 索引的 `updatedAt`：这是服务端内部签名/给模型的持久说明，不是
    界面/另一个窗口的编辑，浏览器不该因此收到 409 并重载（否则「改权限后立刻发消息」
    会把刚改的权限冲回旧值）。浏览器下一次 uiOnly 保存时由 `merge_ui_state` 保留磁盘值。
    """
    global _INDEX_FP
    cid = str(conv_id or "").strip()
    if not _valid_id(cid):
        return False
    with _SESS_LOCK:
        raw = _read_json(SESS_FILE) if SESS_FILE.exists() else None
        if not isinstance(raw, dict):
            return False
        meta = _find_conv_meta(raw, cid)
        if meta is None:
            return False
        value = str(signature or "")
        current_sig = str(meta.get("toolsSig") or "")
        current_notice = str(meta.get("toolsNotice") or "")
        wanted_notice = current_notice if notice is None else str(notice or "")
        if current_sig == value and current_notice == wanted_notice:
            return True
        meta["toolsSig"] = value
        if wanted_notice:
            meta["toolsNotice"] = wanted_notice
        else:
            meta.pop("toolsNotice", None)
        _atomic_write(SESS_FILE, json.dumps(raw, ensure_ascii=False, indent=1))
        _INDEX_FP = _index_fingerprint(raw)
        return True


def set_conv_tools_sig(conv_id: str, signature: str) -> bool:
    """兼容旧调用：只更新 `toolsSig`，保留已有 `toolsNotice`。"""
    return set_conv_tools_state(conv_id, signature, None)


def _conv_body(conv: dict, cid: str, ws_id: str) -> dict:
    """会话文件内容：消息 + 摘要 + 定位信息（title 只用于重建，不参与指纹）。"""
    return {
        "v": SESS_VERSION,
        "id": cid,
        "wsId": ws_id,
        "title": str(conv.get("title") or ""),
        "messages": conv.get("messages") or [],
        "summary": conv.get("summary") or "",
        "summaryUpTo": conv.get("summaryUpTo") or 0,
    }


def _conv_fingerprint(body: dict) -> str:
    core = {k: body.get(k) for k in ("id", "wsId", "messages", "summary", "summaryUpTo")}
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _build_index(payload: dict) -> dict:
    index = {
        "v": SESS_VERSION,
        "settings": payload.get("settings") if isinstance(payload.get("settings"), dict) else {},
        "workspaces": [],
        "activeWs": payload.get("activeWs"),
        "activeConv": payload.get("activeConv"),
        "updatedAt": payload.get("updatedAt") or 0,
    }
    pairs: list[tuple[str, dict]] = []
    for w in payload.get("workspaces") or []:
        if not isinstance(w, dict):
            continue
        wj = {k: w[k] for k in ("id", "name", "folder", "includeListing", "legacy") if k in w}
        wj["convs"] = []
        pairs.append((str(wj.get("id") or ""), wj))
        index["workspaces"].append(wj)
    # 用 _iter_convs 统一过滤（不合法 / 重复的会话既不落文件也不进索引）
    for ws_id, conv, cid in _iter_convs(payload):
        for pair_id, wj in pairs:
            if pair_id == ws_id:
                wj["convs"].append(_conv_meta(conv, cid))
                break
    return index


def _index_fingerprint(index: dict) -> str:
    core = {k: v for k, v in index.items() if k != "updatedAt"}
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# 备份与清理
# --------------------------------------------------------------------------
def _backup_index() -> None:
    """索引内容（除 updatedAt）变化时留一份快照，最多 BACKUP_KEEP 份。"""
    if not SESS_FILE.exists():
        return
    try:
        SESS_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = SESS_BACKUP_DIR / f"chat-sessions-{stamp}.json"
        if not target.exists():
            shutil.copy2(SESS_FILE, target)
        for old in sorted(SESS_BACKUP_DIR.glob("chat-sessions-*.json"))[:-BACKUP_KEEP]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        log(f"备份会话索引失败：{exc}")


def _archive_deleted(path: Path, cid: str) -> None:
    """删会话前先留档，误删还能捞回来。"""
    try:
        DELETED_DIR.mkdir(parents=True, exist_ok=True)
        target = DELETED_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{cid}.json"
        n = 1
        while target.exists():
            target = DELETED_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{cid}-{n}.json"
            n += 1
        shutil.move(str(path), str(target))
        for old in sorted(DELETED_DIR.glob("*.json"))[:-DELETED_KEEP]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        log(f"留档被删会话失败：{exc}")
        path.unlink(missing_ok=True)


def _gc_orphans(keep: set[str]) -> int:
    """索引写成功之后清理孤儿会话文件（已删除的会话）。返回清理数量。"""
    if not MSG_DIR.is_dir():
        return 0
    removed = 0
    for path in MSG_DIR.glob("*.json"):
        if path.stem in keep:
            continue
        _archive_deleted(path, path.stem)
        _FINGERPRINTS.pop(path.stem, None)
        removed += 1
    return removed


# --------------------------------------------------------------------------
# 旧格式迁移 / 索引重建
# --------------------------------------------------------------------------
def _looks_legacy(raw: dict) -> bool:
    for w in raw.get("workspaces") or []:
        if not isinstance(w, dict):
            continue
        for conv in w.get("convs") or []:
            if isinstance(conv, dict) and "messages" in conv:
                return True
    return False


def _migrate_legacy(raw: dict) -> dict | None:
    """把「会话里内嵌 messages」的旧单文件拆成索引 + 会话文件。

    顺序：留旧文件副本 → 写各会话文件 → 最后覆盖索引。任何一步失败都会抛出，
    索引仍是旧格式，下次读取会重试（幂等）。
    """
    global _INDEX_FP
    stamp = time.strftime("%Y%m%d-%H%M%S")
    home = SESS_FILE.parent            # 用索引文件所在目录，测试里替换 SESS_FILE 才一致
    legacy_copy = home / f"chat-sessions.legacy-{stamp}.json"
    try:
        home.mkdir(parents=True, exist_ok=True)
        if not legacy_copy.exists():
            shutil.copy2(SESS_FILE, legacy_copy)
        for old in sorted(home.glob("chat-sessions.legacy-*.json"))[:-LEGACY_KEEP]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        log(f"迁移前复制旧会话文件失败：{exc}")
        return None

    index = _build_index(raw)
    with _SESS_LOCK:
        for ws_id, conv, cid in _iter_convs(raw):
            body = _conv_body(conv, cid, ws_id)
            _atomic_write(_conv_file(cid), json.dumps(body, ensure_ascii=False, separators=(",", ":")))
            _FINGERPRINTS[cid] = _conv_fingerprint(body)
        _atomic_write(SESS_FILE, json.dumps(index, ensure_ascii=False, indent=1))
        _INDEX_FP = _index_fingerprint(index)
    log(f"会话存储已迁移到分文件布局：{len(_FINGERPRINTS)} 个会话，旧文件 {legacy_copy.name}")
    return index


def _rebuild_from_messages() -> dict | None:
    """索引丢了/坏了但会话文件还在时，尽力重建一份可用索引。"""
    if not MSG_DIR.is_dir():
        return None
    convs = []
    for path in sorted(MSG_DIR.glob("*.json")):
        if not _valid_id(path.stem):
            continue
        body = _read_json(path)
        if not isinstance(body, dict):
            continue
        convs.append(_conv_meta({**body, "id": path.stem}, path.stem))
    if not convs:
        return None
    ws_id = "recovered"
    log(f"会话索引缺失或损坏，从 {len(convs)} 个会话文件重建")
    return {
        "v": SESS_VERSION,
        "settings": {},
        "workspaces": [{"id": ws_id, "name": "恢复的会话", "folder": "",
                        "convs": convs}],
        "activeWs": ws_id,
        "activeConv": convs[0]["id"],
        "updatedAt": int(time.time() * 1000),
    }


# --------------------------------------------------------------------------
# 对外 API
# --------------------------------------------------------------------------
def load_index() -> dict | None:
    """只读索引（不含消息）。给只需要工作区目录的调用方用，避免读全部消息。"""
    raw = _read_json(SESS_FILE) if SESS_FILE.exists() else None
    if raw is None:
        if SESS_FILE.exists():
            # 文件在但解析失败：先留档再重建
            try:
                shutil.copy2(SESS_FILE, SESS_FILE.parent
                             / f"chat-sessions.corrupt-{time.strftime('%Y%m%d-%H%M%S')}.json")
            except OSError:
                pass
        raw = _rebuild_from_messages()
        if raw is None:
            return None
        with _SESS_LOCK:
            _atomic_write(SESS_FILE, json.dumps(raw, ensure_ascii=False, indent=1))
        return raw
    if not isinstance(raw, dict):
        return None
    if _looks_legacy(raw):
        return _migrate_legacy(raw)
    return raw


def load_sessions():
    """索引 + 各会话消息拼回旧形状；索引不存在时返回 None（与旧行为一致）。"""
    index = load_index()
    if not isinstance(index, dict):
        return None
    data = copy.deepcopy(index)
    for w in data.get("workspaces") or []:
        if not isinstance(w, dict):
            continue
        for meta in w.get("convs") or []:
            if not isinstance(meta, dict):
                continue
            cid = str(meta.get("id") or "")
            body = _read_json(_conv_file(cid)) if _valid_id(cid) else None
            if isinstance(body, dict):
                meta["messages"] = body.get("messages") or []
                meta["summary"] = body.get("summary") or ""
                meta["summaryUpTo"] = body.get("summaryUpTo") or 0
                if not meta.get("title"):
                    meta["title"] = body.get("title") or ""
            else:
                if _valid_id(cid):
                    log(f"会话 {cid} 的消息文件缺失或损坏，按空会话返回")
                meta.setdefault("messages", [])
                meta.setdefault("summary", "")
                meta.setdefault("summaryUpTo", 0)
    return data


def merge_ui_state(payload: dict) -> dict:
    """浏览器只交 UI 状态：消息/摘要以服务端已有文件为准。

    `state.js` 仍会带 workspaces/convs/drafts/settings，但不应再拥有消息。
    这里按会话 id 把消息、摘要、裁剪点从磁盘补回去；新会话保持空。

    标题也以服务端为准：浏览器手里可能还是旧值（例如新建会话后一直没刷新，
    `conv.title` 仍是「新会话」），整包保存会把服务端已经按第一轮提问写好的标题
    覆盖回「新会话」，下一轮服务端又会拿最新提问命名 → 标题变成最后一次提问
    （2026-12-13 实测反馈）。只有浏览器 **明确改名**（非默认值）时才采用。
    """
    data = load_sessions()
    if not isinstance(data, dict):
        return payload
    # settings 也不能被「不带 settings 的 UI 保存」清空：老缓存/旧客户端可能整包里没有
    # settings（或只有部分键），照单全收会把总工作区、语言等全局设置抹掉
    # （2026-12-13 会话标题修复脚本就曾这么清过一次）。磁盘值兜底，客户端带了才覆盖。
    disk_settings = data.get("settings")
    if isinstance(disk_settings, dict):
        incoming = payload.get("settings")
        if not isinstance(incoming, dict):
            payload["settings"] = dict(disk_settings)
        else:
            merged = dict(disk_settings)
            merged.update(incoming)
            payload["settings"] = merged
    existing: dict[str, dict] = {}
    for w in data.get("workspaces") or []:
        if not isinstance(w, dict):
            continue
        for conv in w.get("convs") or []:
            if isinstance(conv, dict) and conv.get("id"):
                existing[str(conv["id"])] = conv
    for w in payload.get("workspaces") or []:
        if not isinstance(w, dict):
            continue
        for conv in w.get("convs") or []:
            if not isinstance(conv, dict):
                continue
            old = existing.get(str(conv.get("id") or ""))
            if old is None:
                continue
            conv["messages"] = old.get("messages") or []
            conv["summary"] = old.get("summary") or ""
            conv["summaryUpTo"] = old.get("summaryUpTo") or 0
            # toolsSig / toolsNotice 是服务端计算的权限/工具状态：浏览器快照可能落后，
            # 不能被它覆盖（否则下一轮会丢掉对模型的持久权限说明）。
            old_sig = str(old.get("toolsSig") or "")
            if old_sig:
                conv["toolsSig"] = old_sig
            else:
                conv.pop("toolsSig", None)
            old_notice = str(old.get("toolsNotice") or "")
            if old_notice:
                conv["toolsNotice"] = old_notice
            else:
                conv.pop("toolsNotice", None)
            old_title = str(old.get("title") or "").strip()
            new_title = str(conv.get("title") or "").strip()
            if old_title and old_title != "新会话" and new_title in ("", "新会话"):
                conv["title"] = old.get("title")
    return payload


def save_sessions(payload) -> int:
    """写会话：只重写变化的会话文件，索引最后写；返回本次写入的字节数。"""
    global _INDEX_FP
    if not isinstance(payload, dict) or not isinstance(payload.get("workspaces"), list):
        raise ValueError("会话数据格式不对：需要 {workspaces: [...]}")

    index = _build_index(payload)
    changed: list[tuple[str, dict, str]] = []
    keep: set[str] = set()
    for ws_id, conv, cid in _iter_convs(payload):
        body = _conv_body(conv, cid, ws_id)
        fp = _conv_fingerprint(body)
        keep.add(cid)
        if _FINGERPRINTS.get(cid) != fp:
            changed.append((cid, body, fp))

    written = 0
    with _SESS_LOCK:
        # 0) 多窗口保护：客户端必须带上它上次看到的 updatedAt；服务端更新过就拒绝，
        #    否则 B 窗口的旧快照会把 A 窗口刚建的会话从索引里挤掉并归档。
        base = payload.get("baseUpdatedAt")
        if base is not None:
            current = _read_json(SESS_FILE) if SESS_FILE.exists() else None
            current_upd = int((current or {}).get("updatedAt") or 0) if isinstance(current, dict) else 0
            try:
                base_upd = int(base or 0)
            except (TypeError, ValueError):
                base_upd = 0
            if base_upd != current_upd:
                raise SessionConflict("另一个窗口已经更新过会话，请重新加载")
        # 1) 先写会话文件；失败就抛，索引保持上一次的完整状态
        for cid, body, fp in changed:
            text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
            _atomic_write(_conv_file(cid), text)
            _FINGERPRINTS[cid] = fp
            written += len(text.encode("utf-8"))
        # 2) 索引最后写（元数据/草稿/updatedAt 都在这里）
        fp_index = _index_fingerprint(index)
        if fp_index != _INDEX_FP:
            _backup_index()
            _INDEX_FP = fp_index
        text = json.dumps(index, ensure_ascii=False, indent=1)
        _atomic_write(SESS_FILE, text)
        written += len(text.encode("utf-8"))
        # 3) 索引成功落盘后才清理已删除会话的孤儿文件
        removed = _gc_orphans(keep)
    if removed:
        log(f"已清理 {removed} 个被删除会话的消息文件（留档在 backups/deleted/）")
    return written


WEB_ENGINE_TIMEOUTS = ("searxng", "custom", "wiki", "github", "arxiv", "hn")
"""per-engine 超时（``[web] timeout_<引擎>``）对应的引擎名。

providers.engine_timeout() 早就按 ``timeout_<引擎> > timeout`` 取超时，但配置视图
从来不返回这些键、set_web_config 也会丢弃未知键 —— 文档承诺的按引擎超时从来没
生效过（审计 P2-24）。这里用同一份引擎清单把配置透传到 WEB。
"""


def _engine_timeout_value(values: dict, engine: str):
    """单个引擎的超时：没配返回空串（回落到全局 [web] timeout），配了夹在 2..120 秒。"""
    raw = str(cfg_get(values, "web", f"timeout_{engine}", "") or "").strip()
    if not raw:
        return ""
    val = as_int(raw, 0)
    if val <= 0:
        return ""
    return max(2, min(120, val))


def web_cfg(values: dict) -> dict:
    cfg = {
        "enabled": cfg_get(values, "web", "enabled", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine": cfg_get(values, "web", "engine", "bing").strip().lower() or "bing",
        "fallback": cfg_get(values, "web", "fallback", "360").strip().lower(),
        "max_results": as_int(cfg_get(values, "web", "max_results", "5"), 5),
        "scan_pages": as_int(cfg_get(values, "web", "scan_pages", "3"), 3),
        "fetch_pages": as_int(cfg_get(values, "web", "fetch_pages", "2"), 2),
        "fetch_chars": as_int(cfg_get(values, "web", "fetch_chars", "1600"), 1600),
        "max_chars": as_int(cfg_get(values, "web", "max_chars", "8000"), 8000),
        # 搜索总预算：WEB 已登记该键，这里也要下发，否则 ini/控制台改了仍走硬编码 90
        "search_budget": as_int(cfg_get(values, "web", "search_budget", "90"), 90),
        "timeout": as_int(cfg_get(values, "web", "timeout", "15"), 15),
        "block_private": cfg_get(values, "web", "block_private", "true").strip().lower() in ("true", "1", "yes", "on"),
        "render": (cfg_get(values, "web", "render", "auto").strip().lower() or "auto"),
        "render_timeout": as_int(cfg_get(values, "web", "render_timeout", "45"), 45),
        "render_max_kb": as_int(cfg_get(values, "web", "render_max_kb", "4096"), 4096),
        "site_api": cfg_get(values, "web", "site_api", "true").strip().lower() in ("true", "1", "yes", "on"),
        "search_fallback": cfg_get(values, "web", "search_fallback", "true").strip().lower() in ("true", "1", "yes", "on"),
        "use_system_proxy": cfg_get(values, "web", "use_system_proxy", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine_fail_limit": as_int(cfg_get(values, "web", "engine_fail_limit", "2"), 2),
        "engine_cooldown": as_int(cfg_get(values, "web", "engine_cooldown", "300"), 300),
        "jina": cfg_get(values, "web", "jina", "true").strip().lower() in ("true", "1", "yes", "on"),
        "jina_base": cfg_get(values, "web", "jina_base", "https://r.jina.ai/"),
        "searxng": cfg_get(values, "web", "searxng", "").strip(),
        "custom_api": cfg_get(values, "web", "custom_api", "").strip(),
        "custom_api_headers": cfg_get(values, "web", "custom_api_headers", "").strip(),
    }
    for engine in WEB_ENGINE_TIMEOUTS:
        cfg[f"timeout_{engine}"] = _engine_timeout_value(values, engine)
    return cfg


def chat_cfg(values: dict) -> dict:
    threshold = cfg_get(values, "chat", "sum_threshold", "0.75")
    try:
        th = float(threshold)
    except ValueError:
        th = 0.75
    th = min(0.95, max(0.1, th))
    return {
        "summarize": cfg_get(values, "chat", "summarize", "true").strip().lower() in ("true", "1", "yes", "on"),
        "sum_threshold": th,
        "sum_keep": max(1, min(50, as_int(cfg_get(values, "chat", "sum_keep", "4"), 4))),
    }


def tools_state() -> dict:
    values = parse_conf()
    local_tools.set_web_config(web_cfg(values))
    level = cfg_get(values, "tools", "level", "off").strip().lower()
    if level not in local_tools.LEVELS:
        level = "off"
    workspace = cfg_get(values, "tools", "workspace", "") or str(ROOT / "workspace")
    workspace, workspace_note = normalize_workspace(workspace, ROOT, IS_WIN)
    rounds = as_int(cfg_get(values, "tools", "max_rounds", "50"), 50)
    return {
        "level": level,
        "web": web_cfg(parse_conf()),
        "levels": [
            {"id": "off", "label": "关闭"},
            {"id": "read", "label": "只读"},
            {"id": "write", "label": "工作区可写"},
            {"id": "full", "label": "完全访问"},
        ],
        "workspace": workspace,
        "workspace_note": workspace_note,
        "max_rounds": rounds,
        "tools": local_tools.catalog(level),
    }
