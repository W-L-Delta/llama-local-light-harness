"""HTTP 路由（由 app.py 的 do_GET/do_POST 自动切分）。"""
from __future__ import annotations

from pathlib import Path

from .agent_context import get_agent_archive, get_agent_context

def get_0_state(h, path, query, A):
    data = A.build_state()
    try:
        from agent import orchestration_store, runs

        active = [str(item.get("turn_id") or "") for item in runs.list_active()]
        data["orchestration"] = orchestration_store.state_summary(active_turn_ids=active)
    except Exception:  # noqa: BLE001 - 编排状态读取失败不能让控制台状态 500
        data["orchestration"] = {"schemaVersion": 1, "runs": []}
    try:
        from core import resource_runtime

        data["resources"] = resource_runtime.snapshot()
    except Exception:  # noqa: BLE001 - 资源治理状态读取失败不能让控制台状态 500
        data["resources"] = {"pools": {}, "waiting": [], "leases": [],
                             "config": {"source": "unavailable", "errors": [], "keys": {},
                                        "effective": {}},
                             "parallel": {"read_only": True, "policy": "unavailable",
                                          "trust_caps": {}, "tool_caps": {},
                                          "source_caps": {}, "classes": [],
                                          "eligible_attrs": [], "max_workers": 0,
                                          "default_workers": 0},
                             "summary": {"leases": 0, "waiting": 0, "used_units": 0,
                                         "buckets": 0}}
    return h._json(data)

def get_llama_info(h, path, query, A):
    """当前 [llama] server_exe 配置、实际路径与运行版本（不执行文件；S-03）。

    文件版本由 `POST /api/llama/probe` 显式探测；GET 只读配置与运行中 `/props`。
    """
    return h._json(A.llama_info(probe=False))

def get_llama_scan(h, path, query, A):
    """受控扫描候选可执行文件；不执行候选，不提供任意目录枚举。"""
    return h._json({"ok": True, "candidates": A.llama_scan()})

def get_1_job(h, path, query, A):
    return h._json(A.JOB.snapshot())

def get_2_logs(h, path, query, A):
    which = (query.get("file") or ["err"])[0]
    lines = max(20, min(1000, A.as_int((query.get("lines") or ["240"])[0], 240)))
    mapping = {
        "err": A.LOGS / "llama-server.err.log",
        "server": A.LOGS / "llama-server.log",
        "guard": A.LOGS / "guard.log",
    }
    target = mapping.get(which, mapping["err"])
    text = A.tail_text(target)
    tail = text.splitlines()[-lines:]
    return h._json({"file": str(target), "exists": target.exists(), "lines": tail})

def get_3_fs_attach(h, path, query, A):
    try:
        return h._json(A.fs_attach(str((query.get("path") or [""])[0])))
    except (ValueError, FileNotFoundError, PermissionError) as exc:
        return h._error(str(exc), 400)

def get_4_sessions(h, path, query, A):
    data = A.load_sessions()
    if data is None:
        return h._json({"exists": False, "data": None, "file": str(A.SESS_FILE)})
    return h._json({"exists": True, "data": data, "file": str(A.SESS_FILE)})


def get_agent_attachment(h, path, query, A):
    """会话里保存的附件页面地址：只按 16 位十六进制 id 读上传目录。"""
    from agent import attachments

    got = attachments.read((query.get("id") or [""])[0])
    if got is None:
        return h._error("附件不存在或已过期", 404)
    data, mime = got
    return h._send(200, data, mime, cache="private, max-age=3600")

def get_5_models_scan(h, path, query, A):
    extra = []
    raw = str((query.get("dir") or [""])[0]).strip()
    if raw:
        p = Path(raw)
        if not p.is_absolute() or not p.is_dir():
            return h._error("dir 必须是已存在的绝对目录：" + raw, 400)
        extra.append(str(p))
    return h._json(A.scan_models(A.parse_conf(), extra_dirs=extra))

def get_6_trust_suggest(h, path, query, A):
    role = str((query.get("model") or [""])[0]).strip().lower()
    file_rel = str((query.get("file") or [""])[0]).strip()
    if file_rel:
        if not file_rel.lower().endswith(".gguf"):
            return h._error("file 必须是 .gguf 文件", 400)
        return h._json({"ok": True, "file": file_rel, **A.trust_from_file(file_rel)})
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error(f"未知模型：{role}", 400)
    return h._json({"ok": True, "role": role, **A.trust_suggestion(values, role)})

def get_shell_audit(h, path, query, A):
    """最近 N 条 shell 审计记录（执行 + 被拒），给控制台看。"""
    try:
        limit = max(1, min(500, int((query.get("lines") or ["50"])[0])))
    except ValueError:
        limit = 50
    return h._json({"ok": True, "lines": limit, "entries": A.shellguard_tail(limit)})


def get_model_look(h, path, query, A):
    """每个模型卡的主题色 / 聊天背景（聊天页启动时读一次）。

    聊天页下拉里的值是模型的 id / alias，而 sidecar 是按 role 存的，
    所以这里把同一份外观按「role / id / alias」各挂一份，聊天页不必自己猜。
    """
    entries = A.model_look()
    aliases = {}
    try:
        models = A.build_models(A.parse_conf())
    except Exception:  # noqa: BLE001
        models = {}
    for role in (models or {}):
        key = str(role).lower()
        if key not in entries:
            continue
        aliases[key] = key
        info = models.get(role) or {}
        for name in (info.get("id"), info.get("alias")):
            if name:
                aliases[str(name)] = key
    # 背景图不再内联（见 modellook.background_rev 的注释），这里只给 {theme, accent, bg:rev}
    return h._json({"entries": entries, "aliases": aliases})


def get_model_background(h, path, query, A):
    """单个模型卡的背景图字节（URL 里带内容 rev，浏览器可长期缓存）。"""
    role = str((query.get("role") or [""])[0]).strip().lower()
    if not role:
        return h._error("缺 role 参数", 400)
    got = A.model_background(role)
    if not got:
        return h._error("没有背景图", 404)
    blob, mime = got
    return h._send(200, blob, mime,
                   [("Cache-Control", "public, max-age=31536000, immutable")])


def get_7_skins(h, path, query, A):
    target = A.SKIN_DIR / "skins.json"
    if not target.exists():
        return h._json({"version": 0, "default": "night", "models": {}, "skins": {}})
    try:
        return h._json(A.json.loads(target.read_text(encoding="utf-8")))
    except ValueError as exc:
        return h._error(f"skins.json 解析失败: {exc}", 500)

def get_8_vendor(h, path, query, A):
    rel = A.urllib.parse.unquote(path[len("/vendor/"):])
    try:
        target = A.vendor_file(rel)
    except PermissionError as exc:
        return h._error(str(exc), 403)
    if not target.is_file():
        return h._error("not found", 404)
    ctype = A.VENDOR_MIME.get(target.suffix.lower(), "application/octet-stream")
    return h._send(200, target.read_bytes(), ctype)

def get_9_skins(h, path, query, A):
    rel = A.urllib.parse.unquote(path[len("/skins/"):])
    try:
        target = A.skin_file(rel)
    except PermissionError as exc:
        return h._error(str(exc), 403)
    if not target.is_file():
        return h._error("not found", 404)
    ctype = A.SKIN_MIME.get(target.suffix.lower(), "application/octet-stream")
    return h._send(200, target.read_bytes(), ctype)

def get_10_tools(h, path, query, A):
    data = A.tools_state()
    try:
        data["sandbox"] = A.sandbox.status()
    except Exception as exc:  # noqa: BLE001 - 沙箱状态失败不能把 /api/tools 整体打挂
        data["sandbox"] = {"error": str(exc)}
    return h._json(data)


def get_10c_sandbox(h, path, query, A):
    refresh = str((query.get("refresh") or [""])[0]).lower() in ("1", "true", "yes")
    try:
        return h._json(A.sandbox.status(refresh=refresh))
    except Exception as exc:  # noqa: BLE001
        return h._json({"error": str(exc)}, 500)

def get_12_tuning_reference(h, path, query, A):
    role = (query.get("role") or [""])[0]
    try:
        return h._json(A.tuning_reference(role))
    except ValueError as exc:
        return h._error(str(exc), 400)


def get_12b_tune_status(h, path, query, A):
    role = (query.get("model") or query.get("role") or [""])[0]
    return h._json(A.tune_status(role))


def get_11_fs(h, path, query, A):
    target = (query.get("path") or [""])[0]
    try:
        return h._json(A.fs_list(target))
    except Exception as exc:  # noqa: BLE001
        return h._json({"path": target, "entries": [], "roots": [], "error": str(exc)}, 400)

def get_10b_tools_approval(h, path, query, A):
    conv = (query.get("conv") or [""])[0]
    return h._json(A.approval.snapshot(str(conv)))

def get_ping(h, path, query, A):
    return h._json({"ok": True})


def get_notifications(h, path, query, A):
    """取出并清空当前会话的待展示应用内通知（notify 工具写入；聊天页轮询后弹 toast）。"""
    from core import notifications
    conv = str((query.get("conv") or [""])[0] or "").strip()
    if not conv:
        return h._json({"ok": True, "items": []})
    try:
        items = notifications.pop_pending(conv)
    except Exception as exc:  # noqa: BLE001 - 通知队列读失败不拖垮聊天页轮询
        return h._json({"ok": False, "items": [], "error": f"{type(exc).__name__}: {exc}"})
    return h._json({"ok": True, "items": items})


ROUTES = {
    "/api/state": get_0_state,
    "/api/llama": get_llama_info,
    "/api/llama/scan": get_llama_scan,
    "/api/ping": get_ping,
    "/api/notifications": get_notifications,
    "/api/job": get_1_job,
    "/api/logs": get_2_logs,
    "/api/fs/attach": get_3_fs_attach,
    "/api/sessions": get_4_sessions,
    "/api/agent/attachment": get_agent_attachment,
    "/api/agent/context": get_agent_context,
    "/api/agent/archive": get_agent_archive,
    "/api/models/scan": get_5_models_scan,
    "/api/trust/suggest": get_6_trust_suggest,
    "/api/skins": get_7_skins,
    "/api/model-look": get_model_look,
    "/api/model-background": get_model_background,
    "/api/shell-audit": get_shell_audit,
    "/api/tools": get_10_tools,
    "/api/tools/approval": get_10b_tools_approval,
    "/api/sandbox": get_10c_sandbox,
    "/api/tuning-reference": get_12_tuning_reference,
    "/api/tune/status": get_12b_tune_status,
    "/api/fs": get_11_fs,
}

PREFIXES = [
    ("/vendor/", get_8_vendor),
    ("/skins/", get_9_skins),
]
