"""文件/工作区类系统接口：reveal、fs 操作、原生选文件、llama.cpp 可执行文件设置与探测。"""
from __future__ import annotations

from pathlib import Path

from core.helpers import as_bool
from core.paths import normalize_raw

MULTI_KINDS = ("lora", "skill")

def _resolved(path, A):
    """把工作区/目标解析成真实路径；非法路径返回 None。"""
    try:
        return A.Path(str(path)).resolve()
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def _reveal_roots(A, payload, h):
    """解析 `/api/reveal` 允许的根目录，返回 (roots, error_response)。

    允许范围（B-03）：
    - 默认 `[tools] workspace`；
    - 会话索引 `workspaces[].folder` 里配置的所有工作区根（会话级工作区）；
    - 显式传 `workspace` 时，它必须等于上述某个根（不能任意路径）；
    - 显式传 `conv`（或 `cid`）时，只用该会话的工作区（没记 folder 就回落默认工作区）。

    找不到会话返回 404，越界/不匹配返回 403；都写进 error_response。
    """
    default_ws = None
    try:
        st = A.tools_state() or {}
        default_ws = _resolved(str(st.get("workspace") or ""), A)
    except Exception:  # noqa: BLE001 - 配置读不了时仍可尝试会话工作区
        default_ws = None

    try:
        index = A.load_index() or {}
    except Exception:  # noqa: BLE001 - 索引损坏时只用默认工作区
        index = {}
    session_roots: list[Path] = []
    session_by_conv: dict[str, Path] = {}
    for ws in index.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        folder = str(ws.get("folder") or "").strip()
        root = _resolved(folder, A) if folder else None
        if root is not None:
            if root not in session_roots:
                session_roots.append(root)
        for conv in ws.get("convs") or []:
            if isinstance(conv, dict) and conv.get("id") is not None:
                session_by_conv[str(conv.get("id"))] = root if root is not None else default_ws

    conv_id = str(payload.get("conv") or payload.get("cid") or "").strip()
    requested = str(payload.get("workspace") or "").strip()
    requested_root = _resolved(requested, A) if requested else None

    if conv_id:
        if conv_id not in session_by_conv:
            return None, h._error("会话不存在：" + conv_id, 404)
        conv_root = session_by_conv[conv_id]
        roots = [conv_root] if conv_root is not None else []
        if requested:
            if requested_root is None or requested_root not in roots:
                return None, h._error("只允许打开工作区内的文件", 403)
        return roots, None

    all_roots: list[Path] = []
    if default_ws is not None:
        all_roots.append(default_ws)
    for root in session_roots:
        if root not in all_roots:
            all_roots.append(root)
    if requested:
        if requested_root is None or requested_root not in all_roots:
            return None, h._error("只允许打开工作区内的文件", 403)
        return [requested_root], None
    return all_roots, None


def _inside_any(target: Path, roots) -> bool:
    for root in roots:
        try:
            target.relative_to(root)
            return True
        except ValueError:
            continue
    return False

def post_2_reveal(h, path, payload, A):
    """在文件管理器里选中工作区内的文件。

    B-03：除默认 `[tools] workspace` 外，也接受会话级工作区（`workspaces[].folder`）；
    可用 `conv`/`cid` 或 `workspace`（必须是已配置的工作区根）收窄范围。
    目标必须已存在且解析后的真实路径位于允许的根内（符号链接/junction 跳出会被拒）。
    """
    raw = str(payload.get("path") or "").strip()
    if not raw:
        return h._error("缺少 path", 400)
    target = A.Path(raw)
    # 先做允许根/边界校验再检查文件是否存在：越界路径无论存在与否都只回 403，
    # 不把工作区外的文件存在性泄露给调用方。
    roots, error = _reveal_roots(A, payload, h)
    if error is not None:
        return error
    resolved = _resolved(target, A)
    if resolved is None or not _inside_any(resolved, roots or []):
        return h._error("只允许打开工作区内的文件", 403)
    if not target.is_file():
        return h._error("文件不存在：" + raw, 404)
    try:
        if A.IS_WIN:
            A.subprocess.Popen(["explorer.exe", "/select," + str(target)], close_fds=True)
        else:
            A.subprocess.Popen(["xdg-open", str(target.parent)], close_fds=True)
    except Exception as exc:  # noqa: BLE001
        return h._error(f"打开文件管理器失败：{exc}", 500)
    A.log(f"reveal {target}")
    return h._json({"ok": True, "path": str(target)})

def post_fs_mkdir(h, path, payload, A):
    try:
        return h._json(A.fs_mkdir(str(payload.get("path") or "")))
    except (ValueError, OSError) as exc:
        return h._error(str(exc), 400)


def post_fs_move(h, path, payload, A):
    try:
        return h._json(A.fs_move(str(payload.get("src") or ""), str(payload.get("dst") or "")))
    except (ValueError, OSError) as exc:
        return h._error(str(exc), 400)


def post_pick_file(h, path, payload, A):
    """W9：打开服务端原生文件选择框，返回选中的路径。

    `kind` 限 model / mtp / engram / mmproj / server / lora / skill（`mtp` 沿用旧
    kind 名，选择框标题为「选择草稿头文件」，MTP / DSpark 共用）；`start_dir` 只是
    初始目录，不返回目录列表。取消返回 HTTP 200 + `{ok:false, canceled:true}`，不是错误。

    `multi=true` 只对 kind=lora/skill 生效：返回 `{ok:true, paths:[...], path:paths[0]}`；
    其余 kind 即使带 multi 也保持单选，返回 `{ok:true, path:...}`。
    """
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    kind = str(payload.get("kind") or "").strip().lower()
    if kind not in A.PICK_FILE_KINDS:
        return h._error("未知文件类型：" + (kind or "（空）"), 400)
    multi = kind in MULTI_KINDS and as_bool(payload.get("multi"), False)
    start_dir = str(payload.get("start_dir") or "").strip()
    title = str(payload.get("title") or "").strip()[:80]
    try:
        if multi:
            result = A.pick_files(kind, start_dir=start_dir, title=title)
        else:
            result = A.pick_file(kind, start_dir=start_dir, title=title)
    except Exception as exc:  # noqa: BLE001 - 对话框异常不能变成 500 堆栈
        return h._error("文件选择框启动失败：" + str(exc), 500)
    if result.get("canceled"):
        return h._json({"ok": False, "canceled": True})
    if not result.get("ok"):
        return h._error(str(result.get("error") or "无法打开文件选择框，请手填路径"), 400)
    if multi:
        chosen_paths = result.get("paths")
        if not isinstance(chosen_paths, list) or not chosen_paths:
            return h._error("文件选择框没有返回路径，请手填路径", 400)
        checked_paths: list[str] = []
        for item in chosen_paths:
            if not isinstance(item, str) or not item.strip():
                return h._error("文件选择框返回了无效路径，请手填路径", 400)
            chosen = Path(item)
            error = _picked_file_error(kind, chosen, A)
            if error:
                return h._error(error, 400)
            checked_paths.append(str(chosen))
        return h._json({"ok": True, "paths": checked_paths, "path": checked_paths[0]})
    chosen = Path(str(result.get("path") or ""))
    error = _picked_file_error(kind, chosen, A)
    if error:
        return h._error(error, 400)
    return h._json({"ok": True, "path": str(chosen)})


def _picked_file_error(kind, chosen, A) -> str:
    """校验一个被选中的路径；合法返回空串，否则返回可读错误。"""
    if not chosen.is_file():
        return "选择的文件不存在：" + str(chosen)
    if kind == "server":
        checked = A.validate_server_exe(str(chosen))
        if not checked.get("ok"):
            return str(checked.get("error") or "可执行文件无效")
        return ""
    ext = ".md" if kind == "skill" else ".gguf"
    if chosen.suffix.lower() != ext:
        return "只能选择 .md 文件" if kind == "skill" else "只能选择 .gguf 文件"
    return ""


def post_llama_server_exe(h, path, payload, A):
    """写 [llama] server_exe；空串 = 自动探测。只校验+写配置，不执行文件、不重启服务。

    校验规则见 `core.llama_bin.validate_server_exe`（S-03）；版本探测由前端在保存后
    显式调用 `POST /api/llama/probe`，这里返回 `probe=False` 的信息（不含版本）。
    """
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    if "path" not in payload:
        return h._error("缺少 path", 400)
    raw = str(payload.get("path") or "").strip()
    store = ""
    if raw:
        checked = A.validate_server_exe(raw)
        if not checked.get("ok"):
            return h._error(str(checked.get("error") or "可执行文件无效"), 400)
        store = str(checked.get("raw") or raw)
    old = str(A.cfg_get(A.parse_conf(), "llama", "server_exe", "") or "").strip()
    old_clean = normalize_raw(old)
    changed = old_clean != store
    if changed:
        A.backup_conf()
        try:
            A.update_conf({"llama": {"server_exe": store}})
        except ValueError as exc:
            return h._error(str(exc), 400)
        A.log(f"llama server_exe changed: {store or '(auto)'}")
    return h._json({"ok": True, "changed": changed, **A.llama_info(probe=False)})


def post_llama_probe(h, path, payload, A):
    """显式探测 `[llama] server_exe` 的版本（会执行一次 `--version`）。

    独立成 POST 接口后，`GET /api/llama` 不再有执行副作用；只有这里（或 CLI/测试
    显式调用 `probe_version`）会真正运行配置的可执行文件。探测前仍走
    `validate_server_exe`（常规文件 + `llama-server*` basename + 平台后缀）。
    """
    return h._json(A.llama_info(probe=True))
