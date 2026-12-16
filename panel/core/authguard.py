"""面板鉴权（可选 token）与「共享主机」提示。

默认行为不变：**没配 token 时和以前完全一样** —— 只靠回环绑定 + Host/Origin
白名单。这一层针对的是「同一台机器上的其它账户/进程」，不是公网访问：
面板只监听 127.0.0.1，远程请用 SSH 端口转发。

配了 `[panel] token = ...` 之后：

* 浏览器：访问 `http://127.0.0.1:8090/?token=<口令>` 一次，服务端种一个
  HttpOnly cookie，之后正常用；口令不会再出现在后续 URL 里。
* 脚本：带 `X-Panel-Token: <口令>` 或 `Authorization: Bearer <口令>`。

**明确边界**：这是「共享主机上不让人随手调 API」，不是面向公网的认证方案
（没有 TLS、没有限速、没有多账户体系）。
"""
from __future__ import annotations

import hmac
import html
import os
import urllib.parse
from pathlib import Path

from config import CONF, cfg_get, parse_conf

COOKIE_NAME = "llama_panel_token"
COOKIE_MAX_AGE = 7 * 24 * 3600

_TOKEN_CACHE = {"key": None, "token": ""}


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


def supplied(headers, query=None) -> str:
    """按优先级取请求里的口令：Bearer → X-Panel-Token → cookie → 一次性 ?token=。"""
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
    """未配置 token → 永远放行（默认行为不变）。"""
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
        return (f"本机有 {count} 个用户目录，面板没有设置 [panel] token："
                f"同机的其它用户也能调用它的 API。共享主机建议设一个口令。")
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
     <code>Authorization: Bearer …</code>。这个口令只挡同机的其它用户，不是公网认证。</div>
</div></body></html>"""
