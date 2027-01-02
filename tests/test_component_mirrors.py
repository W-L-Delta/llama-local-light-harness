# -*- coding: utf-8 -*-
"""组件镜像顺序：纯函数解析/排序、环境变量与配置优先级、默认索引可用主机。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_mirrors as M  # noqa: E402
from core.component_index import ComponentIndex  # noqa: E402

PRIMARY = "https://github.com/o/r/releases/download/v1/a.zip"
M1 = "https://gh-proxy.com/" + PRIMARY
M2 = "https://gh-proxy.org/" + PRIMARY


class ParseAndOrderTests(unittest.TestCase):
    def test_parse_accepts_lists_hosts_url_prefixes_and_dedupes(self):
        self.assertEqual(
            M.parse_mirror_order(" gh-proxy.org, https://GH-PROXY.com/ ; gh-proxy.org "),
            ["gh-proxy.org", "https://gh-proxy.com"])
        self.assertEqual(
            M.parse_mirror_order(["registry.npmmirror.com", "", None, "REGISTRY.NPMMIRROR.COM"]),
            ["registry.npmmirror.com"])
        self.assertEqual(M.parse_mirror_order("ftp://bad, /not-a-host, " + "x" * 400), [])
        self.assertEqual(M.parse_mirror_order(None), [])

    def test_official_always_first_and_unlisted_mirrors_keep_index_order(self):
        urls = M.source_urls(PRIMARY, [M1, M2], order=["gh-proxy.org"])
        self.assertEqual(urls, [PRIMARY, M2, M1])
        self.assertEqual(M.source_urls(PRIMARY, [PRIMARY, M1, M1, ""], order=[]),
                         [PRIMARY, M1])

    def test_url_prefix_token_matches_only_that_prefix(self):
        self.assertEqual(M.order_mirrors(PRIMARY, [M1, M2], order=["https://gh-proxy.org/"]),
                         [M2, M1])
        self.assertEqual(
            M.order_mirrors(PRIMARY, [M1, M2], order=["https://gh-proxy.org/other/"]),
            [M1, M2])

    def test_single_mirror_does_not_disable_remaining_mirrors(self):
        self.assertEqual(M.source_urls(PRIMARY, [M1, M2], order=["gh-proxy.com"]),
                         [PRIMARY, M1, M2])

    def test_validate_input_rejects_unknown_and_non_string_entries(self):
        index = ComponentIndex.from_file(ROOT / "panel" / "components.index.json")
        self.assertEqual(M.validate_mirror_order("gh-proxy.org,gh-proxy.com", index),
                         ["gh-proxy.org", "gh-proxy.com"])
        self.assertEqual(M.validate_mirror_order(["registry.npmmirror.com"], index),
                         ["registry.npmmirror.com"])
        self.assertEqual(M.validate_mirror_order("", index), [])
        with self.assertRaises(ValueError):
            M.validate_mirror_order("evil.example", index)
        with self.assertRaises(ValueError):
            M.validate_mirror_order(123, index)
        with self.assertRaises(ValueError):
            M.validate_mirror_order([1], index)

    def test_default_index_exposes_three_mirror_hosts(self):
        index = ComponentIndex.from_file(ROOT / "panel" / "components.index.json")
        self.assertEqual(M.available_hosts(index),
                         ["gh-proxy.com", "gh-proxy.org", "registry.npmmirror.com"])


class ConfigSourceTests(unittest.TestCase):
    def setUp(self):
        import config
        self.conf = Path(tempfile.mkdtemp(prefix="tlh-mirror-order-")) / "llama.conf.ini"
        self.addCleanup(lambda: self._cleanup(self.conf))
        old = config.CONF
        config.CONF = self.conf
        self.addCleanup(setattr, config, "CONF", old)

    @staticmethod
    def _cleanup(path):
        import shutil
        shutil.rmtree(path.parent, ignore_errors=True)

    def _write_conf(self, value):
        self.conf.write_text(f"[components]\nmirror_order = {value}\n", encoding="utf-8")

    def test_config_value_is_read_and_environment_overrides_it(self):
        self._write_conf("gh-proxy.org, gh-proxy.com")
        with mock.patch.dict(os.environ, {M.MIRROR_ORDER_ENV: ""}):
            self.assertEqual(M.read_mirror_order(), ["gh-proxy.org", "gh-proxy.com"])
            self.assertEqual(M.source_urls(PRIMARY, [M1, M2]), [PRIMARY, M2, M1])
        with mock.patch.dict(os.environ, {M.MIRROR_ORDER_ENV: "gh-proxy.com"}):
            self.assertEqual(M.read_mirror_order(), ["gh-proxy.com"])
            self.assertEqual(M.source_urls(PRIMARY, [M1, M2]), [PRIMARY, M1, M2])

    def test_config_value_wins_over_index_default_and_empty_falls_back(self):
        index = ComponentIndex.from_file(ROOT / "panel" / "components.index.json")
        self._write_conf("gh-proxy.org")
        status = M.mirror_order_status(index, environ={})
        self.assertEqual(status["source"], "config")
        self.assertEqual(status["effective"][:2], ["gh-proxy.org", "gh-proxy.com"])
        self.assertEqual(status["configured"], ["gh-proxy.org"])
        self._write_conf("")
        status = M.mirror_order_status(index, environ={})
        self.assertEqual(status["source"], "index")
        self.assertEqual(status["effective"],
                         ["gh-proxy.com", "gh-proxy.org", "registry.npmmirror.com"])

    def test_env_status_takes_precedence_but_keeps_configured_value(self):
        index = ComponentIndex.from_file(ROOT / "panel" / "components.index.json")
        self._write_conf("gh-proxy.com")
        status = M.mirror_order_status(index, environ={M.MIRROR_ORDER_ENV: "gh-proxy.org"})
        self.assertEqual(status["source"], "env")
        self.assertEqual(status["env"], "gh-proxy.org")
        self.assertEqual(status["configured"], ["gh-proxy.com"])
        self.assertEqual(status["effective"][:2], ["gh-proxy.org", "gh-proxy.com"])

    def test_status_ignores_tokens_not_present_in_index_for_effective_list(self):
        index = ComponentIndex.from_file(ROOT / "panel" / "components.index.json")
        status = M.mirror_order_status(
            index, environ={M.MIRROR_ORDER_ENV: "future.example,gh-proxy.org"})
        self.assertEqual(status["effective"][:2], ["gh-proxy.org", "gh-proxy.com"])
        self.assertNotIn("future.example", status["effective"])


class MirrorDocsAndUiGuardTests(unittest.TestCase):
    def test_config_docs_document_env_key_priority_and_unchanged_invariants(self):
        text = (ROOT / "docs" / "CONFIG.md").read_text(encoding="utf-8")
        for needle in ("TLH_COMPONENTS_MIRROR_ORDER", "[components] mirror_order",
                       "/api/components/mirror-order", "官方 `url` 永远第一",
                       "固定 size/SHA-256/SRI 校验", "只读本地索引"):
            self.assertIn(needle, text, "CONFIG.md 缺：" + needle)

    def test_example_conf_usage_and_architecture_cover_mirror_order(self):
        example = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")
        self.assertIn("[components]", example)
        self.assertIn("# mirror_order =", example)
        self.assertIn("TLH_COMPONENTS_MIRROR_ORDER", example)
        for rel, needle in (("docs/USAGE.md", "镜像顺序"),
                            ("docs/ARCHITECTURE.md", "component_mirrors.py"),
                            ("docs/ARCHITECTURE.md", "/api/components/mirror-order")):
            self.assertIn(needle, (ROOT / rel).read_text(encoding="utf-8"),
                          f"{rel} 缺：{needle}")

    def test_chat_ui_exposes_mirror_order_controls(self):
        markup = (ROOT / "web" / "assets" / "chat" / "settings-markup.js").read_text(
            encoding="utf-8")
        for ident in ("componentsMirrorOrder", "componentsMirrorSave"):
            self.assertIn(f'id="{ident}"', markup)
        module = (ROOT / "web" / "assets" / "chat" / "components-download.js").read_text(
            encoding="utf-8")
        self.assertIn('"/api/components/mirror-order"', module)
        self.assertIn("function saveMirror", module)
        self.assertIn("function mirror", module)


if __name__ == "__main__":
    unittest.main()
