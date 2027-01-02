# -*- coding: utf-8 -*-
"""AppContainer profile 记录与状态：本进程缓存、状态文件、注册表查询、授权/回收基础件。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import winreg
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .contract import SandboxError
from .win_alias import _alias_path, _alias_root, _ensure_alias
from .win_api import CREATE_NO_WINDOW, PANEL_DIR, _grant, _icacls, _profile_sid, _userenv

@dataclass(frozen=True)
class _Profile:
    name: str
    sid: str
    workspace: str
    alias: str


_PROFILE_LOCK = threading.Lock()
_PROFILES: dict[str, _Profile] = {}

# 本安装自己的沙箱资源账本（记录本安装创建过的 profile/SID/别名/工作区）。
# 用来在启动/退出/测试 teardown 时只回收「本安装」的资源，不碰注册表里其它
# 安装的 TLH profile，也不碰 DSH 或其它 AppContainer profile。
# 写入失败只是丢记录（由进程内 _PROFILES 兜底），绝不阻塞沙箱运行。
STATE_VERSION = 1
_PROFILE_PREFIX = "TLHSandbox"
_TLH_PREFIXES = ("tlhsandbox", "tlhprobe")
_REG_MAPPINGS = (
    r"Software\Classes\Local Settings\Software\Microsoft\Windows"
    r"\CurrentVersion\AppContainer\Mappings"
)


def _state_path() -> Path:
    data = os.environ.get("LLAMA_PANEL_DATA") or str(PANEL_DIR / "data")
    return Path(data) / "sandbox-profiles.json"


# 测试可临时覆盖 STATE_FILE 到临时目录，避免读写真实安装的状态文件。
STATE_FILE = _state_path()
_STATE_LOCK = threading.Lock()

# 最近创建的 profile 可能仍被另一个 TLH 面板/测试使用，cleanup_stale 保守跳过。
RECENT_PROFILE_SECONDS = 600.0
# 本进程创建过的 profile 名（小写）：即使刚建也允许本进程清理（重试/重启语义）。
_CREATED_NAMES: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _mark_created(name: str) -> None:
    text = str(name or "").strip().lower()
    if text:
        _CREATED_NAMES.add(text)


def _forget_created(name: str) -> None:
    _CREATED_NAMES.discard(str(name or "").strip().lower())


def _owned_names() -> set[str]:
    return set(_CREATED_NAMES)


def _pid_alive(pid: int) -> bool:
    """best-effort 判断 pid 是否仍存活（只用于跳过其它进程可能仍在用的 profile）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or pid == os.getpid():
        return pid == os.getpid()
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                               ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            handle = k32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return int(code.value) == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - 判定失败按已退出处理，不阻塞清理
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _record_created_ts(rec: Mapping[str, Any]) -> float | None:
    raw = rec.get("created")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _recent_alias(alias: str, now: float, recent_seconds: float) -> bool:
    """别名 junction 的 lstat mtime 落在最近窗口内（近似创建时间）。"""
    if not alias:
        return False
    try:
        mtime = os.lstat(str(alias)).st_mtime
    except OSError:
        return False
    return 0 <= now - mtime <= recent_seconds


def _skip_stale_profile(*, name: str, sid: str, rec: Mapping[str, Any] | None,
                        alias: str, now: float, recent_seconds: float,
                        active_names: Any, active_sids: Any, owned_names: Any,
                        pid_alive: Any = None) -> str:
    """cleanup_stale 的保守过滤：返回非空跳过原因；空字符串表示可以清理。

    跳过：本进程 ``_PROFILES`` 活跃的、其它存活进程拥有的、近期创建且非本进程创建的。
    旧格式/无时间信息的状态记录按旧孤儿清理；注册表-only 且无别名时间信息则保守跳过，
    避免删掉另一个进程刚创建、还没写账本/别名的 profile。
    """
    low = str(name or "").lower()
    if low in {str(x).lower() for x in (active_names or ())}:
        return "active"
    if sid and sid in {str(x) for x in (active_sids or ())}:
        return "active"
    if low in {str(x).lower() for x in (owned_names or ())}:
        return ""
    if rec is not None:
        pid = rec.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool) and pid != os.getpid():
            check = pid_alive if pid_alive is not None else _pid_alive
            if check(pid):
                return "owner-alive"
        created = _record_created_ts(rec)
        if created is not None:
            return "recent" if 0 <= now - created <= recent_seconds else ""
        return "recent" if _recent_alias(alias, now, recent_seconds) else ""
    if _recent_alias(alias, now, recent_seconds):
        return "recent"
    return "" if alias else "unknown-age"


def _read_state_file(path: str | os.PathLike[str] | None = None) -> dict[str, dict[str, Any]]:
    """读状态文件；不存在/损坏一律当作空记录（不抛异常）。"""
    p = Path(path) if path is not None else Path(STATE_FILE)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    profiles = raw.get("profiles") if isinstance(raw, dict) else None
    if not isinstance(profiles, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, value in profiles.items():
        if not isinstance(value, dict) or not value.get("sid"):
            continue
        rec = dict(value)
        name = str(rec.get("name") or key)
        rec["name"] = name
        out[name] = rec
    return out


def _write_state_file(profiles: Mapping[str, Mapping[str, Any]],
                      path: str | os.PathLike[str] | None = None) -> bool:
    """原子写状态文件（同目录临时文件 + os.replace）；失败只返回 False。"""
    p = Path(path) if path is not None else Path(STATE_FILE)
    tmp = ""
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(
                {"version": STATE_VERSION, "updated": _now(),
                 "profiles": {str(k): dict(v) for k, v in profiles.items()}},
                fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
        return True
    except Exception:  # noqa: BLE001 - 状态记录失败不能阻塞沙箱
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def _state_add(prof: _Profile) -> bool:
    with _STATE_LOCK:
        records = _read_state_file()
        old = records.get(prof.name) or {}
        records[prof.name] = {
            "name": prof.name,
            "sid": prof.sid,
            "workspace": prof.workspace,
            "alias": prof.alias,
            # 记录授权时的 panel 根：换一个安装/测试数据目录清理时按这条路径撤 ACE，
            # 而不是想当然地清当前进程所在的安装（旧记录没有该键时回退当前 PANEL_DIR）。
            "panel": str(PANEL_DIR),
            "created": old.get("created") or _now(),
            # 创建者进程：cleanup_stale 据此跳过仍存活进程正在用的 profile。
            "pid": os.getpid(),
        }
        return _write_state_file(records)


def _state_add_record(record: Mapping[str, Any], *, mark_created: bool = True) -> bool:
    """写入一条自定义 TLH profile 记录（MCP 沙箱用），保留原创建时间并记当前 pid。"""
    name = str(record.get("name") or "").strip()
    if not name:
        return False
    with _STATE_LOCK:
        records = _read_state_file()
        old = records.get(name) or {}
        item = dict(record)
        item["name"] = name
        item.setdefault("created", old.get("created") or _now())
        item["pid"] = os.getpid()
        records[name] = item
        ok = _write_state_file(records)
    if mark_created:
        _mark_created(name)
    return ok


def _state_mark_error(*, names: set[str], sids: set[str], error: str,
                      path: str | os.PathLike[str] | None = None) -> int:
    """给清理失败的记录写上 last_error/updated 并保留（不删），供下次重试。"""
    if not names and not sids:
        return 0
    lower = {str(n).lower() for n in names if n}
    message = str(error or "cleanup failed")[:500]
    with _STATE_LOCK:
        records = _read_state_file(path)
        changed = 0
        for key, rec in records.items():
            rname = str(rec.get("name") or key)
            rsid = str(rec.get("sid") or "")
            if rname.lower() in lower or (rsid and rsid in sids):
                rec["last_error"] = message
                rec["updated"] = _now()
                changed += 1
        if changed:
            _write_state_file(records, path)
        return changed


def _state_remove_matching(*, names: set[str], sids: set[str],
                           path: str | os.PathLike[str] | None = None) -> int:
    """只从状态文件删掉 name/SID 命中的记录；其它记录原样保留。"""
    if not names and not sids:
        return 0
    lower = {str(n).lower() for n in names if n}
    with _STATE_LOCK:
        records = _read_state_file(path)
        keep: dict[str, dict[str, Any]] = {}
        removed = 0
        for key, rec in records.items():
            rname = str(rec.get("name") or key)
            rsid = str(rec.get("sid") or "")
            if rname.lower() in lower or (rsid and rsid in sids):
                removed += 1
            else:
                keep[key] = rec
        if removed:
            _write_state_file(keep, path)
        return removed


def _mapping_monikers() -> dict[str, str]:
    """读 HKCU AppContainer Mappings：SID -> Moniker。失败返回空 dict。"""
    out: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_MAPPINGS, 0, winreg.KEY_READ) as root:
            index = 0
            while True:
                try:
                    sid = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                moniker = ""
                try:
                    with winreg.OpenKey(root, sid) as sub:
                        moniker, _kind = winreg.QueryValueEx(sub, "Moniker")
                except OSError:
                    pass
                out[str(sid)] = str(moniker or "")
    except OSError:
        pass
    return out


def _tlh_registry_profiles() -> list[dict[str, str]]:
    """注册表里 Moniker 以 tlhsandbox/tlhprobe 开头的 TLH profile（只读）。"""
    out: list[dict[str, str]] = []
    for sid, moniker in sorted(_mapping_monikers().items()):
        if str(moniker).lower().startswith(_TLH_PREFIXES):
            out.append({"name": moniker, "sid": sid, "workspace": "", "alias": ""})
    return out


def _is_tlh_record(rec: Mapping[str, Any], mappings: Mapping[str, str] | None = None) -> bool:
    if str(rec.get("name") or "").lower().startswith(_TLH_PREFIXES):
        return True
    sid = str(rec.get("sid") or "")
    if not sid:
        return False
    if mappings is None:
        mappings = _mapping_monikers()
    return str(mappings.get(sid) or "").lower().startswith(_TLH_PREFIXES)


def _profile_name(workspace: str) -> str:
    key = os.path.normcase(os.path.abspath(workspace))
    return _PROFILE_PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _python_dirs() -> list[str]:
    """运行 worker 所需只读/执行的 Python 目录（去重）。"""
    out: list[str] = []
    seen: set[str] = set()
    for item in (sys.base_prefix, sys.prefix, str(Path(sys.executable).parent)):
        if not item or not os.path.isdir(item):
            continue
        path = os.path.abspath(item)
        key = os.path.normcase(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def _powershell_dirs() -> list[str]:
    """可选 PowerShell 7 安装目录：便携版（LOCALAPPDATA\\Programs）或全机 Program Files。

    只授权固定安装位置，不去授权 WindowsApps/MSIX 包目录。目录不存在就不算。
    AppContainer 默认读不到宿主 LOCALAPPDATA，所以要让 worker 能用 pwsh 必须把
    这个目录加进共享 ACL 授权和 profile 授权；没有安装时返回空、正常回退 5.1。
    """
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA") or ""
    if local:
        candidates.append(Path(local) / "Programs" / "PowerShell" / "7")
    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    candidates.append(Path(program_files) / "PowerShell" / "7")
    out: list[str] = []
    seen: set[str] = set()
    for directory in candidates:
        try:
            if not (directory / "pwsh.exe").is_file():
                continue
        except OSError:
            continue
        path = os.path.abspath(str(directory))
        key = os.path.normcase(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def _dedup_paths(paths: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if not raw:
            continue
        key = os.path.normcase(os.path.abspath(str(raw)))
        if key not in seen:
            seen.add(key)
            out.append(str(raw))
    return out


def _panel_acl_targets(panel: Path) -> list[str]:
    """面板安装目录的授权点：panel 根、panel/core、panel/*.py（icacls 自行展开通配符）。"""
    out: list[str] = []
    if os.path.lexists(panel):
        out.append(str(panel))
    core = panel / "core"
    if core.is_dir():
        out.append(str(core))
    try:
        if any(panel.glob("*.py")):
            out.append(str(panel / "*.py"))
    except OSError:
        pass
    return out


def _shared_acl_targets(*, include_alias_root: bool = True,
                        panel: str | os.PathLike[str] | None = None) -> list[str]:
    """共享授权点：panel 代码目录（可指定历史安装根）、Python 运行时、别名根。"""
    panel_dir = Path(panel) if panel else PANEL_DIR
    targets = _panel_acl_targets(panel_dir)
    targets.extend(_python_dirs())
    for ps_dir in _powershell_dirs():
        targets.append(ps_dir)
    if include_alias_root and os.path.lexists(_alias_root()):
        targets.append(str(_alias_root()))
    return _dedup_paths(targets)


def _ensure_profile(workspace: str) -> _Profile:
    ws = os.path.normcase(os.path.abspath(workspace))
    if not os.path.isdir(ws):
        raise SandboxError(f"沙箱工作区不存在：{workspace}")
    with _PROFILE_LOCK:
        cached = _PROFILES.get(ws)
        if cached is not None:
            return cached
        name = _profile_name(ws)
        sid = _profile_sid(name)
        prof = _Profile(name=name, sid=sid, workspace=ws, alias=str(_alias_path(ws)))
        try:
            # 先记账再授权：授权/别名中途失败、或进程崩溃时都还能按记录回收。
            _state_add(prof)
            _grant(Path(ws), sid, "(OI)(CI)M")
            # Python 运行时只读/执行；旧版 Windows 的 AppContainer 只认 SID ACL。
            for py in _python_dirs():
                _grant(Path(py), sid, "(OI)(CI)(RX)")
            # 可选 PowerShell 7（run_command 优先 pwsh）；宿主 LOCALAPPDATA 在沙箱里被改掉，
            # 不授权的话 worker 里 shutil.which 找不到 pwsh，只能回退 5.1。
            for ps_dir in _powershell_dirs():
                _grant(Path(ps_dir), sid, "(OI)(CI)(RX)")
            # 只读代码：core 目录 + panel 顶层 .py（不授权 data / backups / 配置文件）
            # 顶层 panel 目录只给非继承的读/遍历（import 查找需要），不授权其子项；
            # data / backups / 配置仍然是默认拒绝。
            _grant(PANEL_DIR, sid, "(RX)")
            core_dir = PANEL_DIR / "core"
            if core_dir.is_dir():
                _grant(core_dir, sid, "(OI)(CI)(RX)")
            for py_file in sorted(PANEL_DIR.glob("*.py")):
                _grant(py_file, sid, "(RX)")
            alias = _ensure_alias(ws, sid)
            prof = _Profile(name=name, sid=sid, workspace=ws, alias=alias)
        except Exception:
            # 半成品回收：撤掉这次已建的 profile/别名/ACE，避免失败一次就永久泄漏。
            try:
                from .win_cleanup import _cleanup_record
                _cleanup_record({"name": name, "sid": sid, "workspace": ws,
                                 "alias": str(prof.alias), "panel": str(PANEL_DIR)},
                                prune_state=True, delete_alias=True)
            except Exception:  # noqa: BLE001
                pass
            raise
        _PROFILES[ws] = prof
        _mark_created(name)
        return prof


def _remove_sid_ace(path: str, sid: str) -> tuple[bool, str]:
    """从单个路径移除该 SID 的显式 ACE（icacls /remove:g，不带 /T）。

    对显式 (OI)(CI) 授权的目录，去掉父目录的 ACE 后 Windows 会自动重算子项
    继承 ACE；ACE 本来不存在时 icacls 也返回 0。成功返回 (True, "")。
    """
    try:
        r = subprocess.run(
            [_icacls(), str(path), "/remove:g", f"*{sid}", "/C", "/Q"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, creationflags=CREATE_NO_WINDOW)
    except Exception as exc:  # noqa: BLE001
        return False, f"移除 ACL 失败（{path} / {sid}）：{exc}"
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()[-200:]
        return False, (f"移除 ACL 失败（{path} / {sid}，exit {r.returncode}）："
                       f"{detail or 'icacls failed'}")
    return True, ""


def _delete_profile(name: str, sid: str) -> tuple[bool, str]:
    """删除 AppContainer profile；以注册表映射是否消失为准（本来就不存在算成功）。"""
    err = ""
    try:
        hr = _userenv.DeleteAppContainerProfile(name)
        unsigned = int(hr) & 0xFFFFFFFF
        if unsigned != 0:
            err = f"DeleteAppContainerProfile({name}) 失败：HRESULT=0x{unsigned:08x}"
    except Exception as exc:  # noqa: BLE001
        err = f"DeleteAppContainerProfile({name}) 异常：{exc}"
    present = bool(sid) and sid in _mapping_monikers()
    if present:
        return False, err or f"profile 仍在注册表映射中：{sid}"
    return True, ""


def _record_acl_targets(rec: Mapping[str, Any],
                        extra_targets: list[str] | None = None) -> list[str]:
    """一条 profile 记录要撤 ACE 的路径：workspace、alias、共享目录、额外路径。

    共享授权点优先按记录里的 ``panel``（授权时的 panel 根）展开；旧记录没有这个
    键才回退到当前进程的 PANEL_DIR。Python/PowerShell 运行时与别名根仍是共享目标。
    """
    ws = str(rec.get("workspace") or "")
    alias = str(rec.get("alias") or "")
    if not alias and ws and not rec.get("no_alias"):
        try:
            alias = str(_alias_path(os.path.normcase(os.path.abspath(ws))))
        except Exception:  # noqa: BLE001
            alias = ""
    targets: list[str] = []
    for raw in (ws, alias):
        if raw and os.path.lexists(raw):
            targets.append(raw)
    for raw in rec.get("workspace_roots") or ():
        if raw and os.path.lexists(raw):
            targets.append(str(raw))
    for raw in (extra_targets or []):
        if raw and (os.path.lexists(raw) or "*" in str(raw)):
            targets.append(str(raw))
    explicit = rec.get("acl_targets")
    if isinstance(explicit, (list, tuple)):
        targets.extend(str(raw) for raw in explicit
                       if raw and os.path.lexists(str(raw)))
    else:
        recorded_panel = str(rec.get("panel") or "").strip()
        targets.extend(_shared_acl_targets(panel=recorded_panel or None))
    return _dedup_paths(targets)
