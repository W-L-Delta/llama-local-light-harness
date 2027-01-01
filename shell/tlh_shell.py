#!/usr/bin/env python3
# tlh_shell.py —— 独立窗口外壳 v2（GTK3 + WebKit2）：单实例；聊天 / 控制台双标签按需加载；
# [panel] token 自动登录（read_panel_token / login_url / redact_uri）；自检：python3 tlh_shell.py --check。
import fcntl
import json
import os
import re
import sys
import time
import traceback
from urllib.parse import parse_qs, quote, urlencode
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "shell.log")
LOCK = os.path.join(HERE, "shell.lock")
PANEL_PORT = 8090
PANEL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_PANEL_SCHEMES = frozenset({"http", "https"})
_URI_BAD_CHARS = re.compile(r"[\x00-\x20\x7f]")
CHAT_URL = "http://127.0.0.1:%d/chat" % PANEL_PORT
CONSOLE_URL = "http://127.0.0.1:%d/" % PANEL_PORT
TITLE = "TL Harness"
WMCLASS = "tlh"
_WINDOWS = []   # create 信号打开的额外窗口，保持引用防止被回收

# 默认不要关闭 WebKitGTK 合成/DMA-BUF：会强制软件光栅化（滚动/流式卡顿，backdrop-filter 磨砂失效）；
# 旧 NVIDIA/混合显卡若确需规避白屏，由操作者启动前显式 export WEBKIT_DISABLE_COMPOSITING_MODE=1 WEBKIT_DISABLE_DMABUF_RENDERER=1。

# GNOME manual 代理下 WebKit 连 127.0.0.1 也走代理而浏览器绕过 localhost，外壳会白屏；先塞
# NO_PROXY（给 libsoup 等下游看），WebKit 再用 NO_PROXY 模式覆盖（见 main）。
_NO_PROXY = "127.0.0.1,localhost,::1"


def _apply_no_proxy_env():
    for name in ("NO_PROXY", "no_proxy"):
        parts = [p for p in os.environ.get(name, "").split(",") if p]
        for host in _NO_PROXY.split(","):
            if host not in parts:
                parts.append(host)
        os.environ[name] = ",".join(parts)


_apply_no_proxy_env()


def _clean_uri(uri):
    """去首尾空白；含控制字符/空白/反斜杠的伪 URL 直接判无效（返回空串）。"""
    if not isinstance(uri, str):
        return ""
    text = uri.strip()
    if not text or _URI_BAD_CHARS.search(text) or "\\" in text:
        return ""
    return text


def is_panel_url(uri, *, port=PANEL_PORT):
    """严格判断是否「面板自身」URL：仅 http(s)+回环 host（127.0.0.1/localhost/::1）
    + 显式端口 8090；拒绝 userinfo、相似域名、其它端口/scheme 及含空白/控制/反斜杠的伪 URL。"""
    text = _clean_uri(uri)
    if not text:
        return False
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        got_port = parts.port
    except ValueError:
        return False
    if parts.scheme.lower() not in _PANEL_SCHEMES:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    if host not in PANEL_HOSTS:
        return False
    return got_port == port


def uri_action(uri, *, port=PANEL_PORT):
    """把导航/新窗口请求分三类（纯函数，GTK 不可用时也能单测）：``allow`` = 面板自身
    URL 或 ``about:blank``；``external`` = 外部 http(s)，交系统浏览器，绝不进 WebView；
    ``block`` = file:/data:/javascript:/blob: 等其它 scheme 与畸形 URL。"""
    if is_panel_url(uri, port=port):
        return "allow"
    text = _clean_uri(uri)
    if not text:
        return "block"
    if text.lower() == "about:blank":
        return "allow"
    try:
        scheme = urlsplit(text).scheme.lower()
    except ValueError:
        return "block"
    if scheme in _PANEL_SCHEMES:
        return "external"
    return "block"


def read_panel_token(root=None):
    """读 ``<root>/scripts/llama.conf.ini`` 的 ``[panel] token``；缺失/读失败/未设置 → 空串。
    规则与面板 ``config.parse_conf`` 对齐（审计 P3-7）：段名/键名不分大小写；跳过 ``#``/``;`` 注释行；
    普通键支持「空白 + #/;」行内注释；不剥引号；同名键/重复 [panel] 段取最后一次；返回值不落日志。"""
    root = root or os.environ.get("LLAMA_CPP_ROOT") or os.path.dirname(HERE)
    try:
        with open(os.path.join(root, "scripts", "llama.conf.ini"),
                  encoding="utf-8-sig", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return ""
    in_panel, token = False, ""
    for raw in lines:
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        header = re.match(r"^\[([^\]]+)\]$", line)
        if header:
            in_panel = header.group(1).strip().lower() == "panel"
            continue
        if not in_panel or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip().lower() != "token":
            continue
        marker = re.search(r"(?<=\s)[#;]", value) or re.match(r"[#;]", value)
        if marker is not None:
            value = value[:marker.start()]
        token = value.strip()
    return token


def login_url(target_url, token):
    """面板 URL → 一次性自动登录地址；token 为空或非面板 URL 时原样返回 target。
    ``<scheme>://<host>:<port>/?token=..&next=..``：next 仅 path 精确 ``/chat`` 保留，其余
    一律 ``/``；target 的 query 不进 next；原 ``?t=`` 缓存破坏参数附在末尾。"""
    if not token or not is_panel_url(target_url):
        return target_url
    parts = urlsplit(target_url)
    params = {"token": token, "next": "/chat" if parts.path == "/chat" else "/"}
    url = "%s://%s/?%s" % (parts.scheme, parts.netloc, urlencode(params, quote_via=quote))
    bust = parse_qs(parts.query).get("t")
    return url + ("&t=" + quote(bust[0], safe="") if bust else "")


def autologin_url(uri, token):
    """面板 URL 的自动登录地址；about:blank、非面板、token 为空或已带 token 参数的原样返回。"""
    if not token or not is_panel_url(uri):
        return uri
    if "token" in parse_qs(urlsplit(uri).query):
        return uri
    return login_url(uri, token)


def redact_uri(uri):
    """把 URI query 里 ``token`` 参数的值换成 ``***``；非 URL 或无此参数时原样返回。
    只替换原始 query 里的 ``token=...``，保留其它参数的编码/顺序与 ``#fragment``。"""
    if not isinstance(uri, str) or "?" not in uri or "token=" not in uri:
        return uri
    try:
        parts = urlsplit(uri)
    except ValueError:
        return uri
    if not parts.scheme and not parts.netloc:
        return uri
    head, sep, frag = uri.partition("#")
    path, mark, query = head.partition("?")
    query = re.sub(r"(^|&)token=[^&]*", r"\1token=***", query)
    return path + mark + query + sep + frag


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg.rstrip() + "\n")
    except OSError:
        pass


def already_running():
    """返回 True 表示已有实例在跑（这次直接退出，避免开第二个窗口）"""
    fh = open(LOCK, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    globals()["_LOCK_HANDLE"] = fh  # 保持引用，进程存活期间锁才有效
    return False


def _proxy_probe():
    """Gio 解析本机地址时会不会走代理？浏览器绕过 localhost，外壳以前不绕。"""
    try:
        from gi.repository import Gio
        proxies = Gio.ProxyResolver.get_default().lookup(CHAT_URL, None)
        if proxies:
            print("本机代理        =", " / ".join(proxies))
        else:
            print("本机代理        = 直连（无代理）")
    except Exception as e:
        print("本机代理        = 查询失败:", e)


def check():
    print("DISPLAY         =", os.environ.get("DISPLAY"))
    print("WAYLAND_DISPLAY =", os.environ.get("WAYLAND_DISPLAY"))
    print("XDG_SESSION_TYPE=", os.environ.get("XDG_SESSION_TYPE"))
    print("NO_PROXY        =", os.environ.get("NO_PROXY") or "（未设置）")
    print("外壳策略        = 启动时强制本机直连（NO_PROXY / WebKit NO_PROXY）")
    _proxy_probe()
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        print("GTK             =", Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version())
    except Exception as e:
        print("GTK             = 失败:", e)
        return 2
    for ver in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", ver)
            from gi.repository import WebKit2  # noqa: F401
            print("WebKit2         =", ver)
            return 0
        except Exception:
            continue
    print("WebKit2         = 不可用")
    return 2


def main():
    if already_running():
        log("已有实例在运行，本次启动直接退出")
        return 0
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk, GLib, Gdk

        WebKit = None
        for ver in ("4.1", "4.0"):
            try:
                gi.require_version("WebKit2", ver)
                from gi.repository import WebKit2 as WebKit  # noqa: F401
                break
            except Exception:
                continue
        if WebKit is None:
            log("错误：找不到 WebKit2")
            return 2

        # 关掉 WebKit 的页面缓存，避免面板更新了页面却仍显示旧版
        try:
            ctx = WebKit.WebContext.get_default()
            ctx.set_cache_model(WebKit.CacheModel.DOCUMENT_VIEWER)
            settings = WebKit.Settings.get_default()
            settings.set_enable_page_cache(False)
        except Exception as e:
            log("关闭页面缓存失败（忽略）: %r" % (e,))

        # 本机直连：GNOME manual 代理会拦 127.0.0.1，浏览器绕过 localhost 而 WebKit 不绕。
        # 不同 WebKit2 版本 API 不同，逐个探测；都失败时还有模块级 NO_PROXY 兜底。
        proxy_mode = "env"
        try:
            ctx = WebKit.WebContext.get_default()
            mode = None
            for enum_name in ("NetworkProxyMode", "NetworkProxySettingsMode"):
                mode = getattr(getattr(WebKit, enum_name, None), "NO_PROXY", None)
                if mode is not None:
                    break
            applied = False
            if mode is not None:
                setter = getattr(ctx, "set_network_proxy_mode", None)
                if setter is not None:
                    try:
                        setter(mode)
                        applied, proxy_mode = True, "webcontext-mode"
                    except Exception:
                        pass
                if not applied:
                    setter = getattr(ctx, "set_network_proxy_settings", None)
                    if setter is not None:
                        try:
                            setter(mode, None)
                            applied, proxy_mode = True, "webcontext-settings"
                        except Exception:
                            pass
            if not applied and mode is not None:
                ns_cls = getattr(WebKit, "NetworkSession", None)
                ns_get = getattr(ns_cls, "get_default", None) if ns_cls is not None else None
                session = ns_get() if ns_get is not None else None
                setter = getattr(session, "set_proxy_settings", None) if session is not None else None
                if setter is not None:
                    try:
                        setter(mode, None)
                        applied, proxy_mode = True, "network-session"
                    except Exception:
                        pass
        except Exception as e:
            log("设置 WebKit 本机直连失败（忽略）: %r" % (e,))
        log("代理：本机直连（%s; NO_PROXY=%s）" % (proxy_mode, os.environ.get("NO_PROXY", "")))

        GLib.set_prgname(WMCLASS)
        GLib.set_application_name(TITLE)

        log("启动 DISPLAY=%s WAYLAND_DISPLAY=%s" % (os.environ.get("DISPLAY"), os.environ.get("WAYLAND_DISPLAY")))
        token = read_panel_token()   # 启动时读一次；切换 L1 后重开外壳生效
        log("访问口令        = " + ("已设置（自动登录）" if token else "未设置"))

        win = Gtk.Window(title=TITLE)
        win.set_default_size(1280, 860)
        win.set_wmclass(WMCLASS, WMCLASS)   # 让 Dock/任务栏认出这是同一个应用
        # 图标：优先外壳目录的 icon.png；没有就用仓库里的 app.png（和桌面入口同一张）
        icon = next((p for p in (os.path.join(HERE, "icon.png"),
                                 os.path.join(HERE, "..", "web", "assets", "app.png"))
                     if os.path.isfile(p)), "")
        if icon:
            try:
                win.set_icon_from_file(icon)
            except Exception as e:
                log("设置图标失败（忽略）: %r" % (e,))

        # 页面 → 外壳 的桥：window.__llamaShell({type:"open-console"|"open-chat"})，两个页面都会注入
        shell_actions = {}

        def on_shell_message(_ucm, value):
            try:
                raw = value.get_js_value().to_string() if hasattr(value, "get_js_value") else value.to_string()
            except Exception:
                raw = ""
            log("页面消息: " + str(raw)[:200])
            try:
                kind = json.loads(raw).get("type", "")
            except Exception:
                kind = ""
            fn = shell_actions.get(kind)
            if fn is not None:
                GLib.idle_add(lambda: (fn(), False)[1])
            return False

        def make_view():
            v = WebKit.WebView()
            fail_tries = {"n": 0}

            try:
                ucm = v.get_user_content_manager()
                ucm.register_script_message_handler("llama")
                ucm.connect("script-message-received::llama", on_shell_message)
            except Exception as e:
                log("注册脚本消息失败（忽略）: %r" % (e,))

            def on_load_changed(_v, ev):
                if ev != WebKit.LoadEvent.FINISHED:
                    return
                fail_tries["n"] = 0   # 成功加载后重置自动重试计数
                js = ("window.__llamaShell=function(m){try{"
                      "window.webkit.messageHandlers.llama.postMessage(JSON.stringify(m));"
                      "}catch(e){}};")
                try:
                    _v.run_javascript(js, None, None, None)
                except Exception as e:
                    log("注入 shell 桥失败（忽略）: %r" % (e,))

            def open_external(uri):
                """外部 http(s) 链接交系统浏览器；失败只记日志，绝不回落进 WebView。"""
                try:
                    Gtk.show_uri(None, autologin_url(uri, token), Gdk.CURRENT_TIME)
                    return True
                except Exception as exc:
                    log("交给系统浏览器失败: %r" % (exc,))
                    return False

            def on_create(_view, action):
                """window.open / target=_blank：仅面板 URL 在 WebView 开新窗；外站 http(s)
                交系统浏览器，其它 scheme 拒绝；面板 URL 经 autologin_url 补一次性登录参数。"""
                try:
                    req = action.get_request()
                    uri = req.get_uri() if req else ""
                except Exception:
                    uri = ""
                if not uri:
                    return None
                verdict = uri_action(uri)
                if verdict == "external":
                    log("新窗口外链交给系统浏览器: " + redact_uri(uri))
                    open_external(uri)
                    return None
                if verdict != "allow":
                    log("拒绝在 WebView 打开非面板 URL: " + redact_uri(uri))
                    return None
                log("新窗口打开面板 URL: " + redact_uri(uri))
                try:
                    new_view = make_view()
                    new_view.load_uri(autologin_url(uri, token))
                    win = Gtk.Window(title=TITLE)
                    win.set_default_size(1000, 800)
                    win.add(new_view)
                    win.show_all()
                    _WINDOWS.append(win)

                    def on_destroy(w):
                        try:
                            _WINDOWS.remove(w)
                        except ValueError:
                            pass

                    win.connect("destroy", on_destroy)
                except Exception as exc:
                    log("新窗口失败（忽略）: %r" % (exc,))
                return None

            def on_fail(_view, _evt, uri, error):
                log("加载失败 %s: %s" % (redact_uri(uri), getattr(error, "message", error)))
                # 面板可能比外壳晚几秒才起来：自动重试，别留死掉的错误页；手动重启面板也会走到这里。
                fail_tries["n"] += 1
                if fail_tries["n"] <= 20:
                    GLib.timeout_add_seconds(
                        2, lambda: (_view.load_uri(uri), False)[1])

            def on_decide(view, decision, decision_type):
                """主框架导航白名单：只允许面板自身 URL 与 about:blank（严格 urlsplit 校验
                scheme/host/port）；外部 http(s) 交系统浏览器，其它 scheme ignore，防顶掉单页界面。"""
                try:
                    if decision_type != WebKit.PolicyDecisionType.NAVIGATION_ACTION:
                        return False
                    action = decision.get_navigation_action()
                    req = action.get_request() if action else None
                    uri = (req.get_uri() if req else "") or ""
                    if not uri:
                        return False
                    verdict = uri_action(uri)
                    if verdict == "allow":
                        return False
                    decision.ignore()
                    if verdict == "external":
                        log("外部导航交给系统浏览器: " + redact_uri(uri))
                        open_external(uri)
                    else:
                        log("拦截非白名单导航: " + redact_uri(uri))
                    return True
                except Exception as exc:
                    log("decide-policy 异常: %r" % (exc,))
                return False

            try:
                v.connect("create", on_create)
                v.connect("load-failed", on_fail)
                v.connect("decide-policy", on_decide)
                v.connect("load-changed", on_load_changed)
            except Exception as e:
                log("挂载信号失败: %r" % (e,))
            return v

        chat = make_view()
        chat.load_uri(login_url(CHAT_URL + "?t=" + str(int(time.time())), token))
        console = make_view()
        console_state = {"loaded": False}

        nb = Gtk.Notebook()
        nb.set_tab_pos(Gtk.PositionType.TOP)
        nb.set_show_tabs(False)   # 用顶部的「聊天 / 控制台」按钮切换，标签栏省掉
        nb.append_page(chat, Gtk.Label(label="聊天"))
        nb.append_page(console, Gtk.Label(label="控制台"))

        def ensure_console_loaded():
            """控制台页首次真正需要时才 load（省内存）；切页/浮出/浮出刷新都走这里，已加载不重复 load。"""
            if console_state["loaded"]:
                return
            console_state["loaded"] = True
            console.load_uri(login_url(CONSOLE_URL, token))
            log("加载控制台")

        def on_switch(_nb, _page, idx):
            if idx == 1:
                ensure_console_loaded()

        nb.connect("switch-page", on_switch)

        # ---- 浮出 / 收回控制台（浮出后同一时刻只有一个窗口）----
        float_win = {"win": None}

        def reattach_console(select=True):
            parent = console.get_parent()
            if parent is not None:
                parent.remove(console)
            if nb.get_n_pages() == 1:
                nb.append_page(console, Gtk.Label(label="控制台"))
            if select:
                nb.set_current_page(1)

        def update_float_btn():
            try:
                float_btn.set_label("收回" if float_win["win"] is not None else "浮出")
            except Exception:
                pass

        def do_float():
            if float_win["win"] is not None:
                float_win["win"].present()
                return
            ensure_console_loaded()   # 没点过「控制台」也要先加载，否则浮出去是空白 WebKit
            w = Gtk.Window(title="TL Harness 控制台")
            w.set_default_size(1280, 860)
            try:
                w.set_wmclass(WMCLASS, WMCLASS)
            except Exception:
                pass
            if console.get_parent() is not None:
                console.get_parent().remove(console)     # 从 notebook 摘下来
            hb = Gtk.HeaderBar()
            hb.set_show_close_button(True)
            hb.props.title = "TL Harness 控制台"
            dock_btn = Gtk.Button(label="收回")
            dock_btn.connect("clicked", lambda *_: do_dock())
            hb.pack_start(dock_btn)
            w.set_titlebar(hb)
            w.add(console)
            # 点窗口 X 等于「收回」，不能直接把 WebView 一起销毁
            w.connect("delete-event", lambda *_: (do_dock(), True)[1])
            w.connect("destroy", lambda *_: (float_win.update({"win": None}), update_float_btn()))
            w.show_all()
            float_win["win"] = w
            update_float_btn()
            log("控制台已浮出")

        def do_dock():
            w = float_win["win"]
            if w is None:
                return
            float_win["win"] = None
            try:
                w.remove(console)      # 先把 view 摘出来，别被窗口 destroy 一起带走
            except Exception:
                pass
            try:
                w.destroy()
            except Exception:
                pass
            reattach_console(select=True)
            update_float_btn()
            log("控制台已收回")

        def switch_console():
            w = float_win["win"]
            if w is not None:          # 已浮出：聚焦那个窗口，不再切/不用再开
                w.present()
                return
            ensure_console_loaded()
            nb.set_current_page(1)

        def reload_current():
            # 浮出时窗口里只有控制台：刷新必须刷它，不能按 notebook 的当前页（聊天）来
            if float_win["win"] is not None:
                ensure_console_loaded()
                console.reload()
                return
            idx = nb.get_current_page()
            if idx == 1:
                console.reload()
            else:
                # 聊天页软刷新：只重取数据，保留打开的弹窗和进行中的后台回合订阅。
                try:
                    chat.run_javascript("window.tlhSoftRefresh&&window.tlhSoftRefresh()", None, None, None)
                except Exception:
                    chat.reload()

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.props.title = TITLE

        def btn(label, fn):
            b = Gtk.Button(label=label)
            b.connect("clicked", lambda *_: fn())
            header.pack_start(b)
            return b

        btn("刷新", reload_current)
        btn("聊天", lambda: nb.set_current_page(0))
        btn("控制台", switch_console)
        float_btn = btn("浮出", do_float)

        # 页面里的「控制台 / 对话」按钮也走这里
        shell_actions["open-console"] = switch_console
        shell_actions["open-chat"] = lambda: nb.set_current_page(0)

        win.set_titlebar(header)
        win.add(nb)
        win.connect("destroy", Gtk.main_quit)
        win.show_all()
        log("窗口已显示")
        Gtk.main()
        log("窗口关闭")
        return 0
    except Exception:
        log("崩溃:\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(check())
    raise SystemExit(main())
