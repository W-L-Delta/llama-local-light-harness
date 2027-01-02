# -*- coding: utf-8 -*-
"""审批一次性票据：签发、决定、核销与跨重启持久化。

- 票据仍绑定会话 + 工具名 + 参数哈希 + 权限级别 + 模型卡 + 工作区；
- 活跃票据与短期「已使用/已失效」墓碑落在与授权状态同目录的 JSON 文件，
  访问时按需加载；已核销票据在重启后不会复活，过期票据重启后仍按过期拒绝；
- 签发、决定、核销都先落盘：落盘失败时拒绝签发/决定/核销（fail-closed）；
- 票据可绑定 turn / call_id / agent_id，父运行取消时可据此撤销未使用的票。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

_FILENAME = "approval-tickets.json"
_MAX_USED = 512
# 重启后即使过期票据已从磁盘清理，短时间内仍按「过期」而不是「从未存在」拒绝。
_EXPIRED: dict[str, float] = {}


def _approval():
    from core import approval

    return approval


def _log(message: str) -> None:
    try:
        from core.panelpaths import log

        log(message)
    except Exception:  # noqa: BLE001 - 日志失败不能掩盖审批主流程
        pass


def tickets_path(a=None) -> Path:
    """票据文件路径：优先 approval.TICKETS_FILE，否则与 STATE_FILE 同目录。"""
    a = a or _approval()
    override = getattr(a, "TICKETS_FILE", None)
    if override:
        return Path(override)
    return Path(a.STATE_FILE).with_name(_FILENAME)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), threading.get_ident()))
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _read_file(a) -> dict | None:
    try:
        raw = json.loads(tickets_path(a).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    tickets = raw.get("tickets")
    used = raw.get("used")
    return {"tickets": tickets if isinstance(tickets, dict) else {},
            "used": used if isinstance(used, dict) else {}}


def _valid_ticket(tid: str, rec) -> bool:
    a = _approval()
    if not a._valid_id(tid) or not isinstance(rec, dict):
        return False
    for key in ("conv", "name", "hash", "level", "role", "workspace", "ask", "ask_key"):
        if not isinstance(rec.get(key), str):
            return False
    try:
        float(rec.get("expires") or 0)
    except (TypeError, ValueError):
        return False
    return True


def _sanitize_used(raw, now: float) -> dict[str, float]:
    a = _approval()
    out: dict[str, float] = {}
    if not isinstance(raw, dict):
        return out
    for tid, expires in raw.items():
        if not a._valid_id(str(tid)):
            continue
        try:
            value = float(expires or 0)
        except (TypeError, ValueError):
            continue
        if value > now:
            out[str(tid)] = value
    if len(out) > _MAX_USED:
        keep = sorted(out.items(), key=lambda kv: kv[1], reverse=True)[:_MAX_USED]
        out = dict(keep)
    return out


def _remember_expired(tid: str, rec: dict, now: float) -> None:
    _EXPIRED[str(tid)] = max(now + 3600.0, float(rec.get("expires") or 0) + 3600.0)
    if len(_EXPIRED) > _MAX_USED:
        keep = sorted(_EXPIRED.items(), key=lambda kv: kv[1], reverse=True)[:_MAX_USED]
        _EXPIRED.clear()
        _EXPIRED.update(keep)


def _write_locked(a, *, used=None, add_used=None) -> None:
    """写盘：磁盘上的墓碑并集 + 本次新增墓碑；活跃票据以内存为准。"""
    now = time.time()
    data = _read_file(a) or {}
    record = _sanitize_used(used if used is not None else data.get("used"), now)
    for tid, expires in (add_used or {}).items():
        try:
            value = float(expires or 0)
        except (TypeError, ValueError):
            continue
        if value > now and a._valid_id(str(tid)):
            record[str(tid)] = value
    record = _sanitize_used(record, now)
    tickets = {}
    for tid, rec in a._TICKETS.items():
        if not _valid_ticket(tid, rec):
            continue
        if float(rec.get("expires") or 0) <= now:
            continue
        tickets[str(tid)] = rec
    _atomic_write(tickets_path(a), json.dumps(
        {"v": 1, "tickets": tickets, "used": record}, ensure_ascii=False,
        separators=(",", ":")))


def _refresh_locked(a) -> dict:
    """把磁盘上未过期的票据/墓碑并入内存，清理磁盘上的过期项。"""
    info: dict = {"used": {}, "expired": {}, "present": False}
    path = tickets_path(a)
    if not path.is_file():
        return info
    data = _read_file(a)
    if data is None:
        return info
    info["present"] = True
    now = time.time()
    used = _sanitize_used(data.get("used"), now)
    info["used"] = used
    expired: dict[str, dict] = {}
    dirty = False
    for tid, rec in data.get("tickets", {}).items():
        if not _valid_ticket(tid, rec):
            continue
        tid = str(tid)
        if tid in used:
            dirty = True
            continue
        if tid in a._TICKETS:
            continue
        if float(rec.get("expires") or 0) <= now:
            expired[tid] = rec
            _remember_expired(tid, rec, now)
            dirty = True
            if rec.get("allow") is None:
                a._audit({"event": "expired", "ticket": tid, "tool": rec.get("name"),
                          "conv": rec.get("conv")})
            continue
        a._TICKETS[tid] = dict(rec)
    info["expired"] = expired
    if dirty:
        try:
            _write_locked(a, used=used)
        except OSError as exc:
            _log("清理过期审批票据失败：%s" % exc)
    return info


def _prune_locked(a) -> list[tuple[str, dict]]:
    now = time.time()
    removed: list[tuple[str, dict]] = []
    for tid in [k for k, v in a._TICKETS.items()
                if float(v.get("expires") or 0) <= now]:
        rec = a._TICKETS.pop(tid, None)
        if rec is not None:
            removed.append((tid, rec))
    for tid, rec in removed:
        if rec.get("allow") is None:
            a._audit({"event": "expired", "ticket": tid, "tool": rec.get("name"),
                      "conv": rec.get("conv")})
    if removed:
        try:
            _write_locked(a)
        except OSError as exc:
            _log("清理过期审批票据失败：%s" % exc)
    return removed


def prune_tickets() -> int:
    """公开的过期清理入口（加锁）；兼容历史 `_prune_tickets()` 调用名。"""
    a = _approval()
    with a._TICKET_LOCK:
        _refresh_locked(a)
        return len(_prune_locked(a))


def _norm_level(value) -> str:
    return str(value or "").strip().lower()


def _norm_role(value) -> str:
    return str(value or "").strip().lower()


def _ws_key(value) -> str:
    """工作区归一化：解析符号链接/相对段，再按平台忽略大小写。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        p = os.path.realpath(os.path.expanduser(raw))
    except (OSError, RuntimeError):
        p = raw
    return os.path.normcase(os.path.normpath(p))


def _args_hash(name: str, args: dict, level: str = "", role: str = "",
               workspace: str = "") -> str:
    """票据指纹：工具名 + 参数 + 级别 + 模型卡 + 工作区。"""
    raw = json.dumps({
        "name": name,
        "args": args or {},
        "level": _norm_level(level),
        "role": _norm_role(role),
        "workspace": _ws_key(workspace),
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    # 只做请求级关联键，不用于安全摘要；显式声明非安全用途以满足 B324。
    return hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()


def request(conv: str, name: str, args: dict, level: str, role: str,
            workspace: str, *, force: bool = False, force_reason: str = "",
            turn_id: str = "", call_id: str = "", agent_id: str = "") -> dict:
    """要问人：签发一张一次性票据（落盘失败则拒绝签发）。"""
    a = _approval()
    conv = str(conv or "").strip()
    args = args if isinstance(args, dict) else {}
    if not a._valid_id(conv):
        return {"needs_confirm": False, "error": "缺少会话 id，无法记录审批"}
    verdict = a.check(conv, name, args, level, role, workspace)
    if force:
        forced_reason = str(force_reason or "").strip() or "本轮调用已超过该工具上限，需要人工确认"
        verdict = {**verdict, "needs_confirm": True, "forced": True,
                   "reason": forced_reason, "ask": "force"}
    elif not verdict["needs_confirm"]:
        return verdict
    lvl = _norm_level(level)
    rl = _norm_role(role)
    wk = _ws_key(workspace)
    full = False
    tid = ""
    now = time.time()
    with a._TICKET_LOCK:
        _refresh_locked(a)
        _prune_locked(a)
        full = len(a._TICKETS) >= a.MAX_TICKETS
        if not full:
            tid = secrets.token_hex(9)
            now = time.time()
            a._TICKETS[tid] = {
                "conv": conv, "name": str(name or ""),
                "hash": _args_hash(name, args, lvl, rl, wk),
                "level": lvl, "role": rl, "workspace": wk,
                "ask": str(verdict.get("ask") or "kind").strip().lower(),
                "forced": bool(force),
                "created": now, "expires": now + float(a.TICKET_TTL),
                "allow": None, "ask_key": verdict["ask_key"], "used": False,
                "turn_id": str(turn_id or ""), "call_id": str(call_id or ""),
                "agent_id": str(agent_id or ""),
            }
            try:
                _write_locked(a)
            except OSError as exc:
                a._TICKETS.pop(tid, None)
                _log("保存审批票据失败：%s" % exc)
                return {**verdict, "ticket": "", "error": "审批票据无法持久化，已拒绝签发"}
    if full:
        a._audit({"event": "capacity", "conv": conv, "tool": name})
        return {**verdict, "ticket": "", "capacity": True, "error": "待审批过多，请稍后重试"}
    a._audit({"event": "asked", "ticket": tid, "conv": conv, "tool": name,
              "kind": verdict["kind"], "risk": verdict["risk"], "level": level,
              "role": role, "reason": verdict["reason"], "forced": bool(force)})
    return {**verdict, "ticket": tid, "expires_at": int(now + float(a.TICKET_TTL))}


def bind_ticket(ticket: str, *, conv: str = "", turn_id: str = "", call_id: str = "",
                agent_id: str = "") -> bool:
    """把票据绑定到发起它的回合/调用/代理；票据不在内存时不落盘。"""
    a = _approval()
    tid = str(ticket or "").strip()
    if not tid:
        return False
    with a._TICKET_LOCK:
        rec = a._TICKETS.get(tid)
        if rec is None:
            return False
        changed = False
        for key, value in (("conv", conv), ("turn_id", turn_id),
                           ("call_id", call_id), ("agent_id", agent_id)):
            if value and str(rec.get(key) or "") != str(value):
                rec[key] = str(value)
                changed = True
        if not changed:
            return True
        try:
            _write_locked(a)
        except OSError as exc:
            _log("绑定审批票据归属失败：%s" % exc)
            return False
        return True


def invalidate(ticket: str = "", *, conv: str = "", turn_id: str = "", call_id: str = "",
               agent_id: str = "", tickets=(), reason: str = "") -> int:
    """撤销未使用票据并写入已失效墓碑；返回撤销数量。"""
    a = _approval()
    explicit = {str(x) for x in ([ticket] if ticket else []) + list(tickets or ()) if str(x or "")}
    has_selector = bool(conv or turn_id or call_id or agent_id)
    if not explicit and not has_selector:
        return 0
    with a._TICKET_LOCK:
        _refresh_locked(a)
        removed: dict[str, dict] = {}
        for tid, rec in list(a._TICKETS.items()):
            explicit_hit = tid in explicit
            selector_hit = False
            if has_selector:
                selector_hit = True
                if conv and str(rec.get("conv") or "") != str(conv):
                    selector_hit = False
                if turn_id and str(rec.get("turn_id") or "") != str(turn_id):
                    selector_hit = False
                if call_id and str(rec.get("call_id") or "") != str(call_id):
                    selector_hit = False
                if agent_id and str(rec.get("agent_id") or "") != str(agent_id):
                    selector_hit = False
            if explicit_hit or selector_hit:
                removed[tid] = a._TICKETS.pop(tid)
        if not removed:
            return 0
        try:
            _write_locked(a, add_used={
                tid: float(rec.get("expires") or 0) for tid, rec in removed.items()})
        except OSError as exc:
            _log("持久化审批票据撤销失败：%s" % exc)
        for tid, rec in removed.items():
            a._audit({"event": "invalidated", "ticket": tid, "conv": rec.get("conv"),
                      "tool": rec.get("name"), "turn_id": rec.get("turn_id"),
                      "call_id": rec.get("call_id"), "reason": str(reason or "")[:200]})
        return len(removed)


def invalidate_turn(conv: str, turn_id: str, *, tickets=(), reason: str = "") -> int:
    """父回合取消/被续跑替代时撤销该回合的全部未使用票据。"""
    return invalidate(conv=str(conv or ""), turn_id=str(turn_id or ""), tickets=tickets,
                      reason=reason)


def ticket_state(ticket: str) -> str:
    """票据当前状态：pending / allow / deny / timeout / used / gone。"""
    a = _approval()
    tid = str(ticket or "").strip()
    if not tid:
        return "gone"
    with a._TICKET_LOCK:
        info = _refresh_locked(a)
        rec = a._TICKETS.get(tid)
        if rec is not None:
            if time.time() > float(rec.get("expires") or 0):
                _remember_expired(tid, rec, time.time())
                return "timeout"
            allow = rec.get("allow")
            if allow is None:
                return "pending"
            return "allow" if allow is True else "deny"
        if tid in info.get("expired", {}) or tid in _EXPIRED:
            return "timeout"
        if tid in info.get("used", {}):
            return "used"
        return "gone"


def wait_decided(ticket: str, timeout: float | None = None, step: float = 0.1,
                 should_stop=None) -> str:
    """等一张票据被决定：allow / deny / timeout / gone / aborted。"""
    tid = str(ticket or "").strip()
    if not tid:
        return "gone"
    a = _approval()
    limit = float(a.TICKET_TTL) if timeout is None else float(timeout)
    deadline = time.time() + max(0.0, limit)
    with a._TICKET_LOCK:
        info = _refresh_locked(a)
    expired = info.get("expired", {})
    while True:
        with a._TICKET_LOCK:
            rec = a._TICKETS.get(tid)
            if not rec:
                if tid in expired or tid in _EXPIRED:
                    return "timeout"
                return "gone"
            allow = rec.get("allow")
            expires = float(rec.get("expires") or 0)
        if allow is True:
            return "allow"
        if allow is False:
            return "deny"
        now = time.time()
        if now > expires or now > deadline:
            return "timeout"
        if should_stop is not None:
            try:
                if should_stop():
                    if allow is None:
                        invalidate(tid, reason="等待审批被取消")
                    return "aborted"
            except Exception:  # noqa: BLE001 - 回调坏了就当没取消
                pass
        time.sleep(max(0.01, float(step)))


def decide(ticket: str, allow: bool, remember: bool = False) -> dict:
    """回填决定；决定必须先落盘，落盘失败则不生效。"""
    a = _approval()
    tid = str(ticket or "")
    with a._TICKET_LOCK:
        info = _refresh_locked(a)
        rec = a._TICKETS.get(tid)
        if not rec:
            if tid in info.get("expired", {}) or tid in _EXPIRED \
                    or tid in info.get("used", {}):
                return {"ok": False, "allow": False,
                        "error": "审批已失效（过期或已处理），请重新发起"}
            return {"ok": False, "allow": False, "error": "审批已失效（过期或已处理），请重新发起"}
        if rec.get("allow") is not None:
            return {"ok": False, "allow": False, "error": "这次审批已经决定过了"}
        rec["allow"] = bool(allow)
        try:
            _write_locked(a)
        except OSError as exc:
            rec["allow"] = None
            _log("保存审批决定失败：%s" % exc)
            return {"ok": False, "allow": False,
                    "error": "审批决定无法持久化，未生效"}
        conv, name, key = rec["conv"], rec["name"], rec.get("ask_key") or ""
        ask = str(rec.get("ask") or "").strip().lower()
        forced = bool(rec.get("forced"))
    if allow and remember:
        a.grant(conv, name)
    elif allow and key and ask == "kind" and not forced:
        with a._STATE_LOCK:
            r = a._conv_rec(conv, create=True)
            if key not in r["asked"]:
                r["asked"].append(key)
                r["updatedAt"] = round(time.time(), 3)
                a._save_state()
    a._audit({"event": "decided", "ticket": tid, "conv": conv, "tool": name,
              "allow": bool(allow), "remember": bool(remember), "ask": ask,
              "forced": forced})
    return {"ok": True, "allow": bool(allow)}


def consume(ticket: str, conv: str, name: str, args: dict,
            level: str = "", role: str = "", workspace: str = "") -> str:
    """核销票据；返回空串表示可以执行，否则返回拒绝原因。"""
    a = _approval()
    tid = str(ticket or "").strip()
    lvl = _norm_level(level)
    rl = _norm_role(role)
    wk = _ws_key(workspace)
    with a._TICKET_LOCK:
        info = _refresh_locked(a)
        rec = a._TICKETS.get(tid)
        if not rec:
            if tid in info.get("expired", {}) or tid in _EXPIRED:
                return "审批已过期，已拒绝执行"
            return "没有有效的审批票据（未请求、已过期或已使用），已拒绝执行"
        if time.time() > float(rec.get("expires") or 0):
            _remember_expired(tid, rec, time.time())
            a._TICKETS.pop(tid, None)
            try:
                _write_locked(a)
            except OSError as exc:
                _log("清理过期审批票据失败：%s" % exc)
            return "审批已过期，已拒绝执行"
        if rec.get("allow") is not True:
            return "操作者没有批准这次操作，已拒绝执行"
        if str(rec.get("conv") or "") != str(conv or ""):
            return "审批票据属于别的会话，已拒绝执行"
        if str(rec.get("name") or "") != str(name or ""):
            return "审批票据对应的是别的工具，已拒绝执行"
        if str(rec.get("level") or "") != lvl:
            return "审批票据对应的是别的权限级别，已拒绝执行"
        if str(rec.get("role") or "") != rl:
            return "审批票据对应的是别的模型卡，已拒绝执行"
        if str(rec.get("workspace") or "") != wk:
            return "审批票据对应的是别的工作区，已拒绝执行"
        if rec.get("hash") != _args_hash(name, args or {}, lvl, rl, wk):
            return "批准之后调用参数被改过，已拒绝执行"
        expires = float(rec.get("expires") or 0)
        a._TICKETS.pop(tid, None)
        try:
            _write_locked(a, add_used={tid: expires})
        except OSError as exc:
            a._TICKETS[tid] = rec
            _log("保存审批票据核销状态失败：%s" % exc)
            return "审批票据状态无法持久化，已拒绝执行"
    a._audit({"event": "consumed", "ticket": tid, "conv": conv, "tool": name})
    return ""
