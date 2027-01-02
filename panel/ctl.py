# -*- coding: utf-8 -*-
"""控制面（不碰 HTTP 的纯业务）：

* 工具配置与执行（含 shell 白名单 / 审批票据）
* 模型信任等级（问不问 / 问多细 / 能连用几步）
* /api/state 的状态汇总
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import i18n as local_i18n
import tools as local_tools
from config import (CONF, ROOT, backup_conf, cfg_get, parse_conf, resolve_path,
                    update_conf)
from core import approval, auditlog, authguard, dynamic_exec, l1auth, modellook, panelsess, sandbox, shellguard
from core.engram import engram_info
from core.gguf import gguf_meta
from core.jobrunner import JOB
from core.panelhwinfo import gpu_info, memory_info
from core.panelfs import _protected_path_reason
from core.panelpaths import IS_WIN, PID_FILE, log
from core.panelproc import (CACHE_TYPES, health, keepalive_state, last_eval,
                            loaded_model, pid_alive, pid_is_llama_server, pool_cfg,
                            pool_instance_info, server_port)
from core.panelsess import chat_cfg, tools_state, web_cfg
from core.systemd import monotonic_uptime, unit_state
from core.tuning import SAMPLING_KEYS
from param_meta import PARAM_APPLIES
from core.workspace import normalize_workspace  # noqa: F401  (保持与 app 原导入一致)
from models import (
    all_roles,
    as_int,
    build_models,
    card_settings,
    family_of,
    image_size,
    quant_of,
)
from trust import apply_trust_update, trust_judge, trust_policy, trust_presets_map
from tools_catalog import TOOL_TIERS, canonical_tool_name, normalize_custom_tools
from tools_extra2 import OVERWRITE_SNAPSHOT_TOOLS, set_overwrite_hook
from tool_surface_admin import apply_surface_fields

def apply_tool_config(payload: dict) -> dict:
    """改默认工具权限 / 工作区 / 全局总回合上限；只传其中一项也可以。"""
    updates: dict = {}
    raw_level = payload.get("level")
    if raw_level not in (None, ""):
        level = str(raw_level).strip().lower()
        if level not in local_tools.LEVELS:
            raise ValueError("level 只能是 off / read / write / full")
        updates["level"] = level
    ws = str(payload.get("workspace") or "").strip()
    raw_download = payload.get("download_max_mb")
    if raw_download not in (None, ""):
        dl_mb = as_int(raw_download, -1)
        if dl_mb < 1 or dl_mb > 4096:
            raise ValueError("download_max_mb 必须是 1..4096 的整数")
        updates["download_max_mb"] = str(dl_mb)
    if ws:
        try:
            target = Path(ws).expanduser()
        except RuntimeError:
            raise ValueError(f"无法展开主目录：{ws}") from None
        if not target.is_absolute():
            raise ValueError(f"工作区必须是绝对路径：{ws}")
        # 受保护目录（系统目录 / 家目录本身及其上级 / 盘符根）无论存不存在都拒绝：
        # 以前只在「不存在、要新建」的分支里检查，直接传一个已存在的 C:\Windows
        # 或家目录就能把它设成工具工作区（审计 P2-21）。
        reason = _protected_path_reason(target)
        if reason:
            raise ValueError(reason)
        if not target.is_dir():
            # 工作区本来就是「用来放文件的目录」，不存在就建出来，别为难操作者；
            # 但和 fs_mkdir 用同一套安全边界，别让接口变成任意建目录。
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError(f"无法创建工作区目录 {target}：{exc}") from exc
        updates["workspace"] = str(target)
    if not updates:
        raise ValueError("缺少要修改的项：level / workspace / download_max_mb")
    update_conf({"tools": updates})
    return tools_state()

def _workspace_roots(st: dict) -> list[Path]:
    """已配置的工作区根：默认 [tools] workspace + 会话索引里登记的工作区 / 总工作区。

    缺失、损坏或读不出来的索引只丢弃对应根，不回退成「任意目录都放行」。
    """
    raws = [st.get("workspace")]
    try:
        data = panelsess.load_index()
    except Exception:  # noqa: BLE001 - 索引读失败不能把工具调用打崩
        data = None
    if isinstance(data, dict):
        settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
        raws.append(settings.get("rootWorkspace"))
        workspaces = data.get("workspaces") if isinstance(data.get("workspaces"), list) else []
        for item in workspaces:
            if isinstance(item, dict):
                raws.append(item.get("folder"))
    roots: list[Path] = []
    for raw in raws:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            root = Path(text).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if root.is_dir() and root not in roots:
            roots.append(root)
    return roots

def exec_tool(payload: dict) -> dict:
    name = str(payload.get("name") or "")
    tool_name = canonical_tool_name(name)   # 旧 grep/search_codebase 的审批/审计/快照统一按 search_text
    args = payload.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception as exc:
            raise ValueError("args 不是合法 JSON") from exc
    st = tools_state()
    values = parse_conf()
    try:
        from tools_extra2_net import parse_ports, set_allowed_ports
        _ports = parse_ports(cfg_get(values, "tools", "http_local_allowed_ports", ""))
    except Exception:  # noqa: BLE001 - 端口配置非法时交给 handler 报错/保持关闭，不静默放开
        _ports = None
    if _ports is not None:
        set_allowed_ports(_ports)
    local_tools.set_web_config(web_cfg(values))
    level = str(payload.get("level") or st["level"]).strip().lower()
    if level not in local_tools.LEVELS:
        raise ValueError("level 非法")
    role = str(payload.get("role") or "").strip().lower()
    web_ok = None
    if role and role in all_roles(values):
        # 按卡上限：会话里选得再高，也不能越过这张卡自己的上限
        card = card_settings(values, role)
        card_ceiling = card.get("tools_level") or "off"
        if local_tools.LEVELS[level] > local_tools.LEVELS.get(card_ceiling, 0):
            raise ValueError(f"「{role}」这张卡的工具上限是 {card_ceiling}，不能按 {level} 执行")
        # 模型适配档位：即使执行面被直接调用，也要再挡一次档位外的工具。
        # 兼容测试/旧状态没有 tools_allowed 字段：缺字段不启用这层额外检查。
        if "tools_allowed" in card and name not in set(card.get("tools_allowed") or []) \
                and tool_name not in set(card.get("tools_allowed") or []):
            return {"ok": False, "tool": name,
                    "error": f"「{role}」这张卡的工具等级没有提供 {name}",
                    "hint": "到控制台左栏「信任与权限」→「工具等级」调整这张卡的档位或自定义工具清单"}
    # 本机上限（[tools] ceiling）已删除：这里不再做第二道全局上限检查。
    # 会话按自己的工作区文件夹指定沙箱根；没传才用 [tools] workspace 的默认值。
    # 只接受绝对、存在、是目录的路径，避免相对路径在面板进程 cwd 下解析出歧义。
    workspace = st["workspace"]
    ws_param = str(payload.get("workspace") or "").strip()
    if ws_param:
        try:
            p = Path(ws_param).expanduser()
        except RuntimeError:
            return {"ok": False, "tool": name, "error": f"无法展开主目录：{ws_param}",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        if not p.is_absolute():
            return {"ok": False, "tool": name, "error": "工作区必须是绝对路径",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        try:
            p = p.resolve()
        except OSError as exc:  # noqa: BLE001
            return {"ok": False, "tool": name, "error": f"工作区路径无法解析：{exc}",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        if not p.is_dir():
            return {"ok": False, "tool": name, "error": f"工作区目录不存在：{p}",
                    "hint": "点聊天顶栏的文件夹重新选一个存在的目录"}
        # 纵深防御：请求体里的 workspace 只能落在已配置的工作区根之内，
        # 不能凭「绝对 + 已存在 + 是目录」就把任意目录当成沙箱根。
        if not any(p == root or p.is_relative_to(root) for root in _workspace_roots(st)):
            return {"ok": False, "tool": name,
                    "error": f"工作区不在已配置的工作区根列表中：{p}",
                    "hint": "在聊天页重新选择工作区，或到控制台把 [tools] workspace 指向该目录"}
        workspace = str(p)
    # L1 保留网络：请求或降级后实际生效为 L1 时，面板 API 必须持口令。这里在审批/
    # 审计/签票之前兜底：缺 [panel] token 直接拒绝触宿主机工具，不产生任何副作用。
    if sandbox.is_host_tool(name) and l1auth.requires_token(values) and not authguard.panel_token():
        return {"ok": False, "tool": name,
                "error": "L1 隔离需要访问口令 [panel] token，但当前尚未生成；"
                         "请重启面板或在控制台重新选择 L1 后重试（也可改用 L2/L3）。",
                "hint": "重启面板会自动生成 [panel] token 并自动登录；"
                        "L2/L3 已断网，不依赖口令。"}
    # 审批：服务端判定「这次要不要问人」（工具种类 + 权限 + 这张卡的信任策略），
    # 需要问的时候只认一次性票据（绑定会话 + 工具 + 参数 + 级别）。
    # 票据缺失 / 过期 / 被拒 / 参数改过 → 一律拒绝执行（fail closed）。
    conv = str(payload.get("conv") or "").strip()
    ticket = str(payload.get("ticket") or "").strip()
    shell_command = ""
    python_code = ""
    shell_risks: list[str] = []
    # run_python/run_tests 同属 exec 类：审批、白名单、fail-closed 审计与 shell-run 覆盖它们。
    shell_tool = name in ("run_command", "run_in_background", "run_python", "run_tests")
    audit_text = ""
    run_tests_framework = ""
    policy_cwd = workspace
    if shell_tool:
        if name == "run_python":
            python_code = str(args.get("code") or "") if isinstance(args, dict) else ""
            audit_text = python_code
        elif name == "run_tests":
            from tools_testrun import prepare_run_tests   # 宿主侧解析 cwd/命令，供白名单/审计/注入
            shell_command, run_tests_framework, policy_cwd = prepare_run_tests(args, workspace)
            audit_text = shell_command
        else:
            shell_command = str(args.get("command") or "") if isinstance(args, dict) else ""
            audit_text = shell_command
        # code 里也可能出现 os.system("shutdown ...") / shutil.rmtree("/") 等，按同一
        # 套 shell 高危规则打标签（[shell] allow_commands 与 shell-run 审计复用）。
        shell_risks = shellguard.risk_reasons(audit_text)
    verdict = approval.check(conv, tool_name, args, level, role, workspace)
    verdict = dynamic_exec.confirm_verdict(name, verdict, ticket=ticket, quota_automatic=bool(payload.get("quota_automatic")))
    if ticket:
        # 带了票据就一定核销（即使策略此刻已不需要问）：保证「一次批准只对应一次执行」
        rejected = approval.consume(ticket, conv, tool_name, args, level, role, workspace)
    elif verdict["needs_confirm"]:
        rejected = "没有有效的审批票据（未请求、已过期或已使用），已拒绝执行"
    else:
        rejected = ""
    if rejected:
        approval.refuse(conv, tool_name, rejected)
        return {"ok": False, "tool": name, "needs_confirm": True, "risks": shell_risks,
                "error": rejected,
                "hint": "在聊天弹窗里点「允许」后重试；参数被改过要重新批准"}
    if shell_tool:
        # 可选白名单：留空不限制；配了就必须全部命中（逐段检查命令，见 shellguard）。
        # allow_cwd 是现行键名；旧配置里的 allow_dirs 仍兼容（仅当 allow_cwd 未设置时读取）。
        allow_programs = shellguard.parse_allow(cfg_get(values, "shell", "allow_commands", ""))
        allow_cwds = (shellguard.parse_allow(cfg_get(values, "shell", "allow_cwd", ""))
                      or shellguard.parse_allow(cfg_get(values, "shell", "allow_dirs", "")))
        if name == "run_python" and allow_programs:
            # run_python 的代码不是「程序名 + 参数」，白名单无法约束它。配了
            # allow_commands 就明确拒绝，而不是假装白名单管住了 Python 代码。
            blocked = {
                "reason": "run-python-not-whitelistable",
                "error": ("已配置 [shell] allow_commands 白名单：run_python 可执行任意 Python 代码，"
                          "无法按程序名约束，已拒绝执行"),
                "hint": ("run_python 不受 allow_commands 约束，配了白名单时一律拒绝；"
                         "请临时清空 [shell] allow_commands 后重试，或改用 run_command "
                         "调用白名单内的程序（白名单只限程序名/工作目录，不是沙箱）"),
            }
        else:
            blocked = shellguard.check_policy(
                python_code if name == "run_python" else shell_command,
                policy_cwd, allow_programs, allow_cwds)
        if blocked:
            refused = {"event": "shell-refused", "tool": name, "reason": blocked["reason"],
                       "level": level, "role": role,
                       "workspace": workspace, "risks": shell_risks}
            if name == "run_python":
                refused["code"] = python_code[:2000]
            else:
                refused["command"] = shell_command[:2000]
            shellguard.audit(refused)
            return {"ok": False, "tool": name, "error": blocked["error"],
                    "hint": blocked["hint"], "risks": shell_risks}

    # 审计 fail-closed（v0.3 / 审计 S4）：shell / exec（含 run_python）/ 删除 / 工作区外写
    # 在执行前必须先落下「这次要做什么」。写不进去就不执行——「做了但留不下记录」比
    # 「不做」更危险。只读与联网不阻断（它们不改本机状态，审计缺失的后果也不同）。
    if (shell_tool or dynamic_exec.is_dynamic(name)
            or verdict.get("kind") in ("delete", "move", "exec")
            or verdict.get("outside")):
        start_event = {
            "event": "tool-start", "tool": tool_name, "kind": verdict.get("kind"),
            "risk": verdict.get("risk"), "level": level, "role": role, "conv": conv,
            "workspace": workspace, "risks": shell_risks,
        }
        if name == "run_python":
            start_event["code"] = python_code[:2000]
        started = shellguard.audit(start_event)
        if not started.get("ok"):
            return {"ok": False, "tool": name,
                    "error": "审计日志不可写，已拒绝执行（shell / exec / 删除 / 工作区外写必须有审计）",
                    "hint": "检查 panel/data 目录的写权限与磁盘空间；审计恢复后重试",
                    "audit_error": started.get("error")}

    _conv_tools = ("todo_write", "run_in_background", "read_output", "stop_background", "list_jobs",
                   "download_file", "list_checkpoints", "undo", "search_codebase", "run_tests",
                   "diff_view", "env_info", "watch", "template", "notify", "schedule",
                   "copy_file", "archive", "screenshot", "capture_window", "capture_desktop",
                   # Office / PDF 写工具：handler 内自行桥接快照，只需要注入会话 id
                   "create_docx", "create_xlsx", "create_pptx",
                   "edit_docx", "edit_xlsx", "edit_pptx", "export_pdf", "pdf_pages")
    if name in _conv_tools:
        args = dict(args, _conv=str(payload.get("conv") or ""))   # 会话 id 由面板注入，模型不能伪造
    if name == "run_tests" and shell_command:
        args = dict(args, _resolved_command=shell_command, _framework=run_tests_framework)
    # checkpoint/undo：写类工具执行前自动快照（失败不阻断；只备份已存在文件）。
    # download_file 仅在 overwrite=true 且目标已存在时由 snapshot_before 自行判定。
    if name in ("write_file", "edit_file", "apply_patch", "delete_file", "move_file", "download_file"):
        try:
            from core import checkpoints as _checkpoints
            _checkpoints.snapshot_before(name, args, workspace, level, conv)
        except Exception:  # noqa: BLE001
            pass
    # 可选的取消回调：只能来自服务端 agent 执行面（HTTP 表单传不进来可调用对象）；
    # 旧调用方不传就完全不传这个关键字，保持 tools.run 既有签名/桩兼容。
    should_stop = payload.get("should_stop")
    if not callable(should_stop):
        should_stop = None
    if should_stop is not None and should_stop():
        return {"ok": False, "tool": name, "error": "已取消",
                "hint": "操作者已停止本轮，工具未执行"}

    hook_installed = False
    hook_previous = None
    if tool_name in OVERWRITE_SNAPSHOT_TOOLS:
        def _snapshot_on_overwrite(tool, hook_ws, paths, call_args):
            try:
                from core import checkpoints as _checkpoints
                _checkpoints.snapshot_paths(tool, hook_ws, paths, call_args, conv=conv)
            except Exception:  # noqa: BLE001 - 快照失败不能影响覆盖操作
                pass
        hook_previous = set_overwrite_hook(_snapshot_on_overwrite)
        hook_installed = True   # 只在本次执行期间安装，finally 清理，避免跨请求污染

    def _run_local():
        if should_stop is None:
            return local_tools.run(name, args, level, workspace, web_ok=web_ok)
        return local_tools.run(name, args, level, workspace, web_ok=web_ok,
                               should_stop=should_stop)

    try:
        if dynamic_exec.is_dynamic(name):
            result = dynamic_exec.run(name, args, workspace, level, conv=conv, should_stop=should_stop, approval=ticket or "")
        elif sandbox.is_host_tool(name):
            # 触宿主机工具走 core 的沙箱平台适配层；未启用/已显式接受 L0 时由 core
            # 调用 fallback（原 tools.run），沙箱启动失败则绝不回退。
            result = sandbox.run_tool(
                name, args, workspace, level,
                fallback=_run_local,
                values=values)
        else:
            result = _run_local()
    except sandbox.SandboxConsentRequired as exc:
        result = {"ok": False, "tool": name, "error": str(exc),
                  "hint": "到控制台右下「harness 功能（全局）」→「沙箱」确认降级风险后再试；确认前不会执行。"}
    except sandbox.SandboxError as exc:
        result = {"ok": False, "tool": name, "error": str(exc),
                  "hint": "沙箱未能启动或执行失败；不会绕过沙箱继续运行。"}
    except (PermissionError, ValueError, OSError) as exc:
        # paths.resolve_path 会因越界/符号链接逃逸抛错；未捕获就会变成 HTTP 500。
        # 这里转成结构化工具错误，模型能看懂并换路径，也能看到原因。
        result = {"ok": False, "tool": name, "error": str(exc),
                  "hint": "路径必须在工作区内；需要越界请用 full 权限并按提示确认"}
    finally:
        if hook_installed:
            set_overwrite_hook(hook_previous)
    result = local_i18n.localize_tool_result(
        name, result, local_i18n.normalize_lang(payload.get("lang")))
    if name in ("run_command", "run_python", "run_tests"):
        exit_code = None
        if name == "run_tests":
            try:
                parsed = json.loads(str(result.get("output") or "{}"))
                exit_code = parsed.get("exit_code") if isinstance(parsed, dict) else None
            except (TypeError, ValueError):
                exit_code = None
        else:
            m = re.search(r"exit=(-?\d+)", str(result.get("output") or ""))
            exit_code = int(m.group(1)) if m else None
        run_event = {"event": "shell-run", "tool": tool_name,
                     "exit": exit_code,
                     "ok": result.get("ok"), "elapsed": result.get("elapsed"),
                     "level": level, "role": role, "workspace": workspace,
                     "risks": shell_risks}
        if name == "run_python":
            run_event["code"] = python_code[:2000]
        else:
            run_event["command"] = shell_command[:2000]
        if name == "run_tests":
            run_event["framework"] = run_tests_framework
        shellguard.audit(run_event)
    if dynamic_exec.is_dynamic(name):
        dynamic_exec.audit_result(name, result, level=level, role=role, workspace=workspace)
    log(f"tool {tool_name} level={level} role={role or '-'} ok={result.get('ok')}")
    return result

def trust_suggestion(values: dict, role: str) -> dict:
    info = build_models(values).get(role) or {}
    rel = info.get("file") or ""
    # W3-08：参数量按主干权重算，内置 Engram 表不算进模型参数（旧配置缺 weights_size 时回退 size）
    size_for_params = info.get("weights_size")
    if size_for_params is None:
        size_for_params = info.get("size") or 0
    return trust_judge(gguf_meta(info.get("path") or ""), size_for_params,
                        quant_of(rel), info.get("family") or "", rel)


def trust_from_file(rel: str) -> dict:
    """建卡时还没写配置，直接按文件判（W3-08：单文件内嵌表不算进参数量）。"""
    path = resolve_path(rel)
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    try:
        table = engram_info(str(path))
        table_path = Path(str(table.get("path") or ""))
        if (table.get("present") and table.get("embedded")
                and table_path.resolve() == path.resolve()):
            size = max(0, size - int(table.get("size") or 0))
    except (OSError, ValueError):
        pass
    return trust_judge(gguf_meta(str(path) if rel else ""), size,
                        quant_of(rel), family_of(rel), rel)

def set_trust(payload: dict) -> dict:
    """改这张卡的 T1–T4/自定义信任、每卡轮次、工具权限与工具面（可一起改）。"""
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower()
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    raw_tools = payload.get("tools_level")
    has_tools = raw_tools not in (None, "")
    raw_tier = payload.get("tools_tier")
    has_tier = raw_tier not in (None, "")
    has_custom = "tools_custom" in payload
    update = {}
    has_trust = apply_trust_update(payload, values, role, update)
    has_surface = apply_surface_fields(payload, update)
    if not has_trust and not has_tools and not has_tier and not has_custom and not has_surface:
        raise ValueError("缺少要修改的项：trust / trust_base / limits / max_rounds / tools_level / tools_tier / tools_custom / tools_source / tools_mode / tools_mcp")
    section = "gpu" if role == "base" else role
    if has_tools:
        tools_level = str(raw_tools).strip().lower()
        if tools_level not in local_tools.LEVELS:
            raise ValueError("工具权限只能是 off / read / write / full")
        update["tools_level"] = tools_level
    if has_tier:
        tier = str(raw_tier).strip().lower()
        if tier not in TOOL_TIERS:
            raise ValueError("工具等级只能是 tier1 / tier2 / tier3 / custom")
        update["tools_tier"] = tier
    if has_custom:
        update["tools_custom"] = ",".join(normalize_custom_tools(payload.get("tools_custom")))
    backup_conf()
    update_conf({section: update})
    log(f"trust set: {role} -> {update}")
    return {"ok": True, "role": role, **trust_policy(parse_conf(), role)}


def load_conf_for_state() -> tuple[dict, str]:
    """读取配置，区分「不存在」与「存在但为空/损坏」。

    * 文件不存在：FileNotFoundError（前端显示明确的「找不到配置文件」）；
    * 文件存在但解析不出任何内容（空文件 / 损坏 / 读到一半被清空）：
      返回空配置 + 一句 warning，让 /api/state 照常出页面，而不是 500。
    """
    values = parse_conf()
    if values:
        return values, ""
    if not CONF.exists():
        raise FileNotFoundError(f"找不到配置文件: {CONF}")
    return {}, (f"配置文件为空或无法解析：{CONF}"
                "（当前按默认值显示；写配置前请先检查该文件是否损坏）")


def _read_comm(pid: int) -> str:
    try:
        return Path(f"/proc/{int(pid)}/comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _pid_looks_like_server(pid: int) -> bool:
    """PID 文件可能是上次运行的残留：只认「活着、且确实是 llama-server」的 PID。

    实现已收敛到 `core.proc_panel.pid_is_llama_server`（池、推荐、控制台共用一份），
    这里保留原名字给旧调用/测试用。
    """
    return pid_is_llama_server(pid)


def resolve_pid_uptime() -> tuple[int, int]:
    """PID 与已运行秒数。

    先读 PID 文件（脚本手动启动会写）；systemd 前台启动没有文件时直接问单元，
    否则服务明明在跑，面板却一直显示 PID=0、uptime=0。
    """
    pid, already = 0, 0
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8-sig").strip())
        already = int(time.time() - PID_FILE.stat().st_mtime)
    except (OSError, ValueError):
        pid, already = 0, 0
    if pid > 0 and _pid_looks_like_server(pid):
        return pid, max(0, already)
    if not IS_WIN:
        try:
            state = unit_state()
        except Exception:  # noqa: BLE001
            return 0, 0
        if state.get("active") == "active" and int(state.get("main_pid") or 0) > 0:
            return int(state["main_pid"]), monotonic_uptime(int(state.get("since_monotonic") or 0))
    return 0, 0


def build_state() -> dict:
    values, warning = load_conf_for_state()
    if warning:
        log(f"WARN {warning}")

    port = server_port(values)
    alive = health(port)
    loaded = loaded_model(port) if alive else None

    pid, uptime = resolve_pid_uptime()

    models_all = build_models(values)
    # 所有槽位都给前端：没有模型文件的空槽由前端过滤掉（不再显示「空卡槽」，2026-12-13）
    models = models_all
    active = cfg_get(values, "models", "active", "base").lower()
    if models and active not in models:
        active = next(iter(models))
    # 激活卡是空槽 / 文件不在磁盘上（比如清空后的 base）：页面显示落到第一张可用卡，
    # 只影响展示，不改写配置（真正启动前 ops 会再兜底一次）
    from modelcards import card_available, first_available_role

    if models and not card_available(models.get(active)):
        active = first_available_role(values, models) or active

    roles = {m["path"] for m in models_all.values() if m["path"]}
    others = []
    models_dir = ROOT / "models"
    if models_dir.is_dir():
        for item in sorted(models_dir.glob("*.gguf")):
            if str(item) in roles:
                continue
            others.append({"name": item.name, "size": image_size(item)})

    dynamic_tools = []
    try:
        from core import source_runtime
        dynamic_tools = source_runtime.external_records()
    except Exception:  # noqa: BLE001 - 动态来源坏了不影响控制台主状态
        dynamic_tools = []
    return {
        "root": str(ROOT),
        "conf": str(CONF),
        "warning": warning,
        "chat": chat_cfg(values),
        "web": {**web_cfg(values), "engines": local_tools.engine_status()},

        "server": {
            "host": cfg_get(values, "server", "host", "127.0.0.1"),
            "port": port,
            "base": f"http://127.0.0.1:{port}",
        },
        "running": alive,
        "pid": pid,
        "pid_alive": pid_alive(pid),
        "uptime": uptime,
        "loaded": loaded,
        "gpu": gpu_info(),
        "memory": memory_info(pid),
        "active": active,
        "models": models,
        # 生效方式元数据：前端据此把参数分成「启动 / 请求 / 外观」三栏
        "param_applies": PARAM_APPLIES,
        # 控制台「工具等级」：完整目录（勾自定义）与三档预设工具清单
        "tools": local_tools.catalog("full") + dynamic_tools,
        "toolTiers": local_tools.tier_catalog(),
        # http_local 的端口白名单（默认空 = 关闭；控制台只读展示，越界/面板端口仍由执行层拦截）
        "httpLocalAllowedPorts": list(tools_state().get("http_local_allowed_ports") or []),
        # 控制台自定义信任的基准；每卡最大轮次在 models.*.max_rounds。
        "trustPresets": trust_presets_map(),
        # download_file 的硬上限（MB）：工具默认单次 50MB，最多不超过这个全局值。
        "downloadMaxMb": max(1, min(4096, as_int(cfg_get(values, "tools", "download_max_mb", "512"), 512))),
        "pool": {**pool_cfg(values), "instances": pool_instance_info(values)},
        "other_files": others,
        "platform": "win" if IS_WIN else "linux",
        "auth": authguard.state_info(values),
        # 审计写不进去时非空：控制台/排障可以直接看到「审计已失效」（v0.3 / 审计 S4）
        "audit_warning": auditlog.warning(),
        "modelLook": modellook.state_look(),
        "settings": {
            "threads": as_int(cfg_get(values, "server", "threads", "8"), 8),
            "parallel": as_int(cfg_get(values, "server", "parallel", "1"), 1),
            "flash_attn": cfg_get(values, "gpu", "flash_attn", "on").lower() in ("on", "true", "1", "yes"),
            "vision": cfg_get(values, "vision", "enabled", "false").lower() == "true",
        },
        "job": JOB.snapshot(),
        "last_eval": last_eval(),
        "keepalive": keepalive_state(),
        "cache_types": sorted(CACHE_TYPES),
        "sampling": {k: cfg_get(values, "sampling", k, "") for k in SAMPLING_KEYS},
    }
