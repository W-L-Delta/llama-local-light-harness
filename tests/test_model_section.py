# -*- coding: utf-8 -*-
"""设置写入必须落到真实段：base -> [gpu]，自建卡 -> [<role>]。

回归背景：POST /api/model/request-params 与 /api/model/thinking 直接把 role 当段名，
base 的设置写进新建的 [base] 段，/api/state 永远读到旧值（现实里表现为"改了没反应"）。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import config  # noqa: E402
from api import post_models  # noqa: E402


class MappingTest(unittest.TestCase):
    def test_base_maps_to_gpu(self):
        self.assertEqual(config.model_section("base"), "gpu")
        self.assertEqual(config.model_section("BASE"), "gpu")

    def test_custom_role_is_itself(self):
        self.assertEqual(config.model_section("qwen4"), "qwen4")

    def test_modelcards_uses_same_function(self):
        import modelcards
        self.assertEqual(modelcards.model_section("base"), "gpu")


class WriteGoesToRealSectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="conf-section-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text("[models]\nactive = base\n\n[gpu]\nmax_tokens = 4096\n",
                             encoding="utf-8")
        patches = [mock.patch.object(config, "CONF", self.conf)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_update_conf_into_gpu_creates_no_phantom_section(self):
        config.update_conf({config.model_section("base"): {"max_tokens": "4608"}})
        text = self.conf.read_text(encoding="utf-8")
        self.assertIn("max_tokens = 4608", text)
        self.assertNotIn("[base]", text)
        self.assertEqual(config.parse_conf()["gpu"]["max_tokens"], "4608")

    def _app(self):
        import types
        app = types.SimpleNamespace()
        app.parse_conf = config.parse_conf
        app.all_roles = lambda values: {"base": {}}
        app.build_models = lambda values: {"base": {"max_tokens": 4096,
                                                    "thinking_levels": ["off", "on"],
                                                    "thinking_kwarg": "enable_thinking",
                                                    "think_max_tok": 0}}
        app.backup_conf = mock.Mock()
        app.update_conf = mock.Mock()
        return app

    def test_request_params_route_writes_gpu_section(self):
        class H:
            out = None
            def _json(self, payload, status=200): self.out = (payload, status); return self.out
            def _error(self, message, status=400): self.out = ({"error": message}, status); return self.out
        app = self._app()
        post_models.post_22_model_request_params(
            H(), "", {"model": "base", "max_tokens": 4608}, app)
        app.update_conf.assert_called_once_with({"gpu": {"max_tokens": "4608"}})

    def test_thinking_route_writes_gpu_section(self):
        class H:
            out = None
            def _json(self, payload, status=200): self.out = (payload, status); return self.out
            def _error(self, message, status=400): self.out = ({"error": message}, status); return self.out
        app = self._app()
        post_models.post_24_model_thinking(
            H(), "", {"model": "base", "thinking": "on"}, app)
        app.update_conf.assert_called_once_with({"gpu": {"thinking": "on"}})


if __name__ == "__main__":
    unittest.main()
