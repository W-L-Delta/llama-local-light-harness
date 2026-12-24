"""面板鉴权（可选 token）与「共享主机」提示。

默认行为不变：**没配 token 时和以前完全一样** —— 只靠回环绑定 + Host/Origin
白名单。这一层针对的是「同一台机器上的其它账户/进程」，不是公网访问：
面板只监听 127.0.0.1，远程请用 SSH 端口转发。

配了 `[panel] token = ...` 之后（L1 请求/生效时由 `core.l1auth` 自动生成）：

* 浏览器：访问 `http://127.0.0.1:8090/?token=<口令>&next=<站内路径>` 一次，页面
  路由校验通过后回 303 + HttpOnly cookie 并跳到 `safe_next` 白名单内的路径，口令
  不会留在地址栏里；启动器用 `login_url()` 构造这个自动登录地址。
* 脚本：带 `X-Panel-Token: <口令>` 或 `Authorization: Bearer <口令>`。
* `?token=` 只允许登录入口（`GET /` 或 `GET /index.html`，见 `is_login_entry`）
  使用；其它路径（`/api/*`、`/chat`、静态资源等）只认 header 或 cookie，
  避免口令跟着任意 URL 进浏览器历史、代理日志或 Referer（审计 P2-3）。

**明确边界**：这是「共享主机上不让人随手调 API」，不是面向公网的认证方案
（没有 TLS、没有限速、没有多账户体系）。
"""
from __future__ import annotations

import hmac
import html
import os
import secrets
import threading
import urllib.parse
from pathlib import Path

from config import CONF, cfg_get, parse_conf

COOKIE_NAME = "llama_panel_token"
COOKIE_MAX_AGE = 7 * 24 * 3600

_TOKEN_CACHE = {"key": None, "token": ""}
_ENSURE_LOCK = threading.Lock()
_SAFE_NEXT_PATHS = frozenset({"/", "/chat", "/chat.html", "/index.html"})
# P2-3：?token= 只允许在登录入口使用（GET / 或 GET /index.html）；登录路由把有效的
# query token 换成 HttpOnly cookie 后 303。其它路径只认 header / cookie。
LOGIN_PATHS = frozenset({"/", "/index.html"})


class TokenError(RuntimeError):
    """访问口令自动生成/写入失败；消息里不含口令本体。"""


def token_of(values: dict) -> str:
    """从已解析的 conf 里取 `[panel] token`。"""
    try:
        return str(cfg_get(values or {}, "panel", "token", "") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def panel_token() -> str:
    """按 conf 的 mtime+size 缓存，避免每个请求都读一遍文件。"""
    try:
        st = CONF.stat()
        key = (str(CONF), st.st_mtime_ns, st.st_size)
    except OSError:
        return ""
    if _TOKEN_CACHE["key"] != key:
        try:
            _TOKEN_CACHE["token"] = token_of(parse_conf())
        except Exception:  # noqa: BLE001
            _TOKEN_CACHE["token"] = ""
        _TOKEN_CACHE["key"] = key
    return _TOKEN_CACHE["token"]


def _err_text(exc: BaseException, secret: str = "") -> str:
    """错误摘要：去掉可能夹带的口令本体，并限制长度。"""
    text = str(exc) or type(exc).__name__
    if secret:
        text = text.replace(secret, "***")
    return text[:300]


def ensure_token(token_factory=None) -> str:
    """返回现有的 [panel] token；没有就自动生成、写入配置并复读校验。

    已有口令（显式配置或之前自动生成）永不覆盖。生成/写入/复读失败一律抛
    TokenError，消息不含口令本体。串行执行，避免并发切换各自生成出不同口令。
    """
    with _ENSURE_LOCK:
        existing = panel_token()
        if existing:
            return existing
        factory = token_factory or (lambda: secrets.token_urlsafe(32))
        try:
            candidate = str(factory() or "").strip()
        except Exception as exc:  # noqa: BLE001
            raise TokenError(f"无法自动生成访问口令（[panel] token）：{_err_text(exc)}") from None
        if not candidate:
            raise TokenError("无法自动生成访问口令（[panel] token）：生成结果为空")
        try:
            from config import update_conf
            update_conf({"panel": {"token": candidate}})
            # 强制丢弃旧缓存再读回：mtime+size 可能因文件系统精度而不变。
            _TOKEN_CACHE["key"] = None
            _TOKEN_CACHE["token"] = ""
            reread = panel_token()
        except Exception as exc:  # noqa: BLE001
            raise TokenError(
                f"无法自动生成访问口令（[panel] token）：{_err_text(exc, candidate)}") from None
        if reread != candidate:
            raise TokenError("无法自动生成访问口令（[panel] token）：写入后读回不一致")
        return reread


def _lower_headers(headers) -> dict:
    try:
        items = headers.items()
    except AttributeError:
        items = (headers or {}).items()
    return {str(k).lower(): str(v) for k, v in items}


def _cookies(header: str) -> dict:
    out: dict[str, str] = {}
    for part in str(header or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key:
            out[key] = urllib.parse.unquote(value.strip())
    return out


def _query_token(query) -> str:
    value = (query or {}).get("token")
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    return str(value or "").strip()


def is_login_entry(method, path) -> bool:
    """是否为可接受 `?token=` 的登录入口：仅 `GET /` 与 `GET /index.html`。

    P2-3：其它方法/路径（`/api/*`、`/chat`、静态资源、POST 等）一律不得把 query
    token 当凭据；`httpbase.PanelHTTPBase._guard` 只在这里返回 True 时把 query 交给
    `check()`，登录路由随后用 cookie + 303 换掉地址栏里的口令。
    """
    return str(method or "").upper() == "GET" and str(path or "") in LOGIN_PATHS


def supplied(headers, query=None) -> str:
    """按优先级取请求里的口令：Bearer → X-Panel-Token → cookie → 一次性 ?token=。

    `query` 只由登录入口的调用方传入：HTTP 层由 `_guard` 按 `is_login_entry()` 把关，
    非登录入口不传 query，于是只认 header / cookie（P2-3）。
    """
    h = _lower_headers(headers)
    auth = h.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        value = auth[7:].strip()
        if value:
            return value
    direct = (h.get("x-panel-token") or "").strip()
    if direct:
        return direct
    cookie = _cookies(h.get("cookie") or "").get(COOKIE_NAME, "")
    if cookie:
        return cookie
    return _query_token(query)


def check(token: str, headers, query=None) -> bool:
    """未配置 token → 永远放行（默认行为不变）。

    `?token=` 只在调用方确认是登录入口（`is_login_entry()`）后通过 `query` 传入；
    其它路径不得把 query 交给本函数（P2-3）。
    """
    if not token:
        return True
    got = supplied(headers, query)
    if not got:
        return False
    # compare_digest 对 str 只支持 ASCII：口令含中文/emoji 时会抛 TypeError，
    # 而 _guard 里一旦抛异常就是连接被直接断开（面板整个不可用）。统一按 UTF-8 字节比。
    try:
        return hmac.compare_digest(got.encode("utf-8"), token.encode("utf-8"))
    except (UnicodeEncodeError, AttributeError):
        return False


def cookie_header(token: str) -> str:
    return f"{COOKIE_NAME}={urllib.parse.quote(token)}; Path=/; Max-Age={COOKIE_MAX_AGE}; HttpOnly; SameSite=Lax"


def safe_next(raw) -> str:
    """登录后跳转目标：只认站内精确白名单路径，缺省/其它一律回根页面。"""
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else ""
    return raw if isinstance(raw, str) and raw in _SAFE_NEXT_PATHS else "/"


def login_url(base_url: str, next: str = "/") -> str:  # noqa: A002 - 参数名与 next 路由字段一致
    """构造浏览器自动登录地址：有 token 带一次性 query，无 token 只回站内路径。"""
    base = str(base_url or "").rstrip("/")
    target = safe_next(next)
    token = panel_token()
    if not token:
        return base + target
    query = urllib.parse.urlencode({"token": token, "next": target})
    return f"{base}/?{query}"


def _home_roots() -> list[str]:
    if os.name == "nt":
        base = Path(os.environ.get("SystemDrive", "C:") + os.sep + "Users")
    else:
        base = Path("/home")
    skip = {"public", "default", "default user", "all users", "shared", "defaultapppool"}
    out: list[str] = []
    try:
        for name in os.listdir(base):
            if name.startswith(".") or name.lower() in skip:
                continue
            if (base / name).is_dir():
                out.append(name)
    except OSError:
        return []
    return out


def home_count() -> int:
    return len(_home_roots())


def warning(values: dict | None = None) -> str:
    """共享主机上没设 token 时给一句提示（空串表示无需提示）。"""
    token = token_of(values) if values is not None else panel_token()
    if token:
        return ""
    count = home_count()
    if count >= 2:
        return (f"本机有 {count} 个账号主目录，面板没有设置 [panel] token："
                f"同机的其它账号也能调用它的 API。共享主机建议设一个口令。")
    return ""


def state_info(values: dict | None = None) -> dict:
    token = token_of(values) if values is not None else panel_token()
    return {"enabled": bool(token), "warning": warning(values)}


def login_html(message: str = "面板设置了访问口令") -> str:
    """最小登录页：不引用任何外部资源（静态资源本身也被 token 保护）。"""
    msg = html.escape(message)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>需要访问口令</title>
<style>
  body{{margin:0;min-height:100vh;display:grid;place-items:center;
       background:#0b0e14;color:#d8dfe9;font:14px/1.6 system-ui,"Segoe UI",sans-serif}}
  .box{{width:min(420px,92vw);padding:26px 24px;border:1px solid #1e2632;
       border-radius:14px;background:#11161f}}
  h1{{margin:0 0 6px;font-size:17px}}
  p{{margin:0 0 16px;color:#8b95a5;font-size:12.5px}}
  form{{display:flex;gap:8px}}
  input{{flex:1;padding:9px 11px;border-radius:9px;border:1px solid #26303d;
        background:#0b1018;color:#e6ecf5;font-size:14px}}
  button{{padding:9px 16px;border-radius:9px;border:1px solid #45d6b0;
         background:#12302a;color:#c8f5e8;font-size:14px;cursor:pointer}}
  code{{background:#0b1018;border:1px solid #26303d;border-radius:5px;padding:1px 5px;font-size:12px}}
  .hint{{margin-top:14px;color:#6f7a8a;font-size:12px}}
</style></head>
<body><div class="box">
  <h1>{msg}</h1>
  <p>在下面输入 <code>[panel] token</code>，或者直接访问
     <code>/?token=你的口令</code>。</p>
  <!-- 必须是普通 GET 表单：CSP 是 script-src 'self'，内联 onsubmit 会被浏览器拦掉 -->
  <form method="get" action="/">
    <input name="token" type="password" autocomplete="current-password" autofocus placeholder="访问口令">
    <button type="submit">进入</button>
  </form>
  <div class="hint">脚本/其它程序调用请带 <code>X-Panel-Token</code> 或
     <code>Authorization: Bearer …</code>。这个口令只挡同机的其它账号，不是公网认证。</div>
</div></body></html>"""
