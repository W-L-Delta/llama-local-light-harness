# -*- coding: utf-8 -*-
"""运行实例 /props 的实际 n_ctx 优先于卡片 ctx。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from agent import runtime  # noqa: E402
from _agent_loop_helpers import make_view  # noqa: E402


class RuntimeContextCase(unittest.TestCase):
    def test_props_n_ctx_and_card_fallback(self):
        view = make_view(ctx=8192, actual_ctx=16384)
        props = {"default_generation_settings": {"n_ctx": 32768},
                 "modalities": {"vision": True}}
        with mock.patch("config.parse_conf", return_value={}), \
                mock.patch("core.panelproc.pool_cfg", return_value={"enabled": False}), \
                mock.patch.object(runtime, "server_base_for",
                                  return_value="http://127.0.0.1:43123"), \
                mock.patch("core.llama_props.props", return_value=props):
            vision, ctx = runtime.runtime_props(view)
        self.assertTrue(vision)
        self.assertEqual(ctx, 32768)
        self.assertEqual(runtime.ctx_limit(view), 16384)

    def test_card_ctx_used_when_no_actual(self):
        view = make_view(ctx=8192, actual_ctx=0)
        with mock.patch("config.parse_conf", return_value={}), \
                mock.patch("core.panelproc.pool_cfg", return_value={"enabled": False}), \
                mock.patch.object(runtime, "server_base_for",
                                  return_value="http://127.0.0.1:43123"), \
                mock.patch("core.llama_props.props", return_value={}):
            self.assertEqual(runtime.runtime_props(view), (False, 0))
        with mock.patch("config.parse_conf", return_value={}), \
                mock.patch("core.panelproc.pool_cfg", return_value={"enabled": False}), \
                mock.patch.object(runtime, "server_base_for",
                                  return_value="http://127.0.0.1:43123"), \
                mock.patch("core.llama_props.props", return_value={}):
            self.assertEqual(runtime.ctx_limit(view), 8192)


if __name__ == "__main__":
    unittest.main()
