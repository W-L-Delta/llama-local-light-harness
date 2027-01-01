#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TL Harness 控制台 —— 本地 Web 面板（仅用 Python 标准库）。

功能:
  * 查看 llama-server 运行状态 / 已加载模型 / 显存占用
  * 在 4 个本地模型之间切换（写入 [models] active 后重启）
  * 调节 -ngl / -c / 线程 / 并发 / KV cache 类型 / flash-attn / mmproj
  * 一键重启、停止、跑一次对话测速（tok/s），日志实时查看

用法:
    python app.py                # http://127.0.0.1:8090
    python app.py --port 8095

环境变量:
    LLAMA_CPP_ROOT    默认取 panel/app.py 的上两级目录（安装根目录）
    LLAMA_PANEL_CONF  覆盖 ini 路径（测试用）
"""

# app.py 的模块级导入同时是路由的「A 命名空间」：panel/api/*.py 用 A.<name> 取这些符号，
# 本文件内部通常并不直接引用，因此整份豁免 F401。
# 防止死导入重新堆积的守卫：tests/test_module_references.py::AppNamespaceTest。
# ruff: noqa: F401

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import tools as local_tools
from agent import context_archive
from config import (
    ROOT,
    CONF,
    parse_conf,
    cfg_get,
    backup_conf,
    update_conf,
    resolve_path,
)
from core import approval, authguard, l1auth, modellook, sandbox, scheduler, scheduler_exec, shellguard
from core.panelpaths import (
    SCRIPTS,
    LOGS,
    IS_WIN,
    LAUNCHER,
    UI_FILE,
    CREATE_NO_WINDOW,
    DATA_DIR,
    SESS_FILE,
    SKIN_DIR,
    VENDOR_DIR,
    VENDOR_MIME,
    SKIN_MIME,
    log,
    fatal,
)
from core.tuning import (
    tuning_reference,
    recommend_card,
    apply_recommend,
)
from core.tuner import (
    TuneBusy,
    TuneError,
    tune_cancel,
    tune_revert,
    tune_start,
    tune_status,
)
from core.panelhwinfo import (
    decode_bytes,
    load_vram_cache,
    save_vram_cache,
    memory_info,
    gpu_info,
)
from core.panelproc import (
    panel_running,
    open_browser,
    conf_set_active,
    POOL_PORT_BASE,
    pool_cfg,
    pool_port_map,
    plan_pool_ports,
    pool_ports_text,
    port_in_use,
    port_owner_hint,
    pool_instance_info,
    stop_pool_instance,
    pool_instance_cmd,
    control_cmd,
    tail_text,
    health,
    keepalive_cached,
    set_keepalive,
    _keepalive_refresh_async,
)
from core.panelsess import (
    load_index,
    load_sessions,
    save_sessions,
    SessionConflict,
    web_cfg,
    chat_cfg,
    tools_state,
)
from core.panelfs import (
    fs_attach,
    fs_list,
    fs_mkdir,
    fs_move,
    _protected_path_reason,
)
from core.pickfile import KINDS as PICK_FILE_KINDS, pick_file
from core.llama_bin import (
    scan_candidates as llama_scan,
    server_info as llama_info,
    validate_server_exe,
)
from trust import (
    TRUST_LEVELS,
    TRUST_ASK_MODES,
)
from models import (
    ROLE_KEY_RE,
    RESERVED_SECTIONS,
    gguf_meta,
    mmproj_dim_ok,
    mmproj_identity,
    mmproj_matches,
    model_base_name,
    split_of,
    conf_delete,
    all_roles,
    as_int,
    card_available,
    first_available_role,
    scan_models,
    build_models,
    save_name,
    save_prompt,
    save_avatar,
    drop_role_data,
)

from core.helpers import as_bool, is_loopback_host
from core.jobrunner import JOB
from core.keepalive import (EXIT_FLAG, mark_exit_keepalive,
                            restore_keepalive_async, take_exit_keepalive)
from ctl import (
    apply_tool_config,
    build_state,
    exec_tool,
    set_trust,
    trust_from_file,
    trust_suggestion,
)
from tool_surface_admin import preview_tool_surface
from httpbase import PanelHTTPBase, is_client_disconnect
from ops import OpsMixin

MAX_BODY = 1 << 20
MAX_BODY_SESSIONS = 64 << 20       # 会话接口单独放宽（图片以 data URL 存在消息里）
# 附件上传是一张图的 base64，1MB 装不下；agent 接口要收文本附件正文，也得放宽。
# 注意这些只是"请求体上限"，真正的业务上限在 agent/attachments.py 与 prompt.attach_files。
BODY_LIMITS = {
    "/api/sessions": MAX_BODY_SESSIONS,
    "/api/agent/upload": 16 << 20,
    "/api/agent/stream": 8 << 20,
    "/api/agent/run": 8 << 20,
}
PANEL_PORT = 8090
SERVER: ThreadingHTTPServer | None = None
PAGE_PATHS = frozenset({"/", "/index.html", "/chat", "/chat.html"})


def vendor_file(rel: str) -> Path:
    """静态第三方资源（KaTeX 等）只允许落在 web/vendor 下。"""
    base = VENDOR_DIR.resolve()
    target = (base / rel.replace("/", os.sep)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise PermissionError("静态资源路径越界") from None
    return target


def skin_file(rel: str) -> Path:
    """皮肤资源只允许落在 web/skins 下。"""
    base = SKIN_DIR.resolve()
    target = (base / rel.replace("/", os.sep)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise PermissionError("皮肤路径越界") from None
    return target


# 模型外观（主题色 / 聊天背景）—— 路由通过 A.xxx 调用，所以在这里挂成模块级别名
shellguard_tail = shellguard.tail
model_look = modellook.state_look
model_background = modellook.background_bytes
model_public_entry = modellook.public_entry
save_model_theme = modellook.save_color
save_model_background = modellook.save_background
clear_model_background = modellook.clear_background


# --------------------------------------------------------------------------
# 一键推荐：按卡设置 + 硬件预算（GGUF 解析见 core/gguf.py）
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# 模型信任等级：问不问 / 问多细 / 能连用几步（和工具权限是两回事）
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# HTTP 服务
# --------------------------------------------------------------------------
def internal_error(handler, exc: BaseException):
    """500 只回「内部错误 + 错误号」：异常类型、绝对路径、堆栈只写 panel.log。

    以前直接把 `f"{type(exc).__name__}: {exc}"` 回给客户端，等于把本机路径和内部
    结构送出去（审计 Q4 / P3-9）。错误号用于把界面截图和日志对上。

    B-19：客户端提前断开（WinError 10053/10054、ConnectionReset/Aborted 等）不是
    内部错误——只留一行简洁记录、不写 Traceback，也不再往已断的连接回 500。
    """
    if is_client_disconnect(exc):
        try:
            handler.close_connection = True
        except Exception:  # noqa: BLE001 - 假 handler 可能没有该属性
            pass
        log(f"客户端已断开 {type(exc).__name__}: {exc}")
        return None
    err_id = secrets.token_hex(4)
    log(f"内部错误 {err_id} {type(exc).__name__}: {exc}\n{traceback.format_exc()}")
    return handler._error(f"内部错误（错误号 {err_id}）", 500)


class Handler(OpsMixin, PanelHTTPBase):
    def do_GET(self):
        if not self._guard():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # 自动登录引导：页面路由带有效 ?token= 时，只回 303 + Set-Cookie 跳到白名单
        # 内的站内路径（口令不再留在地址栏/历史记录），不再带 token 继续渲染页面。
        # P2-3：?token= 只在登录入口（GET / 或 /index.html）由 _guard 接受并在这里换成
        # cookie + 303；API/静态/其它页面带 query token 不认证（只认 header / cookie）。
        if path in PAGE_PATHS:
            token = authguard.panel_token()
            if token and query.get("token") and authguard.check(token, {}, query):
                return self._send(303, b"", "text/plain; charset=utf-8", [
                    ("Set-Cookie", authguard.cookie_header(token)),
                    ("Location", authguard.safe_next(query.get("next"))),
                ])

        if path in ("/", "/index.html"):
            try:
                body = UI_FILE.read_bytes()
            except OSError:
                return self._error("ui.html 缺失", 500)
            return self._send(200, body, "text/html; charset=utf-8")
        if path in ("/chat", "/chat.html"):
            try:
                body = (ROOT / "web" / "chat.html").read_bytes()
            except OSError:
                return self._error("web\\chat.html 缺失", 500)
            return self._send(200, body, "text/html; charset=utf-8")
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path.startswith("/assets/") or path.startswith("/ui-assets/"):
            return self._asset(path)

        try:
            import api
            fn = api.GET_ROUTES.get(path)
            if fn:
                return fn(self, path, query, sys.modules[__name__])
            for prefix, fn in api.GET_PREFIXES:
                if path.startswith(prefix):
                    return fn(self, path, query, sys.modules[__name__])
            return self._error("not found", 404)
        except FileNotFoundError as exc:
            return self._error(str(exc), 500)
        except Exception as exc:  # noqa: BLE001
            return internal_error(self, exc)

    def do_POST(self):
        if not self._guard():
            return
        path = urllib.parse.urlparse(self.path).path

        try:
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            length = int(raw_len)
        except (TypeError, ValueError):
            # 非法长度：body 边界不可信，直接 400 并关连接（不能留着让下个请求错位）
            self.close_connection = True
            return self._error("invalid Content-Length", 400)
        if length < 0:
            # 负数会让 rfile.read(-1) 一直等 EOF，把 handler 线程挂住
            self.close_connection = True
            return self._error("invalid Content-Length", 400)
        try:
            limit = BODY_LIMITS.get(path, MAX_BODY)
            if length > limit:
                # 必须把 body 读完，否则同一条 keep-alive 连接上的后续请求会错位
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                self.close_connection = True
                return self._error(f"body too large（上限 {limit // 1024} KB）", 413)
            payload = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except Exception:  # noqa: BLE001
            return self._error("invalid json", 400)
        # 所有路由都按 dict 取字段（payload.get），统一在这里挡住 []/字符串/null，
        # 否则各路由会 AttributeError 500。
        if not isinstance(payload, dict):
            return self._error("JSON body must be object", 400)

        try:
            import api
            fn = api.POST_ROUTES.get(path)
            if fn:
                return fn(self, path, payload, sys.modules[__name__])
            return self._error("not found", 404)
        except Exception as exc:  # noqa: BLE001
            return internal_error(self, exc)


def shutdown():
    global SERVER
    if SERVER:
        SERVER.shutdown()

def main():
    global PANEL_PORT, SERVER
    if not IS_WIN and not os.environ.get("XDG_RUNTIME_DIR"):
        runtime = f"/run/user/{os.getuid()}"
        if os.path.isdir(runtime):
            os.environ["XDG_RUNTIME_DIR"] = runtime
    parser = argparse.ArgumentParser(description="TL Harness 控制台")
    parser.add_argument("--port", type=int, default=int(os.environ.get("LLAMA_PANEL_PORT", "8090")))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器；已在运行则只打开浏览器")
    args = parser.parse_args()

    # 安全：只监听本机回环。面板没有鉴权，暴露到 LAN 等于把 shell/文件工具送人，
    # 而且 _guard 的 Host 白名单要靠「浏览器只能从回环地址访问」才成立
    # （否则把网卡 IP 加进白名单，DNS rebinding 防护就失效了）。
    host_arg = str(args.host or "").strip()
    if not is_loopback_host(host_arg):
        message = (
            "安全限制：面板只允许监听本机回环地址（127.0.0.1 / ::1 / localhost），"
            f"拒绝 --host {host_arg or '(空)'}。\n"
            "原因：面板只靠回环 + Host/Origin 校验；把网卡 IP 放开会引入 DNS rebinding 风险。\n"
            "需要从别的机器访问请用 SSH 端口转发（也可以用 [panel] token 加一道口令，\n"
            "但那只是防同机/同网的随手调用，不是公网认证方案）：\n"
            f"  ssh -L {args.port}:127.0.0.1:{args.port} 账号@这台机器"
        )
        log("错误: " + message.replace("\n", " | "))
        try:
            print(message, file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass
        return 2

    global PANEL_PORT
    PANEL_PORT = args.port
    Handler.panel_port = args.port
    Handler.bind_host = args.host
    url = f"http://{args.host}:{PANEL_PORT}"

    if not CONF.exists():
        return fatal(f"找不到配置文件：\n{CONF}")
    if not LAUNCHER.exists():
        log(f"警告: 找不到 {LAUNCHER}，启动/重启会失败")

    # L1 保留网络：请求/实际生效为 L1 时自动准备访问口令；失败只告警不阻断启动
    # （工具守卫会拒绝未带 token 的 L1 工具，此间可改回 L2/L3 或修好配置后重试）。
    try:
        l1auth.ensure_for_current()
    except (authguard.TokenError, l1auth.L1AuthError) as exc:
        log("警告: " + str(exc))

    # 单实例：已经有一个面板在跑，就只把浏览器叫出来。
    if panel_running(args.host, PANEL_PORT):
        log(f"面板已在运行: {url}")
        if args.open:
            open_browser(authguard.login_url(url, "/"))
        return 0

    try:
        httpd = ThreadingHTTPServer((args.host, PANEL_PORT), Handler)
    except OSError as exc:
        return fatal(
            f"端口 {PANEL_PORT} 无法监听：{exc}\n"
            f"可能被其他程序占用；可用 --port 换一个端口。"
        )

    httpd.daemon_threads = True
    SERVER = httpd
    # 回收上次异常退出遗留的本安装沙箱资源（profile/SID/别名/ACE）。
    # 放在单实例/端口检查之后、开始 serve 之前：另一个面板在跑时不会误伤它的资源；
    # 清理失败只记日志，绝不阻塞启动（SEC-01）。
    try:
        _sandbox_cleaned = sandbox.cleanup_on_startup()
        if _sandbox_cleaned and (_sandbox_cleaned.get("profiles")
                                 or _sandbox_cleaned.get("errors")):
            log(f"沙箱启动清理：{_sandbox_cleaned}")
    except Exception as exc:  # noqa: BLE001
        log(f"沙箱启动清理失败（已忽略）：{type(exc).__name__}: {exc}")
    # 上下文归档启动清理：按保留配额淘汰旧归档；失败只记日志，不阻塞启动。
    try:
        _archive_cleaned = context_archive.cleanup()
        if _archive_cleaned and _archive_cleaned.get("removed"):
            log(f"上下文归档启动清理：{_archive_cleaned}")
    except Exception as exc:  # noqa: BLE001
        log(f"上下文归档启动清理失败（已忽略）：{type(exc).__name__}: {exc}")
    # 定时固定命令（schedule）：注入沙箱执行器并启动 daemon 调度线程；失败只记日志不阻塞启动。
    try:
        scheduler.set_runner(scheduler_exec.run_scheduled_command)
        scheduler.start_scheduler()
    except Exception as exc:  # noqa: BLE001
        log(f"调度器启动失败（已忽略）：{type(exc).__name__}: {exc}")
    # 后台先查一次保活状态：PowerShell 要 2s，别让第一个 /api/state 干等
    _keepalive_refresh_async()
    restore_keepalive_async()
    log(f"配置: {CONF}")
    log(f"服务: {url}")
    if authguard.panel_token():
        log("鉴权: 已启用 [panel] token（浏览器自动登录；也可 /?token=... 进入）")
    else:
        _auth_warn = authguard.warning()
        if _auth_warn:
            log("提示: " + _auth_warn)
    log("Ctrl+C 停止")
    if args.open:
        threading.Timer(0.6, lambda: open_browser(authguard.login_url(url, "/"))).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            httpd.server_close()
        finally:
            # 退出时停调度线程（不再启动新任务；正在跑的命令由沙箱/子进程自身超时收尾）。
            try:
                scheduler.stop_scheduler(2.0)
            except Exception:  # noqa: BLE001
                pass
            # 退出时回收本安装记录的沙箱资源；/api/exit、/api/quit 触发的
            # shutdown() 也会走到这里。任务可能仍在收尾，失败只记日志。
            try:
                _sandbox_cleaned = sandbox.cleanup_on_exit()
                if _sandbox_cleaned and (_sandbox_cleaned.get("profiles")
                                         or _sandbox_cleaned.get("errors")):
                    log(f"沙箱退出清理：{_sandbox_cleaned}")
            except Exception as exc:  # noqa: BLE001
                log(f"沙箱退出清理失败（已忽略）：{type(exc).__name__}: {exc}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
