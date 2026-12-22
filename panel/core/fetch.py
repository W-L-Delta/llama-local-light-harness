"""网页抓取：Edge 渲染 / 站点接口 / Jina Reader / PDF / web_fetch()。

依赖方向：fetch → search, net, htmltext, platform, webconf。
跨模块调用一律模块限定，便于在归属模块上打补丁。
"""
from __future__ import annotations

import html as html_mod
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import urllib.parse

from core import htmltext, net, platform, search, webproxy
from core.webconf import WEB
_EDGE_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
_EDGE_CACHE: list = []


def find_edge() -> str:
    """找系统里的 Edge（注册表 App Paths 优先，其次常见安装路径）。"""
    if _EDGE_CACHE:
        return _EDGE_CACHE[0]
    cand = []
    try:
        import winreg

        for hive, key in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
        ):
            try:
                with winreg.OpenKey(hive, key) as k:
                    cand.append(winreg.QueryValue(k, None))
            except OSError:
                pass
    except Exception:
        pass
    cand.extend(_EDGE_PATHS)
    if not platform.IS_WIN:
        import shutil as _sh
        for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
                     "microsoft-edge", "microsoft-edge-stable", "brave-browser"):
            found = _sh.which(name)
            if found:
                cand.append(found)
    for c in cand:
        if c and os.path.isfile(c):
            _EDGE_CACHE.append(c)
            return c
    _EDGE_CACHE.append("")
    return ""


def _resolver_rule(url: str) -> list[str]:
    """把渲染目标的主机钉到已校验的 IP 上（--host-resolver-rules）。

    只处理初始 URL 的主机：无头浏览器跟随 302 / meta refresh 是独立的网络客户端，
    「渲染时再挡重定向」这条路不可靠（--disable-javascript 也拦不住导航级跳转）。
    主修法是 web_fetch 在直连被 SSRF 拒绝时直接返回、不再进入渲染兜底；
    这里只降低浏览器侧 DNS 重绑定的窗口：如果第二次解析落到内网地址，直接拒绝渲染。
    """
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if not host:
        return []
    infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                               proto=socket.IPPROTO_TCP)
    addrs: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            continue
        if WEB.get("block_private", True) and net._ip_blocked(ip):
            raise net.SSRFBlocked(f"渲染前二次解析落到内网地址：{host} -> {addr}")
        if addr not in addrs:
            addrs.append(addr)
    return [f"--host-resolver-rules=MAP {host} {addrs[0]}"] if addrs else []


_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.I)
_META_URL_RE = re.compile(r"url\s*=\s*([^;\"'\s>]+)", re.I)


def _meta_refresh_urls(body: str, base: str) -> list[str]:
    """提取页面里的 meta refresh 目标（无头浏览器会跟随，--disable-javascript 拦不住）。"""
    out: list[str] = []
    for m in _META_TAG_RE.finditer(str(body or "")):
        tag = m.group(0)
        low = tag.lower()
        if "http-equiv" not in low or "refresh" not in low:
            continue
        cm = re.search(r"content\s*=\s*([\"'])(.*?)\1", tag, re.I | re.S)
        if not cm:
            continue
        um = _META_URL_RE.search(cm.group(2))
        if um:
            out.append(urllib.parse.urljoin(base, um.group(1)))
    return out


def _meta_refresh_to_private(body: str, base: str) -> bool:
    """页面 meta refresh 是否明确指向本机/内网（是则整个抓取拒绝，不进 Jina/渲染）。"""
    for target in _meta_refresh_urls(body, base):
        try:
            net.safe_url(target)
        except net.SSRFBlocked:
            return True
        except ValueError:
            continue
    return False


def _render_fallback_allowed(body: str, base: str, *, direct_ok: bool = True) -> bool:
    """渲染兜底前的 SSRF 兜底：只有直连确实拿到的非空 2xx 页面才交给无头浏览器。

    * ``direct_ok=False``：直连失败 / 403 / 非 2xx / 空响应 —— 不渲染（保留 Jina/搜索兜底）。
    * body 为空或明显二进制 —— 不渲染。
    * 含 meta refresh（无论目标公网还是内网）—— 不渲染，避免导航级跳转。

    浏览器侧还有第二道防线：``render_html`` 会把 Edge 的全部流量导向
    ``core.webproxy`` 的本地校验代理（逐请求校验 + 钉 IP）。
    """
    if not direct_ok:
        return False
    text = str(body or "")
    if not text.strip() or looks_binary(text):
        return False
    return not _meta_refresh_urls(text, base)


_RENDER_REASON = {
    "ok": "成功",
    "ssrf": "SSRF 拒绝",
    "no-edge": "没有 Edge",
    "proxy": "校验代理启动失败",
    "timeout": "超时",
    "crash": "浏览器崩溃",
    "empty": "返回空 DOM",
}


def render_html(url: str) -> tuple[str, str]:
    """用 Edge 无头模式渲染页面，返回 (DOM, reason)。

    Edge 是独立网络客户端：所有 HTTP(S) 请求强制走 ``core.webproxy`` 的本地校验
    代理（逐请求校验目标、只允许 http(s)、钉已校验 IP，并关闭 Chromium 对回环的
    隐式代理绕过），meta refresh / 302 / 子资源都无法直接访问内网。

    reason 用于把「为什么没渲染出来」写进 web_fetch 的 tried（审计 Q2）：分不清
    是没装浏览器、超时、被 SSRF 拦了、代理起不来还是页面真的空。
    """
    try:
        # 无头浏览器是真正的网络客户端，内网地址必须在这里再挡一次
        url = net.safe_url(url)
    except ValueError:
        return "", "ssrf"
    edge = find_edge()
    if not edge:
        return "", "no-edge"
    limit_kb = int(WEB.get("render_max_kb", 4096))
    timeout = float(WEB.get("render_timeout", 45))
    tmp = tempfile.mkdtemp(prefix="llama-render-")
    proxy = None
    try:
        extra = [] if platform.IS_WIN else ["--no-sandbox", "--disable-dev-shm-usage"]
        # 常开缩减后台流量；proxy 强制所有请求走校验代理，--disable-quic 防止
        # 浏览器绕过 HTTP 代理用 QUIC 直连目标。
        harden = ["--no-first-run", "--disable-quic", "--disable-background-networking",
                  "--disable-component-update", "--disable-default-apps",
                  "--disable-sync", "--metrics-recording-only"]
        # block_private 打开时（默认）再禁用脚本与图片：即使代理有漏，页面 JS /
        # 内嵌资源也不是访问内网的通道。
        if WEB.get("block_private", True):
            harden += ["--disable-javascript", "--blink-settings=imagesEnabled=false"]
        # 把目标主机钉在已校验的 IP 上，作为代理之外的第二道 DNS 重绑定防线。
        # 解析失败时维持旧行为（不 pin，交给代理重新解析校验）。
        pin: list[str] = []
        try:
            pin = _resolver_rule(url)
        except net.SSRFBlocked:
            return "", "ssrf"
        except Exception:  # noqa: BLE001
            pin = []
        try:
            proxy = webproxy.start_proxy(timeout=max(15.0, timeout + 5.0))
        except Exception:  # noqa: BLE001
            return "", "proxy"
        # <-loopback> 关闭 Chromium 对回环地址的隐式“不走代理”绕过：meta refresh
        # 到 127.0.0.1 / localhost 也必须经代理，从而按 SSRF 规则被拒。
        proxy_flags = ["--proxy-server=" + proxy.url,
                       "--proxy-bypass-list=<-loopback>"]
        try:
            proc = subprocess.run(
                [edge, "--headless=new", "--disable-gpu", *extra, *harden, *pin,
                 *proxy_flags,
                 f"--user-data-dir={tmp}", "--virtual-time-budget=8000",
                 "--dump-dom", url],
                capture_output=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return "", "timeout"
        except OSError:
            return "", "crash"
        html = proc.stdout.decode("utf-8", errors="replace")
        if len(html) > limit_kb * 1024:
            html = html[: limit_kb * 1024]
        if not html.strip():
            return "", "empty"
        return html, "ok"
    except Exception:  # noqa: BLE001
        return "", "crash"
    finally:
        if proxy is not None:
            try:
                proxy.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


_BLOCK_PATTERNS = (
    "存在异常", "访问受限", "限制本次访问", "请输入验证码", "安全验证",
    "请登录后", "登录后查看", "captcha", "Access Denied", "403 Forbidden",
)


def pdf_to_text(raw: bytes) -> str:
    """用 poppler 的 pdftotext 抽前 30 页文本；没装就返回空串。"""
    if not raw:
        return ""
    import shutil as _shutil
    import subprocess
    import tempfile
    exe = _shutil.which("pdftotext")
    if not exe:
        return ""
    path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
            fh.write(raw)
            path = fh.name
        from core.panelpaths import CREATE_NO_WINDOW
        out = subprocess.run([exe, "-l", "30", "-layout", path, "-"],
                             capture_output=True, timeout=45,
                             creationflags=CREATE_NO_WINDOW)
        return (out.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return ""
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


_SECRET_QUERY = ("token", "sig", "sign", "key", "auth", "password", "passwd", "secret",
                 "access_key", "session", "code=")


def _strip_secrets(url: str) -> str:
    """去掉 userinfo；query 里带敏感键时整段丢弃，避免把凭据发给第三方。"""
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc.split("@")[-1]
    query = ""
    low = (parts.query or "").lower()
    if parts.query and not any(k in low for k in _SECRET_QUERY):
        query = parts.query
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def jina_fetch(url: str) -> str:
    """用 r.jina.ai 把页面/PDF 转成 Markdown 文本（需要外网可达）。"""
    url = _strip_secrets(net.safe_url(url))   # 内网地址不给第三方，凭据也剥掉
    base = str(WEB.get("jina_base") or "https://r.jina.ai/").rstrip("/") + "/"
    target = base + url
    final, ctype, body = net._http_get(target, timeout=max(float(WEB.get("timeout") or 15), 30))
    low = (ctype or "").lower()
    if "html" in low:
        return htmltext.html_to_text(body)
    return (body or "").strip()


def looks_blocked(text: str) -> bool:
    """渲染出来的东西是不是登录墙 / 风控页。"""
    t = (text or "")[:1500]
    low = t.lower()
    return any(pat.lower() in low for pat in _BLOCK_PATTERNS)


def looks_binary(text: str) -> bool:
    if not text:
        return True
    sample = text[:2000]
    bad = sum(1 for ch in sample if ch == "\x00" or (ord(ch) < 9 and ch not in "\r\n\t"))
    return bad > 5 or ("\x00" in sample)


def _api_text(obj: dict, keys: tuple) -> str:
    out = []
    for k in keys:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            out.append(f"{k}: {v.strip()}")
    return "\n".join(out)


_SITE_APIS = (
    # B 站：公开接口，无需登录
    (re.compile(r"https?://(?:www\.)?bilibili\.com/video/(BV[0-9A-Za-z]+)"),
     lambda m: f"https://api.bilibili.com/x/web-interface/view?bvid={m.group(1)}"),
    # GitHub 仓库页
    (re.compile(r"https?://(?:www\.)?github\.com/([^/]+)/([^/?#]+)/?$"),
     lambda m: f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}"),
    # 知乎问题（需要登录态才返回数据）
    (re.compile(r"https?://(?:www\.)?zhihu\.com/question/(\d+)"),
     lambda m: f"https://www.zhihu.com/api/v4/questions/{m.group(1)}"),
    # 知乎回答
    (re.compile(r"https?://(?:www\.)?zhihu\.com/answer/(\d+)"),
     lambda m: f"https://www.zhihu.com/api/v4/answers/{m.group(1)}"),
)


def site_api_fetch(url: str) -> str:
    """命中站点接口就用接口数据，返回可读文本；没命中/失败返回空串。"""
    for pattern, build in _SITE_APIS:
        m = pattern.search(url)
        if not m:
            continue
        api = build(m)
        try:
            _, _, body = net._http_get(api)
            data = json.loads(body)
        except Exception:
            return ""
        d = data.get("data") if isinstance(data, dict) else None
        if isinstance(d, dict):
            text = _api_text(d, ("title", "desc", "name", "fullname", "description",
                                 "content", "view", "like", "answer_count", "follower_count"))
            if not text and d.get("content"):
                text = str(d.get("content"))[:4000]
            if text:
                return f"站点接口：{api}\n" + "-" * 40 + "\n" + text
        if isinstance(data, dict):
            # GitHub 仓库 / 通用对象
            text = _api_text(data, ("full_name", "name", "title", "description",
                                    "language", "stargazers_count", "forks_count", "open_issues_count",
                                    "html_url", "homepage", "updated_at"))
            if text:
                return f"站点接口：{api}\n" + "-" * 40 + "\n" + text
    return ""


def _title_of(markup: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", markup or "", re.I | re.S)
    if not m:
        return ""
    return html_mod.unescape(re.sub(r"\s+", " ", m.group(1))).strip()


def search_snippets(url: str, want: int = 3, hint: str = "") -> str:
    """抓不到页面时，用搜索摘要兜底。

    不再看 ``[web] enabled``：联网开关已移除，该键只为旧配置兼容保留；搜索兜底
    只受 ``[web] search_fallback`` 与工具权限控制。
    """
    try:
        net.safe_url(url)            # 内网/回环一律不搜
    except ValueError:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.replace("www.", "")
        slug = parsed.path.strip("/").replace("/", " ").replace("-", " ").replace("_", " ")
        query = (hint or f"{host} {slug}").strip()[:80] or host
        fetched = search._fetch_pool(
            query, max(1, int(WEB.get("scan_pages", 3))), None, with_engine=True)
        rows, _final = fetched[0], fetched[1]
        engine_name = fetched[2] if len(fetched) > 2 else ""
        if not rows:
            return ""
        picked = search._filter_rows(query, rows)[:want] or rows[:want]
        engine_label = search.engine_label_of(engine_name)
        lines = [f"（原页面抓取失败，以下是搜索摘要，可能不完整）引擎：{engine_label}"]
        for row in picked:
            title, link = row[0], row[1]
            snip = row[2] if len(row) > 2 else ""
            lines.append(f"- {title}\n  {link}\n  {snip[:160]}")
        return "\n".join(lines)
    except Exception:
        return ""


def _html_to_text(ctype: str, body: str) -> str:
    low = (ctype or "").lower()
    if "html" in low or "<html" in body[:2000].lower():
        return htmltext.extract_main_text(body)
    return body


def web_fetch(url: str) -> str:
    """抓页面：站点接口 → 直连 → 浏览器渲染 → 搜索摘要兜底。"""
    limit = int(WEB.get("max_chars", 8000))
    mode = str(WEB.get("render", "auto") or "auto").lower()
    tried = []

    def finish(final: str, ctype: str, text: str, how: str) -> str:
        text = (text or "").strip()
        if len(text) > limit:
            text = text[:limit] + f"\n…（已截断，原文共 {len(text)} 字符）"
        header = f"抓取：{final}\n方式：{how}\n类型：{ctype or '未知'}\n" + "-" * 40 + "\n"
        return header + (text or "（没有提取到正文）")

    # 0) 站点接口（最省事最稳，命中就直接用）
    if WEB.get("site_api", True):
        api = site_api_fetch(url)
        if api.strip():
            return finish(url, "application/json", api, "站点接口")
        tried.append("站点接口：未命中或需要登录")

    # 1) 直连（成功且正文够长才用）
    direct_ok = False
    # 直连是否真的拿到了「2xx + 非空 + 非二进制」的页面：浏览器渲染兜底的准入条件。
    # 直连失败 / 403 / 空响应时为 False —— 不再把错误页面交给独立网络客户端 Edge。
    direct_seen = False
    title_hint = ""
    is_pdf = False
    pdf_raw = b""
    try:
        final, ctype, body = net._http_get(url)
        if looks_binary(body):
            tried.append("直连：返回了二进制内容")
        else:
            direct_seen = bool(str(body or "").strip())
            text = _html_to_text(ctype, body)
            if looks_blocked(text):
                tried.append("直连：疑似风控/登录页")
            elif len(text.strip()) >= 40:
                direct_ok = True
                if mode != "always":
                    return finish(final, ctype, text, "直连")
            else:
                tried.append(f"直连：正文只有 {len(text.strip())} 字")
    except Exception as exc:
        if isinstance(exc, net.SSRFBlocked):
            # SEC-02：目标本身是内网地址，或重定向/连接被 SSRF 防护拒绝时，
            # 必须立即返回拒绝说明 —— 绝不能进入 Jina / 浏览器渲染兜底：
            # 它们是独立的网络客户端，无头浏览器会跟随 302 和 meta refresh，
            # --disable-javascript 也拦不住导航级跳转，等于绕过直连层的逐跳校验。
            return finish(url, "text/plain", "\n".join([
                "已拒绝抓取：目标地址属于本机/内网，或重定向到了内网地址。",
                f"原因：{exc}",
                "",
                "出于 SSRF 防护，这类地址不会交给 Jina Reader / 无头浏览器渲染兜底。",
                "TL Harness 没有提供绕过此限制的本地 HTTP 工具；请让用户决定如何提供内容，不要改用 shell 等其它网络客户端尝试绕过。",
            ]), "已拒绝（SSRF 防护）")
        tried.append(f"直连：{exc}")
        body = getattr(exc, "body", "") or ""
        title_hint = _title_of(body)
        is_pdf = bool(getattr(exc, "pdf", False))
        pdf_raw = getattr(exc, "raw", b"") or b""

    # 1.5) PDF：本地 pdftotext → Jina Reader → 明确说明
    if is_pdf:
        local = pdf_to_text(pdf_raw)
        if len(local) >= 40:
            return finish(url, "application/pdf", local, "PDF 本地解析（pdftotext）")
        if local:
            tried.append(f"PDF 本地解析：只得到 {len(local)} 字")
        else:
            tried.append("PDF 本地解析：没有 pdftotext（装 poppler-utils 即可）")
        if WEB.get("jina", True):
            try:
                jtext = jina_fetch(url)
                if len(jtext.strip()) >= 40:
                    return finish(url, "text/markdown", jtext, "PDF → Jina Reader")
                tried.append(f"Jina：只返回 {len(jtext.strip())} 字")
            except Exception as exc:  # noqa: BLE001
                tried.append(f"Jina：{exc}")
        note = ("\n".join([
            "这是一个 PDF，本机没能解析出文本。",
            "",
            "可以这样处理：",
            "  1) 换该文档的 HTML 版本（很多站点有 /html/ 或摘要页）再抓一次；",
            "  2) 装 poppler-utils（提供 pdftotext）后重试，本机会自动抽取前 30 页；",
            "  3) 打开控制台「联网 → Jina 兜底」，用 r.jina.ai 转成文本"
            "（需要能访问外网，必要时同时打开「系统代理」）。",
            "",
            "本次尝试：" + "；".join(tried),
        ]))
        return finish(url, "application/pdf", note, "PDF（未解析）")

    # 1.5) meta refresh 指向内网：直接拒绝，别让浏览器/Jina 跟着跳
    if body and _meta_refresh_to_private(body, url):
        return finish(url, "text/plain", "\n".join([
            "已拒绝抓取：页面包含指向本机/内网的 meta refresh。",
            "出于 SSRF 防护，不会交给无头浏览器或 Jina 继续跟随。",
        ]), "已拒绝（SSRF 防护）")

    # 1.6) Jina Reader：JS 重页面 / 风控页兜底
    if WEB.get("jina", True) and mode != "off":
        try:
            jtext = jina_fetch(url)
            if len(jtext.strip()) >= 60:
                return finish(url, "text/markdown", jtext, "Jina Reader")
            tried.append(f"Jina：只返回 {len(jtext.strip())} 字")
        except Exception as exc:  # noqa: BLE001
            tried.append(f"Jina：{exc}")

    # 2) 浏览器渲染：只对「直连确实拿到非空 2xx 页面」的 URL 兜底。直连失败 / 403 /
    #    空响应不交给 Edge（保留 Jina/搜索兜底）；浏览器侧还有校验代理兜底。
    if mode != "off":
        if not _render_fallback_allowed(body, url, direct_ok=direct_seen):
            if not direct_seen:
                tried.append("浏览器渲染：直连未成功（错误/空响应），出于 SSRF 防护跳过")
            else:
                tried.append("浏览器渲染：页面含 meta refresh 或内容为空，出于 SSRF 防护跳过")
        else:
            html, why = render_html(url)
            if html:
                if not title_hint:
                    title_hint = _title_of(html)
                text = htmltext.extract_main_text(html)
                if webproxy.REJECT_MARKER in html:
                    # Edge 的 --dump-dom 拿到的是校验代理的 403 错误页（例如页面 meta
                    # refresh 指向 127.0.0.1 被拒）：不当成正常正文返回给模型。
                    tried.append("浏览器渲染：页面请求被校验代理拒绝（SSRF 防护）")
                elif looks_blocked(text):
                    tried.append("浏览器渲染：遇到登录墙/风控页")
                elif len(text.strip()) >= 40:
                    return finish(url, "text/html", text, "浏览器渲染")
                else:
                    tried.append(f"浏览器渲染：正文只有 {len(text.strip())} 字")
            else:
                tried.append("浏览器渲染：" + _RENDER_REASON.get(why, why))

    # 3) 搜索摘要兜底
    if WEB.get("search_fallback", True):
        snip = search_snippets(url, hint=title_hint)
        if snip.strip():
            return finish(url, "text/plain", snip, "搜索摘要兜底")
        tried.append("搜索兜底：没有结果")

    raise ValueError("；".join(tried) or "抓取失败")
