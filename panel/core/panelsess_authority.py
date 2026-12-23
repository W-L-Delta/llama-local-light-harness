# -*- coding: utf-8 -*-
"""会话权限 / 工作区权威字段的收口逻辑。

`/api/sessions` 只承载界面状态：会话权限、工作区目录与总工作区必须走受校验的专用接口。
这里集中实现 uiOnly 合并、完整保存夹取、专用写入三个入口，供 `core.panelsess` 转出与
`api.post_session_authority` 调用；路径判断复用 `core.workspaceroots` 的字符串语义。
"""
from __future__ import annotations

import json

from core import workspaceroots as wsr

PERM_RANK = {"off": 0, "read": 1, "write": 2, "full": 3}
DEFAULT_WS_NAME = "工作区"
_NEW_CONV_SERVER_KEYS = ("perm", "toolsSig", "toolsNotice", "summaryMeta", "summaryHistory")


def _ps():
    """延迟导入会话存储模块。

    `core.panelsess` 末尾 re-export 本模块；这里若在顶层反向 import 会构成循环
    （先导入本模块时 `panelsess` 尚未执行完就回头取本模块符号）。各入口按需取即可。
    """
    from core import panelsess

    return panelsess


def _disk_state() -> dict:
    ps = _ps()
    data = ps.load_sessions()
    return data if isinstance(data, dict) else {}


def _default_workspace() -> str:
    """默认工作区（[tools] workspace）；配置读不出来时按空处理（只少一条允许来源）。"""
    ps = _ps()
    try:
        return str((ps.tools_state() or {}).get("workspace") or "").strip()
    except Exception:  # noqa: BLE001 - 配置异常不放大成 500
        return ""


def _new_folder_allowed(folder, root: str, default_ws: str) -> bool:
    """新工作区目录：词法在总工作区/默认工作区内；目录已存在时还要真实路径也在里面。

    真实路径这道检查挡住「总工作区里的符号链接指向外部」；不存在的假路径（单测用）只做
    词法判断。短路径/符号链接写法差异由 `is_under_resolved` 兜底。
    """
    if not (wsr.is_under_resolved(folder, root) or wsr.is_under_resolved(folder, default_ws)):
        return False
    if wsr.existing_dir(folder):
        rf = wsr.real_path(folder)
        roots = [wsr.real_path(root)] if root else []
        if default_ws:
            roots.append(wsr.real_path(default_ws))
        if rf and not any(r and wsr.is_under(rf, r) for r in roots if r):
            return False
    return True


def _merge_settings(payload: dict, disk_settings: dict) -> None:
    """settings 合并：磁盘兜底 + 客户端覆盖；但 rootWorkspace 只能由专用接口改。"""
    incoming = payload.get("settings")
    merged = dict(disk_settings)
    if isinstance(incoming, dict):
        merged.update(incoming)
    if "rootWorkspace" in disk_settings:
        merged["rootWorkspace"] = disk_settings["rootWorkspace"]
    else:
        merged.pop("rootWorkspace", None)
    payload["settings"] = merged


def _index_maps(data: dict):
    ws_by_id: dict[str, dict] = {}
    convs: dict[str, dict] = {}
    for workspace in data.get("workspaces") or []:
        if not isinstance(workspace, dict):
            continue
        ws_by_id[str(workspace.get("id") or "")] = workspace
        for conv in workspace.get("convs") or []:
            if isinstance(conv, dict) and conv.get("id"):
                convs[str(conv.get("id"))] = conv
    return ws_by_id, convs


def _restore_summary_meta(conv: dict, old: dict | None) -> None:
    """摘要记录/历史只认磁盘：有则覆盖客户端值，旧会话没有就不带。"""
    old = old if isinstance(old, dict) else {}
    meta = old.get("summaryMeta")
    if isinstance(meta, dict):
        conv["summaryMeta"] = meta
    else:
        conv.pop("summaryMeta", None)
    history = old.get("summaryHistory")
    if isinstance(history, list):
        conv["summaryHistory"] = history
    else:
        conv.pop("summaryHistory", None)


def _merge_conv(conv: dict, old: dict) -> None:
    """已有会话：消息/摘要/标题沿用既有规则，权限/工具签名/摘要记录强制用磁盘值。"""
    conv["messages"] = old.get("messages") or []
    conv["summary"] = old.get("summary") or ""
    conv["summaryUpTo"] = old.get("summaryUpTo") or 0
    _restore_summary_meta(conv, old)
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
    if "perm" in old:
        conv["perm"] = old.get("perm")
    else:
        conv.pop("perm", None)
    old_title = str(old.get("title") or "").strip()
    new_title = str(conv.get("title") or "").strip()
    if old_title and old_title != "新会话" and new_title in ("", "新会话"):
        conv["title"] = old.get("title")


def merge_ui_state(payload: dict) -> dict:
    """浏览器 uiOnly 保存只提交界面状态：权限/工作区/总工作区保留磁盘权威值。

    - 已有会话：`perm`、`toolsSig`、`toolsNotice` 用磁盘值；消息/摘要/标题规则不变。
    - 新会话：丢弃客户端提交的 `perm` 与工具签名，让推导回落到默认档位/卡上限。
    - 已有工作区：`folder`/`legacy` 不可改，只允许改名；缺省即删除（现有删除按钮语义）。
    - 新工作区：`folder` 必须在磁盘总工作区或默认工作区内，否则连同其会话一起丢弃。
    - `settings.rootWorkspace` 保留磁盘值，其它设置键照旧合并。
    """
    if not isinstance(payload, dict):
        return payload
    data = _disk_state()
    disk_settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    _merge_settings(payload, disk_settings)
    root = str(disk_settings.get("rootWorkspace") or "").strip()
    disk_ws, disk_convs = _index_maps(data)
    default_ws = ""
    out: list[dict] = []
    for workspace in payload.get("workspaces") or []:
        if not isinstance(workspace, dict):
            continue
        old_ws = disk_ws.get(str(workspace.get("id") or ""))
        if old_ws is not None:
            if "folder" in old_ws:
                workspace["folder"] = old_ws.get("folder")
            else:
                workspace.pop("folder", None)
            if old_ws.get("legacy"):
                workspace["legacy"] = True
            else:
                workspace.pop("legacy", None)
        else:
            folder = str(workspace.get("folder") or "").strip()
            if not folder:
                continue
            if not default_ws:
                default_ws = _default_workspace()
            if not _new_folder_allowed(folder, root, default_ws):
                continue
        out.append(workspace)
    payload["workspaces"] = out
    for workspace in out:
        for conv in workspace.get("convs") or []:
            if not isinstance(conv, dict):
                continue
            old = disk_convs.get(str(conv.get("id") or ""))
            if old is None:
                for key in _NEW_CONV_SERVER_KEYS:
                    conv.pop(key, None)
            else:
                _merge_conv(conv, old)
    return payload


def set_conv_perm(conv_id: str, perm: str) -> bool:
    """只改会话权限：原子写索引、刷新指纹，**不动** `updatedAt` 与消息文件。

    不 bump `updatedAt` 是为了避免浏览器下一次 uiOnly 保存撞 CAS 409 而重载回旧权限。
    """
    ps = _ps()
    cid = str(conv_id or "").strip()
    if not cid or not ps._valid_id(cid) or perm not in PERM_RANK:
        return False
    with ps._SESS_LOCK:
        try:
            raw = ps._read_json(ps.SESS_FILE) if ps.SESS_FILE.exists() else None
        except ps.CorruptJSON:
            return False
        if not isinstance(raw, dict):
            return False
        meta = ps._find_conv_meta(raw, cid)
        if meta is None:
            return False
        if str(meta.get("perm") or "") == perm:
            return True
        meta["perm"] = perm
        ps._atomic_write(ps.SESS_FILE, json.dumps(raw, ensure_ascii=False, indent=1))
        ps._INDEX_FP = ps._index_fingerprint(raw)
        return True


def _safe_folder(raw) -> str:
    return raw.strip() if isinstance(raw, str) else ""


def apply_workspaces(payload: dict) -> dict:
    """总工作区与工作区目录的受校验写入（`POST /api/workspaces`）。

    校验全部通过后才写索引；不更新 `updatedAt`、不改已有会话与消息文件。
    """
    ps = _ps()
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是 JSON 对象")
    has_root = "rootWorkspace" in payload
    has_ws = "workspaces" in payload
    if not has_root and not has_ws:
        raise ValueError("缺少要保存的内容：rootWorkspace / workspaces")
    if has_ws and not isinstance(payload.get("workspaces"), list):
        raise ValueError("workspaces 必须是数组")
    new_root = ""
    if has_root:
        raw_root = payload.get("rootWorkspace")
        new_root = raw_root.strip() if isinstance(raw_root, str) else ""
        problem = wsr.root_problem(new_root)
        if problem:
            raise ValueError(problem)

    with ps._SESS_LOCK:
        index = ps.load_index()
        if index is None:
            if ps.SESS_FILE.exists():
                raise ValueError("会话索引不可用，无法保存工作区")
            index = {"v": ps.SESS_VERSION, "settings": {}, "workspaces": [],
                     "activeWs": None, "activeConv": None, "updatedAt": 0}
        if not isinstance(index, dict):
            raise ValueError("会话索引不可用，无法保存工作区")
        settings = index.get("settings")
        if not isinstance(settings, dict):
            settings = {}
            index["settings"] = settings
        disk_root = str(settings.get("rootWorkspace") or "").strip()
        eff_root = new_root if has_root else disk_root
        disk_ws, _ = _index_maps(index)
        default_ws = _default_workspace()
        real_root = wsr.real_path(eff_root) if eff_root else ""
        real_default = wsr.real_path(default_ws) if default_ws else ""
        planned: list[tuple[str, str, bool, str, dict | None]] = []
        items = payload.get("workspaces") if has_ws else []
        for item in items or []:
            if not isinstance(item, dict):
                raise ValueError("workspaces 的每一项必须是对象")
            wid = str(item.get("id") or "").strip()
            if not wid:
                raise ValueError("工作区 id 不能为空")
            if len(wid) > 128 or "\x00" in wid:
                raise ValueError("工作区 id 不合法")
            folder = _safe_folder(item.get("folder"))
            if not folder:
                raise ValueError("工作区目录不能为空")
            if not wsr.is_abs_path(folder):
                raise ValueError(f"工作区目录必须是绝对路径：{folder}")
            old = disk_ws.get(wid)
            old_folder = str((old or {}).get("folder") or "").strip()
            same = bool(old is not None and wsr.same_path_resolved(folder, old_folder))
            in_root = wsr.is_under_resolved(folder, eff_root)
            in_default = wsr.is_under_resolved(folder, default_ws)
            if same:
                legacy = bool(item.get("legacy")) if (in_root or in_default) else True
            else:
                if not wsr.existing_dir(folder):
                    raise ValueError(f"工作区目录不存在或不是目录：{folder}")
                if not (in_root or in_default):
                    raise ValueError(
                        f"工作区目录必须在总工作区「{eff_root or '未设置'}」或默认工作区内：{folder}")
                real_folder = wsr.real_path(folder)
                if not (wsr.is_under(real_folder, real_root) or wsr.is_under(real_folder, real_default)):
                    raise ValueError(f"工作区目录经链接解析后不在允许范围内：{folder}")
                legacy = bool(item.get("legacy"))
            name = str(item.get("name") or "").strip()
            planned.append((wid, folder, legacy, name, old))

        for wid, folder, legacy, name, old in planned:
            if old is not None:
                old["folder"] = folder
                old["legacy"] = legacy
                if name:
                    old["name"] = name
            else:
                index.setdefault("workspaces", []).append({
                    "id": wid, "name": name or DEFAULT_WS_NAME,
                    "folder": folder, "legacy": legacy, "convs": [],
                })
        if has_root:
            # 只改总工作区时：没被本次列表覆盖的旧目录立即按旧路径保留，避免在新根
            # 落盘与迁移请求之间的窗口里被白名单拒绝；随后的迁移可再把它改回非 legacy。
            touched = {wid for wid, _folder, _legacy, _name, old in planned if old is not None}
            for workspace in index.get("workspaces") or []:
                if not isinstance(workspace, dict):
                    continue
                wid = str(workspace.get("id") or "")
                if wid in touched:
                    continue
                folder = str(workspace.get("folder") or "").strip()
                if folder and not (wsr.is_under_resolved(folder, new_root)
                                   or wsr.is_under_resolved(folder, default_ws)):
                    workspace["legacy"] = True
            settings["rootWorkspace"] = new_root
        ps._atomic_write(ps.SESS_FILE, json.dumps(index, ensure_ascii=False, indent=1))
        ps._INDEX_FP = ps._index_fingerprint(index)
        return {
            "ok": True,
            "rootWorkspace": str(settings.get("rootWorkspace") or ""),
            "workspaces": [
                {"id": str(w.get("id") or ""), "name": str(w.get("name") or ""),
                 "folder": str(w.get("folder") or ""), "legacy": bool(w.get("legacy"))}
                for w in index.get("workspaces") or [] if isinstance(w, dict)
            ],
        }


def _clamp_perm(conv: dict, old: dict | None) -> None:
    """完整保存里的会话权限：非法值 → off，合法值夹到该会话模型卡上限。"""
    if "perm" not in conv:
        return
    raw = conv.get("perm")
    if raw is None or str(raw).strip() == "":
        return
    value = str(raw).strip().lower()
    model = str(conv.get("model") or (old or {}).get("model") or "").strip()
    ceiling = "off"
    try:
        from agent import view as agent_view

        ceiling = agent_view.ceiling_for_model(model)
    except Exception:  # noqa: BLE001 - 卡解析失败按最严上限处理
        ceiling = "off"
    if value not in PERM_RANK:
        conv["perm"] = "off"
        return
    if PERM_RANK[value] > PERM_RANK.get(str(ceiling or "off"), 0):
        conv["perm"] = ceiling if ceiling in PERM_RANK else "off"
    else:
        conv["perm"] = value


def sanitize_sessions_payload(payload: dict) -> dict:
    """非 uiOnly 的完整保存：权限夹到卡上限，工作区根/目录按白名单收口。

    消息、摘要、标题仍按客户端原样保留（完整保存语义）；`rootWorkspace` 只认磁盘值；
    `summaryMeta` / `summaryHistory` 只认磁盘（客户端值丢弃，旧会话没有就不带）。
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("workspaces"), list):
        return payload
    if not isinstance(payload.get("settings"), dict) and not any(
            isinstance(w, dict) for w in payload["workspaces"]):
        return payload
    data = _disk_state()
    disk_settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    _merge_settings(payload, disk_settings)
    root = str(disk_settings.get("rootWorkspace") or "").strip()
    disk_ws, disk_convs = _index_maps(data)
    default_ws = ""
    out: list[dict] = []
    for workspace in payload["workspaces"]:
        if not isinstance(workspace, dict):
            continue
        old_ws = disk_ws.get(str(workspace.get("id") or ""))
        folder = _safe_folder(workspace.get("folder"))
        if old_ws is None:
            if not default_ws:
                default_ws = _default_workspace()
            if not (folder and wsr.is_abs_path(folder)
                    and _new_folder_allowed(folder, root, default_ws)):
                continue
            out.append(workspace)
            continue
        old_folder = str(old_ws.get("folder") or "").strip()
        same = (wsr.same_path_resolved(folder, old_folder)
                if folder and old_folder else (not folder and not old_folder))
        if not default_ws:
            default_ws = _default_workspace()
        allowed = bool(folder) and wsr.is_abs_path(folder) and _new_folder_allowed(
            folder, root, default_ws)
        moved = (not same) and allowed
        if same or not allowed:
            if "folder" in old_ws:
                workspace["folder"] = old_ws.get("folder")
            else:
                workspace.pop("folder", None)
            final = old_folder
        else:
            workspace["folder"] = folder
            final = folder
        in_roots = bool(final) and (
            wsr.is_under_resolved(final, root) or wsr.is_under_resolved(final, default_ws))
        if final and not in_roots:
            workspace["legacy"] = True
        elif moved and "legacy" in workspace:
            workspace["legacy"] = bool(workspace.get("legacy"))
        else:
            workspace["legacy"] = bool(old_ws.get("legacy"))
        out.append(workspace)
    payload["workspaces"] = out
    for workspace in out:
        for conv in workspace.get("convs") or []:
            if isinstance(conv, dict):
                old = disk_convs.get(str(conv.get("id") or ""))
                _clamp_perm(conv, old)
                _restore_summary_meta(conv, old)
    return payload
