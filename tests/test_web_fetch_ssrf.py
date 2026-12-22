# -*- coding: utf-8 -*-
"""SEC-02：内网/回环目标用可区分异常拒绝；web_fetch 被拒后不走 Jina/浏览器兜底。

旧行为的危险链：公网 URL → 直连被内网重定向拦下 → Jina 失败 → Edge 无头渲染。
浏览器是独立网络客户端，会跟随 302 / meta refresh 到 127.0.0.1，逐跳校验管不到。
修复后直连层抛 net.SSRFBlocked 时 web_fetch 立即返回拒绝说明，兜底一律不尝试。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import fetch as fetch_mod  # noqa: E402
from core import net as net_mod  # noqa: E402
from core.webconf import WEB  # noqa: E402


def _addrinfo(*ips):
    out = []
    for ip in ips:
        family = 10 if ":" in ip else 2
        out.append((family, 1, 6, "", (ip, 80)))
    return out


class MetaRefreshSsrfTest(unittest.TestCase):
    def test_refresh_header_target_parsed(self):
        self.assertEqual(net_mod._refresh_header_url("0; url=/next", "http://a.example/"),
                         "http://a.example/next")
        self.assertEqual(net_mod._refresh_header_url("5;url=https://b.example/x", "http://a/"),
                         "https://b.example/x")
        self.assertEqual(net_mod._refresh_header_url("", "http://a/"), "")

    def test_private_meta_refresh_detected(self):
        body = '<meta http-equiv="refresh" content="0;url=http://127.0.0.1:8090/">'
        self.assertTrue(fetch_mod._meta_refresh_to_private(body, "http://public.example/"))
        self.assertFalse(fetch_mod._render_fallback_allowed(body, "http://public.example/"))

    def test_public_meta_refresh_is_not_private_but_skips_render(self):
        body = '<meta http-equiv="refresh" content="5;url=https://example.org/next">'
        self.assertFalse(fetch_mod._meta_refresh_to_private(body, "http://public.example/"))
        self.assertFalse(fetch_mod._render_fallback_allowed(body, "http://public.example/"))

    def test_web_fetch_refuses_private_meta_refresh_without_fallbacks(self):
        body = '<html><head><meta http-equiv="refresh" content="0;url=http://127.0.0.1:8090/"></head><body></body></html>'
        with mock.patch.object(fetch_mod.net, "_http_get",
                               return_value=("http://public.example/", "text/html", body)), \
             mock.patch.object(fetch_mod, "render_html") as render, \
             mock.patch.object(fetch_mod, "jina_fetch") as jina, \
             mock.patch.object(fetch_mod, "site_api_fetch", return_value=""):
            out = fetch_mod.web_fetch("http://public.example/")
        self.assertIn("已拒绝", out)
        render.assert_not_called()
        jina.assert_not_called()


class SafeUrlExceptionTest(unittest.TestCase):
    """内网/回环拒绝必须是 net.SSRFBlocked（同时仍是 ValueError 子类）。"""

    def test_ipv4_loopback_is_ssrf_blocked(self):
        with self.assertRaises(net_mod.SSRFBlocked) as ctx:
            net_mod.safe_url("http://127.0.0.1:8090/")
        self.assertIsInstance(ctx.exception, ValueError, "SSRFBlocked 必须继承 ValueError")
        self.assertIn("内网", str(ctx.exception))

    def test_localhost_name_is_ssrf_blocked(self):
        with self.assertRaises(net_mod.SSRFBlocked):
            net_mod.safe_url("http://localhost:8090/")
        with self.assertRaises(net_mod.SSRFBlocked):
            net_mod.safe_url("http://api.internal/")

    def test_private_ip_is_ssrf_blocked(self):
        for url in ("http://192.168.1.10/x", "http://10.0.0.5/y", "http://169.254.169.254/"):
            with self.assertRaises(net_mod.SSRFBlocked, msg=url):
                net_mod.safe_url(url)

    def test_public_domain_resolving_private_is_ssrf_blocked(self):
        with mock.patch.object(net_mod.socket, "getaddrinfo",
                               return_value=_addrinfo("10.1.2.3")):
            with self.assertRaises(net_mod.SSRFBlocked):
                net_mod.safe_url("http://evil.example/")
        with mock.patch.object(net_mod.socket, "getaddrinfo",
                               return_value=_addrinfo("127.0.0.1")):
            with self.assertRaises(net_mod.SSRFBlocked):
                net_mod.safe_url("http://evil.example/")

    def test_dns_failure_is_plain_valueerror_not_ssrf(self):
        import socket as _socket
        with mock.patch.object(net_mod.socket, "getaddrinfo",
                               side_effect=_socket.gaierror("nope")):
            with self.assertRaises(ValueError) as ctx:
                net_mod.safe_url("http://no-such-host.example/")
        self.assertNotIsInstance(ctx.exception, net_mod.SSRFBlocked)

    def test_trusted_local_loopback_still_allowed(self):
        self.assertTrue(
            net_mod.safe_url("http://127.0.0.1:8888/search", trusted_local=True)
            .startswith("http://127.0.0.1:8888/"))


class FetchNoFallbackOnSsrfTest(unittest.TestCase):
    """直连被 SSRF 拒绝 → 立即返回说明；Jina / 浏览器 / 搜索兜底都不能再碰。"""

    def setUp(self):
        self._web = dict(WEB)
        self.addCleanup(self._restore_web)
        WEB.update({"site_api": False, "jina": True, "render": "auto",
                    "search_fallback": True, "block_private": True})

    def _restore_web(self):
        WEB.clear()
        WEB.update(self._web)

    def test_internal_target_refuses_without_any_fallback(self):
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
             mock.patch.object(net_mod, "_http_get",
                               side_effect=net_mod.SSRFBlocked("禁止访问内网地址：x -> 10.0.0.1")), \
             mock.patch.object(fetch_mod, "jina_fetch") as jina, \
             mock.patch.object(fetch_mod, "render_html") as render, \
             mock.patch.object(fetch_mod, "search_snippets") as snippets:
            text = fetch_mod.web_fetch("http://127.0.0.1:8090/api/state")
        jina.assert_not_called()
        render.assert_not_called()
        snippets.assert_not_called()
        self.assertIn("已拒绝", text)
        self.assertIn("SSRF", text)
        self.assertIn("方式：已拒绝（SSRF 防护）", text)
        self.assertIn("Jina", text)
        # 不能承诺不存在的「本地工具/接口」；明确没有绕过工具，别引导模型换 shell 试探。
        self.assertNotIn("请改用对应的本地工具", text)
        self.assertIn("没有提供绕过此限制的本地 HTTP 工具", text)
        self.assertIn("不要改用 shell 等其它网络客户端尝试绕过", text)

    def test_internal_redirect_refuses_without_any_fallback(self):
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
             mock.patch.object(net_mod, "_http_get",
                               side_effect=net_mod.SSRFBlocked(
                                   "禁止访问内网地址：redirected.example -> 127.0.0.1")), \
             mock.patch.object(fetch_mod, "jina_fetch") as jina, \
             mock.patch.object(fetch_mod, "render_html") as render, \
             mock.patch.object(fetch_mod, "search_snippets") as snippets:
            text = fetch_mod.web_fetch("https://public.example/page")
        jina.assert_not_called()
        render.assert_not_called()
        snippets.assert_not_called()
        self.assertIn("已拒绝", text)

    def test_other_network_error_still_uses_jina(self):
        """不是 SSRF 的普通网络失败：兜底保持原样（不能把功能修坏了）。"""
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
             mock.patch.object(net_mod, "_http_get", side_effect=OSError("network down")), \
             mock.patch.object(fetch_mod, "jina_fetch", return_value="J" * 120) as jina, \
             mock.patch.object(fetch_mod, "render_html") as render:
            text = fetch_mod.web_fetch("https://public.example/page")
        jina.assert_called_once()
        render.assert_not_called()
        self.assertIn("Jina Reader", text)

    def test_other_network_error_does_not_reach_render(self):
        """直连网络失败（无 2xx 页面）不再交给无头浏览器：保留 Jina/搜索兜底。"""
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
             mock.patch.object(net_mod, "_http_get", side_effect=OSError("network down")), \
             mock.patch.object(fetch_mod, "jina_fetch", return_value=""), \
             mock.patch.object(fetch_mod, "render_html", return_value=("", "no-edge")) as render, \
             mock.patch.object(fetch_mod, "search_snippets", return_value=""):
            with self.assertRaises(ValueError):
                fetch_mod.web_fetch("https://public.example/page")
        render.assert_not_called()

    def test_direct_empty_body_does_not_reach_render(self):
        """直连 2xx 但空 body：不满足渲染准入（非空页面），保留 Jina/搜索兜底。"""
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
             mock.patch.object(net_mod, "_http_get",
                               return_value=("https://public.example/", "text/html", "")), \
             mock.patch.object(fetch_mod, "jina_fetch", return_value=""), \
             mock.patch.object(fetch_mod, "render_html", return_value=("", "no-edge")) as render, \
             mock.patch.object(fetch_mod, "search_snippets", return_value=""):
            with self.assertRaises(ValueError) as ctx:
                fetch_mod.web_fetch("https://public.example/page")
        render.assert_not_called()
        self.assertIn("直连未成功", str(ctx.exception))


class RenderHtmlGuardTest(unittest.TestCase):
    """render_html 只校验初始 URL；但在浏览器启动前做二次解析校验 + 固定解析结果。"""

    def setUp(self):
        self._web = dict(WEB)
        self.addCleanup(self._restore_web)
        WEB.update({"block_private": True, "render_timeout": 5, "render_max_kb": 64})

    def _restore_web(self):
        WEB.clear()
        WEB.update(self._web)

    def test_internal_initial_url_never_starts_browser(self):
        with mock.patch.object(fetch_mod, "find_edge", side_effect=AssertionError("不该找 Edge")):
            self.assertEqual(fetch_mod.render_html("http://127.0.0.1:8090/"), ("", "ssrf"))

    def test_resolver_rule_pins_initial_host(self):
        fake = mock.Mock(stdout=b"<html><body>" + b"x" * 200 + b"</body></html>")
        with mock.patch.object(net_mod, "safe_url", side_effect=lambda u: u), \
             mock.patch.object(fetch_mod, "find_edge", return_value="C:/fake/msedge.exe"), \
             mock.patch.object(fetch_mod.socket, "getaddrinfo",
                               return_value=_addrinfo("93.184.216.34")), \
             mock.patch.object(fetch_mod.subprocess, "run", return_value=fake) as run:
            html, why = fetch_mod.render_html("https://example.com/page")
        self.assertIn("x" * 200, html)
        self.assertEqual(why, "ok")
        argv = run.call_args[0][0]
        joined = " ".join(argv)
        self.assertIn("--host-resolver-rules=MAP example.com 93.184.216.34", joined)
        self.assertIn("--dump-dom", argv)
        # SEC-02：Edge 全部流量强制走本地校验代理，并关闭回环隐式绕过 / QUIC 直连。
        self.assertTrue(any(a.startswith("--proxy-server=http://127.0.0.1:") for a in argv), argv)
        self.assertIn("--proxy-bypass-list=<-loopback>", argv)
        self.assertIn("--disable-quic", argv)

    def test_second_resolution_to_private_refuses_render(self):
        with mock.patch.object(net_mod, "safe_url", side_effect=lambda u: u), \
             mock.patch.object(fetch_mod, "find_edge", return_value="C:/fake/msedge.exe"), \
             mock.patch.object(fetch_mod.socket, "getaddrinfo",
                               return_value=_addrinfo("10.0.0.5")), \
             mock.patch.object(fetch_mod.subprocess, "run") as run:
            self.assertEqual(fetch_mod.render_html("https://rebind.example/page"), ("", "ssrf"))
        run.assert_not_called()


class SearchSnippetEnabledCompatTest(unittest.TestCase):
    """DOC-09：[web] enabled 已移除；search_snippets 不再被 enabled=false 拦掉。"""

    def setUp(self):
        self._web = dict(WEB)
        self.addCleanup(self._restore)
        WEB.update({"enabled": False, "search_fallback": True, "jina": False,
                    "site_api": False, "render": "auto"})

    def _restore(self):
        WEB.clear()
        WEB.update(self._web)

    def test_search_snippets_ignores_legacy_enabled_flag(self):
        rows = [("示例标题", "https://example.com/a", "示例描述")]
        WEB["enabled"] = False
        with mock.patch.object(fetch_mod.net, "safe_url", side_effect=lambda u: u), \
                mock.patch.object(fetch_mod.search, "_fetch_pool",
                                  return_value=(rows, "https://cn.bing.com/search?q=x", "bing")):
            text = fetch_mod.search_snippets("https://example.com/page")
        self.assertIn("示例标题", text)
        self.assertIn("引擎：Bing", text.splitlines()[0])

    def test_web_fetch_search_fallback_works_with_enabled_false(self):
        WEB.update({"enabled": False, "search_fallback": True})
        with mock.patch.object(fetch_mod, "site_api_fetch", return_value=""), \
                mock.patch.object(net_mod, "_http_get", side_effect=OSError("down")), \
                mock.patch.object(fetch_mod, "jina_fetch", return_value=""), \
                mock.patch.object(fetch_mod, "render_html") as render, \
                mock.patch.object(fetch_mod, "search_snippets",
                                  return_value="搜索摘要内容" * 10) as snip:
            out = fetch_mod.web_fetch("https://public.example/page")
        self.assertIn("搜索摘要兜底", out)
        self.assertIn("搜索摘要内容", out)
        render.assert_not_called()
        snip.assert_called_once()


if __name__ == "__main__":
    unittest.main()
