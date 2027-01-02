# -*- coding: utf-8 -*-
"""工具审批：服务端策略、一次性确认票据、会话授权与审计（v0.2.5）。

设计参考 DSH 的 approval seam，但保留我们自己的「信任等级 / 本会话不再询问」：

- **判定在后端**：`check()` 按工具种类 + 权限级别 + 这张卡的信任策略算出「这次要不要问人」，
  前端只负责把弹窗画出来。以前是前端 `shouldAsk()` 决定、后端只认一个 `confirm: true`，
  等于页面自己给自己发许可。
- **一次性票据**：要问人时 `request()` 签发一张票（绑定会话 + 工具名 + 参数哈希 +
  级别 + 模型卡 + 工作区），点允许后 `decide()`，执行时 `consume()` 核销。
  票据只能成功核销一次、五分钟过期；参数/工作区/级别/模型卡任何一项被改过都拒绝
  （防「批准 A 执行 B」，包括「批准在 A 目录写、实际在 B 目录写」）。
- **fail closed**：没票、票过期、票被拒、参数不符 —— 一律不执行，返回明确原因。
- **C 方案（既定）**：`never`/「从不询问」真的不弹窗——工作区内的写 / 删 / 执行命令
  都不问，连高危也不问；只剩两道底线：**越界路径每次都要确认**（不受「始终允许」豁免：
  grant 按工具名记，无法表达「只允许工作区内」，而越界的目标文件是这次上下文决定的），
  以及每个工具超过本轮限额时由 `executor.force_confirm` 强制确认（与 ask 无关）。
- **授权状态也在后端**：`grant()` 记录「本会话始终允许这个工具」（只有显式勾选
  「始终允许」才会写入），`asked` 只记录 `kind` 模式下已经问过的同类操作；
  `risk` / `always` 模式每次都重新判定，不写 `asked`。状态存在
  `panel/data/approval-state.json`，不再混在客户端可整体覆盖的会话快照里。
- **审计**：asked / decided / consumed / refused / grant / revoke / reset-asked 写
  `panel/data/approval.log`（JSONL，4MB 轮转），和 shell 审计是同一套写法。

注意：这张票防的是「页面被注入后绕过弹窗直接调 exec」，不是多账户隔离——面板本来就只绑回环。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

import tools as local_tools
from core import auditlog, shellguard
from core.panelpaths import DATA_DIR, log
from core.paths import is_outside, normalize_raw

STATE_FILE = DATA_DIR / "approval-state.json"
AUDIT_FILE = DATA_DIR / "approval.log"
AUDIT_MAX_BYTES = 4 << 20

TICKET_TTL = 300.0          # 一张票 5 分钟内有效（看参数的时间也要留够）
MAX_TICKETS = 64            # 内存里最多同时挂这么多待审批
MAX_CONVS = 200             # 授权状态最多保留这么多个会话（按最近使用淘汰）

# 工具分类的唯一来源在 tools.py（审计 S1/Q3）；这里保留私有别名给内部/测试用，
# 不再维护第二份映射（两份映射会漂移：approval 与 tools-policy 各改一半）。
_TOOL_KIND = local_tools.TOOL_KIND
_KIND_RISK = {"read": "low", "web": "mid", "write": "mid", "delete": "high",
              "move": "high", "exec": "high", "background": "high",
              "http": "high", "ask": "low", "other": "mid",
              "capture": "high", "clipboard": "high", "git": "mid"}
_TOOL_RISK = {"http_local": "extreme", "capture_desktop": "extreme",
              "capture_window": "high", "git_commit": "high", "clipboard": "high"}
_KIND_LABEL = {"read": "读取", "web": "联网", "write": "写入", "delete": "删除",
               "move": "移动", "exec": "执行命令", "background": "后台执行",
               "http": "HTTP 请求", "ask": "向操作者提问", "other": "其它",
               "capture": "屏幕捕获", "clipboard": "剪贴板", "git": "Git 操作"}
_RISK_LABEL = {"extreme": "极高危", "high": "高危", "mid": "中等风险", "low": "低风险"}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_OUTSIDE_KINDS = ("write", "delete", "move")
_OUTSIDE_KEYS = ("path", "file", "dir", "rel", "source", "destination", "dest_path", "dest")
_OUTSIDE_TOOL_KEYS = {
    "copy_file": ("path", "source", "destination", "dest", "dest_path"),
    "archive": ("path", "archive", "destination", "dest", "to", "sources", "source", "files"),
    "screenshot": ("path", "source", "output", "dest_path", "destination", "out"),
    "capture_window": ("output", "dest_path", "destination", "out"),
    "capture_desktop": ("output", "dest_path", "destination", "out"),
    "git_inspect": ("cwd", "paths", "files"),
    "git_commit": ("cwd", "paths", "files"),
    "git_branch": ("cwd",),
    "git_clone": ("cwd", "dest", "path"),
    # Office / PDF 写工具：源路径与落点都参与越界扫描；PDF merge 的 inputs 逐项检查。
    "create_docx": ("path",), "create_xlsx": ("path",), "create_pptx": ("path",),
    "edit_docx": ("path", "output"), "edit_xlsx": ("path", "output"), "edit_pptx": ("path", "output"),
    "export_pdf": ("source", "input", "path", "output"),
    "pdf_pages": ("inputs", "path", "source", "output", "path_out", "output_dir"),
}

_STATE_LOCK = threading.RLock()   # 授权状态（内存字典 + 文件）
_TICKET_LOCK = threading.Lock()   # 待审批票据
_STATE: dict | None = None
_TICKETS: dict[str, dict] = {}

# --------------------------------------------------------------------------
# 基础读写（失败都不抛：审批状态读写不能把工具调用搞崩）
# --------------------------------------------------------------------------
def _atomic_write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

def _audit(event: dict) -> dict:
    """追加一条 JSONL 审计；返回 {ok, error}（失败已在 auditlog 里报到 stderr/panel.log）。

    审批日志写不进去不阻断审批本身（它记录的是「问没问、批没批」），但状态会通过
    `/api/state.audit_warning` 暴露出来，不再静默。
    """
    return auditlog.write(AUDIT_FILE, event, max_bytes=AUDIT_MAX_BYTES)

def _valid_id(cid: str) -> bool:
    return bool(_ID_RE.match(str(cid or "")))

# --------------------------------------------------------------------------
# 授权状态（每个会话一份：始终允许的工具 + 已经问过的种类）
# --------------------------------------------------------------------------
def _state() -> dict:
    global _STATE
    with _STATE_LOCK:
        if _STATE is None:
            raw = _read_json(STATE_FILE)
            convs = raw.get("convs") if isinstance(raw, dict) else None
            _STATE = {"v": 1, "convs": convs if isinstance(convs, dict) else {}}
        return _STATE

def _save_state() -> None:
    with _STATE_LOCK:
        try:
            _prune_convs()
            _atomic_write(STATE_FILE, json.dumps(_state(), ensure_ascii=False, indent=1))
        except OSError as exc:
            log(f"保存审批状态失败：{exc}")

def _prune_convs() -> None:
    convs = _state()["convs"]
    if len(convs) <= MAX_CONVS:
        return
    keep = sorted(convs.items(),
                  key=lambda kv: float((kv[1] or {}).get("updatedAt") or 0),
                  reverse=True)[:MAX_CONVS]
    _state()["convs"] = dict(keep)

def _conv_rec(conv: str, create: bool = False) -> dict:
    with _STATE_LOCK:
        rec = _state()["convs"].get(conv)
        if not isinstance(rec, dict):
            if not create:
                return {"grants": [], "asked": []}
            rec = {"grants": [], "asked": [], "updatedAt": 0}
            _state()["convs"][conv] = rec
        if not isinstance(rec.get("grants"), list):
            rec["grants"] = []
        if not isinstance(rec.get("asked"), list):
            rec["asked"] = []
        if create:
            rec["updatedAt"] = round(time.time(), 3)
        return rec

def snapshot(conv: str) -> dict:
    """给前端展示用：本会话已始终允许的工具 + 已问过的种类。"""
    rec = _conv_rec(str(conv or ""))
    return {"grants": sorted(str(x) for x in rec.get("grants") or []),
            "asked": sorted(str(x) for x in rec.get("asked") or [])}

def grant(conv: str, name: str) -> dict:
    cid = str(conv or "").strip()
    tool = _tool_info(name)
    if not _valid_id(cid) or tool is None:
        return {"ok": False, "error": "授权参数不对（会话或工具名无效）"}
    with _STATE_LOCK:
        rec = _conv_rec(cid, create=True)
        if name not in rec["grants"]:
            rec["grants"].append(name)
            rec["updatedAt"] = round(time.time(), 3)
            _save_state()
    _audit({"event": "grant", "conv": cid, "tool": name})
    return {"ok": True, **snapshot(cid)}

def revoke(conv: str, name: str = "") -> dict:
    cid = str(conv or "").strip()
    if not _valid_id(cid):
        return {"ok": False, "error": "会话 id 无效"}
    with _STATE_LOCK:
        rec = _conv_rec(cid)
        before = list(rec.get("grants") or [])
        rec["grants"] = [g for g in before if g != name] if name else []
        if rec["grants"] != before:
            rec["updatedAt"] = round(time.time(), 3)
            _save_state()
    _audit({"event": "revoke", "conv": cid, "tool": name or "*"})
    return {"ok": True, **snapshot(cid)}

def clear_asked(conv: str) -> dict:
    """清空本会话 kind 模式「同类已问过」的记录（W8：权限/工具/信任签名变化时调用）。

    只是忘记「以前问过」，不撤销显式的「始终允许」（grants）——那是明确授予的；
    权限档位变化时前端仍按既有逻辑调 `revoke` 清 grants。
    """
    cid = str(conv or "").strip()
    if not _valid_id(cid):
        return {"ok": False, "error": "会话 id 无效", "grants": [], "asked": []}
    with _STATE_LOCK:
        rec = _conv_rec(cid)
        before = list(rec.get("asked") or [])
        if before:
            rec["asked"] = []
            rec["updatedAt"] = round(time.time(), 3)
            _save_state()
    if before:
        _audit({"event": "reset-asked", "conv": cid, "count": len(before)})
    return {"ok": True, **snapshot(cid)}

# --------------------------------------------------------------------------
# 策略判定
# --------------------------------------------------------------------------
def _tool_info(name: str):
    for tool in local_tools.TOOLS:
        if tool.get("name") == name:
            return tool
    return None

def _kind(name: str) -> str:
    return _TOOL_KIND.get(name, "other")

def _outside(path_text, workspace: str) -> bool:
    """路径是否越出工作区；真正的判定在 core.paths.is_outside（唯一入口）。

    这里只保留历史函数名给调用方/测试；禁止在审批层再写一套 normalize/拼路径逻辑，
    否则又会漂移出「resolve_path 剥引号、_outside 不剥」这类绕过（审计 2026-12-19 #1）。
    """
    return is_outside(workspace, path_text)

def _outside_paths(name: str, args: dict, workspace: str) -> list[str]:
    """越界目标的真实路径（给确认弹窗看）：resolve 后才是软链/相对穿越的真正落点。"""
    keys = _outside_keys(name)
    if not keys or not isinstance(args, dict):
        return []
    out = []
    for key in keys:
        value = args.get(key)
        values = value if isinstance(value, (list, tuple)) else (value,)
        for item in values:
            raw = normalize_raw(item)
            if not raw or not _outside(raw, workspace):
                continue
            try:
                target = Path(raw).expanduser()
                if not target.is_absolute():
                    target = Path(workspace).expanduser() / target
                out.append(str(target.resolve()))
            except (OSError, RuntimeError, ValueError):
                out.append(raw)
    return out

def _outside_keys(name: str) -> tuple[str, ...]:
    """该工具参与越界扫描的参数名：新工具显式列出；旧写/删/移工具沿用原键。"""
    keys = _OUTSIDE_TOOL_KEYS.get(str(name or ""))
    if keys:
        return keys
    return _OUTSIDE_KEYS if _kind(name) in _OUTSIDE_KINDS else ()

def _outside_target(name: str, args: dict, workspace: str) -> bool:
    """这次调用的目标路径是否越出工作区（write / delete / move 的源和落点）。

    单独抽出来是因为有两处要用：`_risk()` 据此判高危，`check()` 据此判
    「越界必须每次确认」。以前这段内联在 `_risk()` 里，`check()` 只拿得到 risk，
    分不清「删除」和「越界写」——于是 never 模式只能整类放行（审计 P0-1）。
    """
    keys = _outside_keys(name)
    if not keys or not isinstance(args, dict):
        return False
    for key in keys:
        value = args.get(key)
        values = value if isinstance(value, (list, tuple)) else (value,)
        for item in values:
            if _outside(item, workspace):
                return True
    return False

def _risk(name: str, args: dict, workspace: str) -> str:
    if _outside_target(name, args, workspace):
        return "high"
    return _TOOL_RISK.get(str(name or "")) or _KIND_RISK.get(_kind(name), "mid")

def _ask_mode(role: str) -> str:
    """新信任模型：是否询问由每工具免询问次数决定，旧询问模式不再参与。"""
    return "quota"

def _ask_key(kind: str, risk: str) -> str:
    return kind + ("!" if risk == "high" else "")

def check(conv: str, name: str, args: dict, level: str, role: str,
          workspace: str) -> dict:
    """这次调用要不要问人？返回 {needs_confirm, kind, risk, reason, ask_key, ...}。"""
    name = str(name or "")
    args = args if isinstance(args, dict) else {}
    kind = _kind(name)
    risk = _risk(name, args, workspace)
    info = {
        "needs_confirm": False,
        "kind": kind,
        "kind_label": _KIND_LABEL.get(kind, "其它"),
        "risk": risk,
        "risk_label": _RISK_LABEL.get(risk, risk),
        # shell 高危标签：exec/background 看 command，run_python 看 code；审批弹窗
        # 靠 verdict['risks'] 标红，executor._pending() 原样读这个键。
        "risks": shellguard.risk_reasons(
            str(args.get("code") or "") if name == "run_python"
            else str(args.get("command") or "")) if kind in ("exec", "background") else [],
        "reason": "",
        "ask_key": _ask_key(kind, risk), "was_granted": False,  # 本次判定是否靠「始终允许」放行
    }
    tool = _tool_info(name)
    if tool is None:
        info["reason"] = "未知工具"
        return info
    if not tool.get("approval") or kind in ("read", "web"):
        info["reason"] = ("只收尾当前会话自己的后台任务，不需要审批"
                          if name == "stop_background" else "这类工具不改变本机状态，不弹窗")
        return info

    cid = str(conv or "")
    rec = _conv_rec(cid) if _valid_id(cid) else {"grants": [], "asked": []}
    ask = _ask_mode(role)
    # 票据/前端都会读这个字段：decide() 靠它区分「kind 模式记住同类」和
    # 「risk/always 每次都要重新判定」。放在 needs_confirm 分支之前，保证要问人时一定有值。
    info["ask"] = ask

    # 越界写 / 删除 / 移动：每次确认一次，**且不受「始终允许」豁免**。
    # grant 是按工具名记的，无法表达「只允许工作区内」；而越界的目标文件是这一次
    # 上下文决定的，不能沿用上次的批准。放在 grant 判断之前才有效。
    outside_paths = _outside_paths(name, args, workspace)
    outside = bool(outside_paths)
    info["outside"] = outside
    if outside:
        info["outside_paths"] = outside_paths
        info.update(needs_confirm=True,
                    reason=("越出工作区：" + "、".join(outside_paths)
                            + "（每次都需要确认一次；「始终允许」不覆盖越界操作）"))
        return info

    if name == "schedule" and str(args.get("action") or "").strip().lower() == "add":
        info.update(needs_confirm=True, reason="定时任务只登记已批准的固定命令：新增必须由操作者确认"); return info
    if info["risks"]:
        info.update(needs_confirm=True,
                    reason="检测到高危命令/代码模式：" + "、".join(info["risks"]))
        return info

    if name in (rec.get("grants") or []):
        info.update(was_granted=True, reason="本会话已选择始终允许这个工具")
        return info

    # C 方案（既定）：`never` 是真的不弹窗，连 shell / delete 也不例外。
    # 仍有两道底线不在这里：
    #   1) 越界路径在更上面就被拦下，每条都要确认；
    #   2) 每工具限额超限时的强制审批（executor.force_confirm）。
    # 选这个档需要在控制台二次确认——不可逆操作从此不再逐次询问。
    if ask == "never":
        info["reason"] = "这张卡设置为从不询问（越界路径仍会问）"
        return info
    if ask == "always":
        info.update(needs_confirm=True, reason="这张卡设置为每次都问")
        return info
    # 只有 kind 模式才看「已经问过」：risk/always 必须每次重新判定。
    # 这里同时防旧版状态文件：以前 risk 模式也会写 asked，若不加 ask 判断，
    # 升级后批准过一次高危操作的会话仍会被旧的 asked 静默放行。
    if ask == "kind" and info["ask_key"] in (rec.get("asked") or []):
        info["reason"] = "本会话已经问过这一类操作"
        return info
    if ask == "kind":
        info.update(needs_confirm=True, reason="本会话第一次做这一类操作")
        return info
    if ask == "risk":
        high = risk == "high"
        info.update(needs_confirm=high, reason="只对高危操作询问" if high else "不是高危操作")
        return info
    return info

# --------------------------------------------------------------------------
# 一次性票据
# --------------------------------------------------------------------------
def _norm_level(value) -> str:
    return str(value or "").strip().lower()

def _norm_role(value) -> str:
    return str(value or "").strip().lower()

def _ws_key(value) -> str:
    """工作区归一化：解析符号链接/相对段，再按平台忽略大小写。

    票据里存的是归一化后的路径；请求侧和消费侧都经过同一个函数，
    这样 `带不带末尾斜杠`、`大小写`、`..` 之类不会误伤，真正换目录则一定不相等。
    """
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
    """票据指纹：工具名 + 参数 + 级别 + 模型卡 + 工作区（任何一项变了都不匹配）。"""
    raw = json.dumps({
        "name": name,
        "args": args or {},
        "level": _norm_level(level),
        "role": _norm_role(role),
        "workspace": _ws_key(workspace),
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    # 只做请求级关联键，不用于安全摘要；显式声明非安全用途以满足 B324。
    return hashlib.sha1(raw.encode("utf-8"), usedforsecurity=False).hexdigest()

def _prune_tickets() -> None:
    now = time.time()
    for tid in [k for k, v in _TICKETS.items() if float(v.get("expires") or 0) <= now]:
        rec = _TICKETS.pop(tid, None)
        if rec and rec.get("allow") is None:
            _audit({"event": "expired", "ticket": tid, "tool": rec.get("name"),
                    "conv": rec.get("conv")})
    # 不再「超量就丢最旧」：手上那张票突然失效比「这次申请不到票」更难理解
    # （审计 S2）。容量由 request() 显式拒绝，旧票保持可用。

def request(conv: str, name: str, args: dict, level: str, role: str,
            workspace: str, *, force: bool = False, force_reason: str = "") -> dict:
    """要问人：签发一张一次性票据。不需要问时返回 needs_confirm=False。

    `force=True` 用于「每工具单轮限额超限」这类强制审批（executor.force_confirm）：
    `check()` 在 never 档 / read 类工具 / kind 档已记住同类时本来会说"不用问"，
    但超限必须能弹窗，所以 force 场景**跳过 needs_confirm 直接签票**（审计 B-19 后续小 bug）。
    force 票仍走同一套一次性/绑定/TTL/审计；`ask` 记为 `"force"`，`decide()` 不会把它
    写进 `asked`（否则一次强制批准会污染同类记忆），`remember` 勾选仍可显式 grant。
    """
    conv = str(conv or "").strip()
    args = args if isinstance(args, dict) else {}
    if not _valid_id(conv):
        return {"needs_confirm": False, "error": "缺少会话 id，无法记录审批"}
    verdict = check(conv, name, args, level, role, workspace)
    if force:
        # 保留 check 的 kind/risk/ask_key/outside 等展示/审计信息，只强制要确认；
        # reason 用调用方给的实际超限原因（如「本轮 write 已调用 2 次（上限 1）…」）。
        forced_reason = str(force_reason or "").strip() or "本轮调用已超过该工具上限，需要人工确认"
        verdict = {**verdict, "needs_confirm": True, "forced": True,
                   "reason": forced_reason, "ask": "force"}
    elif not verdict["needs_confirm"]:
        return verdict
    lvl = _norm_level(level)
    rl = _norm_role(role)
    wk = _ws_key(workspace)
    with _TICKET_LOCK:
        _prune_tickets()
        tid = ""
        now = time.time()
        full = len(_TICKETS) >= MAX_TICKETS
        if not full:
            tid = secrets.token_hex(9)
            now = time.time()
            _TICKETS[tid] = {
                "conv": conv, "name": str(name or ""),
                "hash": _args_hash(name, args, lvl, rl, wk),
                "level": lvl, "role": rl, "workspace": wk,
                # 记录这张票是在哪种询问模式下发起的：decide() 只给 kind 模式的同类记账，
                # risk/always/force 都不写 asked（否则批准过一次 = 同类/超限永久静默）。
                "ask": str(verdict.get("ask") or "kind").strip().lower(),
                "forced": bool(force),
                "created": now, "expires": now + TICKET_TTL,
                "allow": None, "ask_key": verdict["ask_key"], "used": False,
            }
    if full:
        # 满了就明确拒绝，并且**不丢旧票**（审计 S2）：丢最旧会让操作者手上的票突然失效
        _audit({"event": "capacity", "conv": conv, "tool": name})
        return {**verdict, "ticket": "", "capacity": True,
                "error": "待审批过多，请稍后重试"}
    _audit({"event": "asked", "ticket": tid, "conv": conv, "tool": name,
            "kind": verdict["kind"], "risk": verdict["risk"], "level": level,
            "role": role, "reason": verdict["reason"], "forced": bool(force)})
    return {**verdict, "ticket": tid, "expires_at": int(now + TICKET_TTL)}

def wait_decided(ticket: str, timeout: float = TICKET_TTL, step: float = 0.1,
                 should_stop=None) -> str:
    """等一张票据被决定（服务端控制面要在事件流里等点按钮）。

    返回：
    - ``"allow"``   点了允许；
    - ``"deny"``    点了拒绝；
    - ``"timeout"`` 过期或超过 ``timeout``；
    - ``"gone"``    票据早就不在了（已被核销/清理）；
    - ``"aborted"`` ``should_stop()`` 返回真（取消/连接断开）。

    这里只**等**，不做判定：真正的放行仍然在 `consume()`——票据是「在 A 目录、按 write
    级别、用这张卡执行」的一次性授权，等到了也不等于可以执行。
    """
    tid = str(ticket or "").strip()
    if not tid:
        return "gone"
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        with _TICKET_LOCK:
            rec = _TICKETS.get(tid)
            if not rec:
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
                    return "aborted"
            except Exception:  # noqa: BLE001 - 回调坏了就当没取消
                pass
        time.sleep(max(0.01, float(step)))

def decide(ticket: str, allow: bool, remember: bool = False) -> dict:
    """回填决定；允许时顺手记录「始终允许」或「同类已问过」。"""
    tid = str(ticket or "")
    with _TICKET_LOCK:
        _prune_tickets()
        rec = _TICKETS.get(tid)
        if not rec:
            return {"ok": False, "allow": False, "error": "审批已失效（过期或已处理），请重新发起"}
        if rec.get("allow") is not None:
            return {"ok": False, "allow": False, "error": "这次审批已经决定过了"}
        rec["allow"] = bool(allow)
        conv, name, key = rec["conv"], rec["name"], rec.get("ask_key") or ""
        ask = str(rec.get("ask") or "").strip().lower()
        forced = bool(rec.get("forced"))
    if allow and remember:
        # 只有前端显式勾了「始终允许」才会走到这里：grant 是明示的本会话永久放行
        grant(conv, name)
    elif allow and key and ask == "kind" and not forced:
        # 「同类只问一次」只属于 kind（标准）模式；risk/always/force 不记 asked，
        # 否则批准过一次高危/超限操作后，同类调用会被静默放行。
        # force 票（每工具超限）尤其不能写 asked：否则浏览器/脚本批准一次后，
        # 同工具下一次超限（甚至下一轮）会被误认为「已经问过」而不再弹窗。
        with _STATE_LOCK:
            r = _conv_rec(conv, create=True)
            if key not in r["asked"]:
                r["asked"].append(key)
                r["updatedAt"] = round(time.time(), 3)
                _save_state()
    _audit({"event": "decided", "ticket": tid, "conv": conv, "tool": name,
            "allow": bool(allow), "remember": bool(remember), "ask": ask,
            "forced": forced})
    return {"ok": True, "allow": bool(allow)}

def consume(ticket: str, conv: str, name: str, args: dict,
            level: str = "", role: str = "", workspace: str = "") -> str:
    """核销票据；返回空串表示可以执行，否则返回拒绝原因。

    level / role / workspace 必须和执行时实际使用的值一致：批准的是「在 A 目录、
    按 write 级别、用这张卡执行」，换了任何一项都算「批准 A 执行 B」，一律拒绝。
    """
    tid = str(ticket or "").strip()
    lvl = _norm_level(level)
    rl = _norm_role(role)
    wk = _ws_key(workspace)
    with _TICKET_LOCK:
        rec = _TICKETS.get(tid)
        if not rec:
            return "没有有效的审批票据（未请求、已过期或已使用），已拒绝执行"
        if time.time() > float(rec.get("expires") or 0):
            _TICKETS.pop(tid, None)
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
        _TICKETS.pop(tid, None)
    _audit({"event": "consumed", "ticket": tid, "conv": conv, "tool": name})
    return ""

def refuse(conv: str, name: str, reason: str) -> None:
    """执行侧拒绝时记一条，方便事后查「为什么没跑」。"""
    _audit({"event": "refused", "conv": str(conv or ""), "tool": str(name or ""),
            "reason": str(reason or "")[:300]})
