# -*- coding: utf-8 -*-
"""AppContainer 资源回收：单条 profile 清理、汇总统计与一次性 cleanup_all。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from .win_alias import _alias_root, _list_alias_junctions, _remove_alias
from .win_profiles import (
    STATE_FILE,
    _PROFILES,
    _PROFILE_LOCK,
    _TLH_PREFIXES,
    _alias_path,
    _dedup_paths,
    _delete_profile,
    _forget_created,
    _is_tlh_record,
    _mapping_monikers,
    _panel_acl_targets,
    _read_state_file,
    _record_acl_targets,
    _remove_sid_ace,
    _shared_acl_targets,
    _state_mark_error,
    _state_remove_matching,
)

def _cleanup_record(rec: Mapping[str, Any], *, extra_targets: list[str] | None = None,
                    prune_state: bool = True, delete_alias: bool = True,
                    state_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """回收一条 profile：显式 ACE -> 别名 junction -> AppContainer profile -> 状态记录。

    只有 ACE 全部移除成功、别名确实删掉、profile 也确实删除后，才从状态文件删掉这条
    记录。任一步失败都保留记录（写 last_error）供下次启动/退出重试 —— 账本丢了，
    残留的显式 ACE 就再也定位不到 SID。
    """
    name = str(rec.get("name") or "")
    sid = str(rec.get("sid") or "")
    ws = str(rec.get("workspace") or "")
    alias = str(rec.get("alias") or "")
    if not alias and ws and not rec.get("no_alias"):
        try:
            alias = str(_alias_path(os.path.normcase(os.path.abspath(ws))))
        except Exception:  # noqa: BLE001
            alias = ""
    targets = _record_acl_targets(rec, extra_targets)

    errors: list[str] = []
    ace_ok = 0
    ace_errors = 0
    if sid:
        for target in targets:
            ok, err = _remove_sid_ace(target, sid)
            if ok:
                ace_ok += 1
            else:
                ace_errors += 1
                errors.append(err)

    alias_existed = bool(alias) and os.path.lexists(alias)
    alias_removed = False
    alias_failed = False
    if delete_alias and alias:
        alias_err = ""
        try:
            alias_removed, alias_err = _remove_alias(alias)
        except Exception as exc:  # noqa: BLE001
            alias_removed = False
            alias_err = f"删除别名异常（{alias}）：{type(exc).__name__}: {exc}"
        if alias_err:
            errors.append(alias_err)
        if alias_err or (alias_existed and not alias_removed):
            alias_failed = True
            if not alias_err:
                errors.append(f"删除别名失败（{alias}）：路径仍存在")

    profile_deleted = True
    if name:
        try:
            profile_deleted, err = _delete_profile(name, sid)
        except Exception as exc:  # noqa: BLE001
            profile_deleted = False
            err = f"删除 profile 异常（{name}）：{type(exc).__name__}: {exc}"
        if err:
            errors.append(err)

    cleanup_failed = bool(ace_errors or alias_failed or not profile_deleted)
    state_removed = 0
    state_kept = False
    if prune_state and (name or sid):
        if cleanup_failed:
            # 账本不能丢：保留记录并记下最后一次错误，下次 cleanup / 启动清理再试。
            state_kept = True
            try:
                _state_mark_error(names={name} if name else set(),
                                  sids={sid} if sid else set(),
                                  error="；".join(errors) or "cleanup failed",
                                  path=state_path)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"更新状态文件失败：{type(exc).__name__}: {exc}")
        else:
            try:
                state_removed = _state_remove_matching(
                    names={name} if name else set(), sids={sid} if sid else set(),
                    path=state_path)
            except Exception as exc:  # noqa: BLE001
                state_kept = True
                errors.append(f"更新状态文件失败：{type(exc).__name__}: {exc}")

    if not cleanup_failed:
        _forget_created(name)
    return {
        "name": name, "sid": sid,
        "acl_targets": len(targets), "ace_ok": ace_ok, "ace_errors": ace_errors,
        "alias_existed": alias_existed, "alias_removed": alias_removed,
        "profile_deleted": bool(profile_deleted), "state_removed": state_removed,
        "state_kept": state_kept,
        "errors": errors,
    }


_SUMMARY_KEYS = ("profiles", "profiles_deleted", "profiles_failed", "aliases",
                 "aliases_removed", "ace_targets", "ace_ok", "ace_errors",
                 "state_entries_removed", "state_kept")


def _empty_summary() -> dict[str, Any]:
    out: dict[str, Any] = {key: 0 for key in _SUMMARY_KEYS}
    out["errors"] = []
    return out


def _summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    out = _empty_summary()
    out["profiles"] = len(results)
    for rec in results:
        if rec.get("profile_deleted"):
            out["profiles_deleted"] += 1
        else:
            out["profiles_failed"] += 1
        if rec.get("alias_existed"):
            out["aliases"] += 1
        if rec.get("alias_removed"):
            out["aliases_removed"] += 1
        out["ace_targets"] += int(rec.get("acl_targets") or 0)
        out["ace_ok"] += int(rec.get("ace_ok") or 0)
        out["ace_errors"] += int(rec.get("ace_errors") or 0)
        out["state_entries_removed"] += int(rec.get("state_removed") or 0)
        if rec.get("state_kept"):
            out["state_kept"] += 1
        out["errors"].extend(rec.get("errors") or [])
    return out


def _merge_summaries(*items: Mapping[str, Any]) -> dict[str, Any]:
    out = _empty_summary()
    for item in items:
        for key in _SUMMARY_KEYS:
            out[key] += int(item.get(key) or 0)
        out["errors"].extend(item.get("errors") or [])
    return out


def _failed_record(rec: Mapping[str, Any], exc: BaseException) -> dict[str, Any]:
    return {
        "name": str(rec.get("name") or ""), "sid": str(rec.get("sid") or ""),
        "acl_targets": 0, "ace_ok": 0, "ace_errors": 0,
        "alias_existed": False, "alias_removed": False,
        "profile_deleted": False, "state_removed": 0, "state_kept": False,
        "errors": [f"清理 profile 失败（{rec.get('name')}）：{type(exc).__name__}: {exc}"],
    }


def _as_paths(value: Any) -> list[str]:
    """把单个路径或可迭代路径统一成字符串列表；空值返回 []。"""
    if not value:
        return []
    if isinstance(value, (str, os.PathLike)):
        value = [value]
    out: list[str] = []
    try:
        for item in value:
            if item:
                out.append(str(item))
    except TypeError:
        return []
    return out


def _empty_all_stats(dry_run: bool) -> dict[str, Any]:
    return {
        "dry_run": bool(dry_run),
        "profiles": 0, "sids": 0,
        "profiles_deleted": 0, "profiles_failed": 0,
        "junctions": 0, "junctions_removed": 0, "junctions_failed": 0,
        "ace_targets": 0, "ace_ok": 0, "ace_errors": 0,
        "state_entries_removed": 0,
        "alias_root_removed": False,
        "profile_names": [], "junction_names": [],
        "remaining_tlh_profiles": None, "remaining_junctions": None,
        "errors": [],
    }


def cleanup_all(extra_dirs: Any = None, extra_workspaces: Any = None, *,
                extra_panels: Any = None, extra_state_files: Any = None,
                dry_run: bool = False) -> dict[str, Any]:
    """一次性清理本机所有历史 TLH AppContainer 资源（部署/运维用，不自动调用）。

    识别口径：只认注册表 Mappings 里 Moniker 以 tlhsandbox/tlhprobe 开头的
    profile，以及本安装状态文件里的 TLH 记录。只移除这些 TLH SID 的显式 ACE
    并删除它们的 profile / ``C:\\TLH-Sandbox`` 下的 junction；不触碰其它
    AppContainer SID、DSH 的 ``S-1-4-*`` 或 Everyone deny。

    - ``extra_dirs`` / ``extra_workspaces``：额外需要移除 TLH SID ACE 的路径
      （不递归；路径不存在则跳过），用于覆盖 DSH 工作区链等历史授权点。
    - ``extra_panels``：其它安装的 panel 目录（自动展开 panel 根、panel/core、
      panel/*.py）；清理 live 安装时传入 ``D:\\llama.cpp\\panel``。
    - ``extra_state_files``：其它安装的状态文件（例如 live 的
      ``panel/data/sandbox-profiles.json``），用于同步删掉其中的记录。
    - ``dry_run=True``：只读扫描并返回统计，不删任何 ACL/别名/profile/状态记录。
    """
    stats = _empty_all_stats(dry_run)
    errors: list[str] = stats["errors"]
    try:
        mappings = _mapping_monikers()
        records: dict[str, dict[str, str]] = {}
        all_names: set[str] = set()
        for sid, moniker in sorted(mappings.items()):
            if str(moniker).lower().startswith(_TLH_PREFIXES):
                records[sid] = {"name": moniker, "sid": sid, "workspace": "", "alias": ""}
                all_names.add(moniker)

        state_paths: list[Path] = [Path(STATE_FILE)]
        for raw in _as_paths(extra_state_files):
            candidate = Path(raw)
            if all(os.path.normcase(os.path.abspath(str(candidate))) !=
                   os.path.normcase(os.path.abspath(str(existing)))
                   for existing in state_paths):
                state_paths.append(candidate)
        state_records: list[dict[str, Any]] = []
        for path in state_paths:
            for key, rec in _read_state_file(path).items():
                item = dict(rec)
                item.setdefault("name", key)
                if not _is_tlh_record(item, mappings):
                    continue
                state_records.append(item)
                rname = str(item.get("name") or key)
                if rname:
                    all_names.add(rname)
                sid = str(item.get("sid") or "")
                if not sid:
                    continue
                current = records.get(sid)
                if current is None:
                    records[sid] = {
                        "name": rname or sid, "sid": sid,
                        "workspace": str(item.get("workspace") or ""),
                        "alias": str(item.get("alias") or ""),
                    }
                else:
                    if not current.get("workspace"):
                        current["workspace"] = str(item.get("workspace") or "")
                    if not current.get("alias"):
                        current["alias"] = str(item.get("alias") or "")

        junctions = _list_alias_junctions()
        common_extra: list[str] = []
        for _link, target in junctions:
            if target and os.path.lexists(target):
                common_extra.append(target)
        for item in state_records:
            for key in ("workspace", "alias"):
                raw = str(item.get(key) or "")
                if raw and os.path.lexists(raw):
                    common_extra.append(raw)
        for panel in _as_paths(extra_panels):
            common_extra.extend(_panel_acl_targets(Path(panel)))
        for raw in _as_paths(extra_dirs):
            if os.path.lexists(raw):
                common_extra.append(raw)
        for raw in _as_paths(extra_workspaces):
            if os.path.lexists(raw):
                common_extra.append(raw)
        common_extra = _dedup_paths(common_extra)

        stats["profiles"] = len(records)
        stats["sids"] = len(records)
        stats["junctions"] = len(junctions)
        stats["profile_names"] = sorted({r["name"] for r in records.values() if r.get("name")})
        stats["junction_names"] = [Path(link).name for link, _target in junctions]

        if dry_run:
            # 只读：只预算每条记录要处理的 ACE 目标数，不调用 icacls、不删除。
            stats["ace_targets"] = sum(
                len(_record_acl_targets(rec, common_extra)) for rec in records.values())
            stats["remaining_tlh_profiles"] = sum(
                1 for moniker in _mapping_monikers().values()
                if str(moniker).lower().startswith(_TLH_PREFIXES))
            stats["remaining_junctions"] = len(_list_alias_junctions())
            return stats

        results: list[dict[str, Any]] = []
        for rec in records.values():
            try:
                results.append(_cleanup_record(
                    rec, extra_targets=common_extra, prune_state=False,
                    delete_alias=False))
            except Exception as exc:  # noqa: BLE001
                failed = _failed_record(rec, exc)
                results.append(failed)
                errors.extend(failed["errors"])
        stats["profiles_deleted"] = sum(1 for r in results if r.get("profile_deleted"))
        stats["profiles_failed"] = sum(1 for r in results if not r.get("profile_deleted"))
        stats["ace_targets"] = sum(int(r.get("acl_targets") or 0) for r in results)
        stats["ace_ok"] = sum(int(r.get("ace_ok") or 0) for r in results)
        stats["ace_errors"] = sum(int(r.get("ace_errors") or 0) for r in results)
        for rec_result in results:
            errors.extend(rec_result.get("errors") or [])

        failed_links: set[str] = set()
        for link, _target in junctions:
            try:
                removed, err = _remove_alias(link)
            except Exception as exc:  # noqa: BLE001
                removed = False
                err = f"删除别名异常（{link}）：{type(exc).__name__}: {exc}"
            if err:
                errors.append(err)
            if removed:
                stats["junctions_removed"] += 1
            elif os.path.lexists(link):
                stats["junctions_failed"] += 1
                failed_links.add(os.path.normcase(os.path.abspath(str(link))))

        root = _alias_root()
        try:
            if root.is_dir() and not any(root.iterdir()):
                os.rmdir(root)
                stats["alias_root_removed"] = True
        except OSError as exc:
            errors.append(f"删除空别名根失败（{root}）：{exc}")

        # 只从状态账本删掉「确实清干净」的记录；ACE/别名/profile 任一步失败就保留
        # 记录并写 last_error，避免像旧实现那样把唯一能定位 SID 的账本删掉。
        clean_names: set[str] = set()
        clean_sids: set[str] = set()
        kept_names: set[str] = set()
        kept_sids: set[str] = set()
        for rec, res in zip(records.values(), results, strict=False):
            rname = str(rec.get("name") or "")
            rsid = str(rec.get("sid") or "")
            alias_key = ""
            if rec.get("alias"):
                alias_key = os.path.normcase(os.path.abspath(str(rec.get("alias"))))
            failed = (bool(res.get("errors")) or not res.get("profile_deleted")
                      or bool(alias_key and alias_key in failed_links))
            if failed:
                if rname:
                    kept_names.add(rname)
                if rsid:
                    kept_sids.add(rsid)
            else:
                if rname:
                    clean_names.add(rname)
                if rsid:
                    clean_sids.add(rsid)

        removed_state = 0
        for path in state_paths:
            if not path.exists():
                continue
            removed_state += _state_remove_matching(
                names=clean_names, sids=clean_sids, path=path)
            if kept_names or kept_sids:
                try:
                    _state_mark_error(names=kept_names, sids=kept_sids,
                                      error="；".join(errors) or "cleanup failed",
                                      path=path)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"更新状态文件失败（{path}）：{type(exc).__name__}: {exc}")
        stats["state_entries_removed"] = removed_state

        with _PROFILE_LOCK:
            _PROFILES.clear()

        stats["remaining_tlh_profiles"] = sum(
            1 for moniker in _mapping_monikers().values()
            if str(moniker).lower().startswith(_TLH_PREFIXES))
        stats["remaining_junctions"] = len(_list_alias_junctions())
        return stats
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cleanup_all 失败：{type(exc).__name__}: {exc}")
        return stats
