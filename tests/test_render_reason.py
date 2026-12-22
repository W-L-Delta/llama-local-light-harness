# -*- coding: utf-8 -*-
"""浏览器渲染失败原因（审计 Q2）：要能分清「没装 Edge / 超时 / SSRF / 空 DOM」。"""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import fetch  # noqa: E402


class RenderReasonTest(unittest.TestCase):
    def setUp(self):
        self._web = dict(fetch.WEB)
        fetch.WEB.update({"block_private": False, "render_timeout": 1, "render_max_kb": 64})
        self.addCleanup(self._restore)

    def _restore(self):
        fetch.WEB.clear()
        fetch.WEB.update(self._web)

    def _base(self):
        return [
            mock.patch.object(fetch.net, "safe_url", side_effect=lambda u: u),
            mock.patch.object(fetch, "_resolver_rule", return_value=[]),
            mock.patch.object(fetch, "find_edge", return_value="/edge"),
        ]

    def _render(self, extra_patches=()):
        patches = self._base() + list(extra_patches)
        for p in patches:
            p.start()
        try:
            return fetch.render_html("https://public.example/page")
        finally:
            for p in reversed(patches):
                p.stop()

    def test_ssrf_rejected(self):
        with mock.patch.object(fetch.net, "safe_url", side_effect=ValueError("内网")):
            html, why = fetch.render_html("http://127.0.0.1:8090/")
        self.assertEqual((html, why), ("", "ssrf"))

    def test_no_edge(self):
        html, why = self._render([
            mock.patch.object(fetch, "find_edge", return_value="")])
        self.assertEqual((html, why), ("", "no-edge"))

    def test_timeout(self):
        html, why = self._render([
            mock.patch.object(fetch.subprocess, "run",
                              side_effect=subprocess.TimeoutExpired("edge", 1))])
        self.assertEqual((html, why), ("", "timeout"))

    def test_crash(self):
        html, why = self._render([
            mock.patch.object(fetch.subprocess, "run", side_effect=OSError("boom"))])
        self.assertEqual((html, why), ("", "crash"))

    def test_empty_dom(self):
        html, why = self._render([
            mock.patch.object(fetch.subprocess, "run", return_value=mock.Mock(stdout=b"  \n"))])
        self.assertEqual((html, why), ("", "empty"))

    def test_ok(self):
        done = mock.Mock(stdout=b"<html><body>hello</body></html>")
        run_mock = mock.Mock(return_value=done)
        html, why = self._render([
            mock.patch.object(fetch.subprocess, "run", run_mock)])
        self.assertEqual(why, "ok")
        self.assertIn("hello", html)
        # SEC-02：Edge 必须走 127.0.0.1 上的临时校验代理，且关闭回环隐式绕过。
        argv = run_mock.call_args[0][0]
        self.assertTrue(any(a.startswith("--proxy-server=http://127.0.0.1:") for a in argv),
                        argv)
        self.assertIn("--proxy-bypass-list=<-loopback>", argv)
        self.assertIn("--disable-quic", argv)
        self.assertIn("--dump-dom", argv)

    def test_resolver_block_is_ssrf(self):
        html, why = self._render([
            mock.patch.object(fetch, "_resolver_rule",
                              side_effect=fetch.net.SSRFBlocked("rebind"))])
        self.assertEqual((html, why), ("", "ssrf"))

    def test_proxy_start_failure(self):
        run_mock = mock.Mock()
        html, why = self._render([
            mock.patch.object(fetch.webproxy, "start_proxy",
                              side_effect=OSError("bind failed")),
            mock.patch.object(fetch.subprocess, "run", run_mock)])
        self.assertEqual((html, why), ("", "proxy"))
        run_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
