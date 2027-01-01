# -*- coding: utf-8 -*-
"""请求级参数（max_tokens）即时保存（审计 §11.2）。

以前控制台只能「应用并重启」，max_tokens 改一次就重启 llama-server；这里钉住
「只写配置、不启动后台任务」这条语义。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_models  # noqa: E402


class _H:
    def __init__(self):
        self.out = None

    def _json(self, payload, status=200):
        self.out = (payload, status)
        return self.out

    def _error(self, message, status=400):
        self.out = ({"error": message}, status)
        return self.out


def _app(**kwargs):
    app = mock.Mock()
    app.parse_conf.return_value = {"base": {}}
    app.all_roles.return_value = ["base", "qwen"]
    for key, value in kwargs.items():
        setattr(app, key, value)
    return app


class RequestParamsTest(unittest.TestCase):
    def test_saves_max_tokens_without_starting_job(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(h, "", {"model": "base", "max_tokens": 8192}, app)
        payload, status = h.out
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["max_tokens"], 8192)
        self.assertEqual(payload["applies"], "request")
        app.backup_conf.assert_called_once()
        app.update_conf.assert_called_once_with({"gpu": {"max_tokens": "8192"}})
        # 关键：不能有后台任务（那会重启模型）
        app.JOB.start.assert_not_called()

    def test_out_of_range_rejected(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(h, "", {"model": "base", "max_tokens": 8}, app)
        payload, status = h.out
        self.assertEqual(status, 400)
        self.assertIn("16..131072", payload["error"])
        app.update_conf.assert_not_called()

    def test_accepts_128k_and_rejects_above(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "max_tokens": 131072}, app)
        self.assertEqual(h.out[1], 200)
        self.assertEqual(h.out[0]["max_tokens"], 131072)
        h, app = _H(), _app()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "max_tokens": 131073}, app)
        self.assertEqual(h.out[1], 400)
        app.update_conf.assert_not_called()

    def test_max_tokens_capped_by_current_context(self):
        app = _app(build_models=lambda values: {"base": {"ctx": 77 * 1024, "parallel": 1}})
        h = _H()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "max_tokens": 77 * 1024}, app)
        self.assertEqual(h.out[1], 200)
        app.update_conf.assert_called_once()
        h = _H()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "max_tokens": 77 * 1024 + 1}, app)
        self.assertEqual(h.out[1], 400)
        self.assertIn("16..78848", h.out[0]["error"])

    def test_max_tokens_capped_by_parallel_slot_context(self):
        app = _app(build_models=lambda values: {"base": {"ctx": 131072, "parallel": 4}})
        h = _H()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "max_tokens": 32768}, app)
        self.assertEqual(h.out[1], 200)
        h = _H()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "max_tokens": 32769}, app)
        self.assertEqual(h.out[1], 400)

    def test_unknown_model_rejected(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(h, "", {"model": "nope", "max_tokens": 512}, app)
        self.assertEqual(h.out[1], 400)
        app.update_conf.assert_not_called()

    def test_missing_key_rejected(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(h, "", {"model": "base"}, app)
        self.assertEqual(h.out[1], 400)


class RecommendPreservesMaxTokensTest(unittest.TestCase):
    def test_recommend_without_max_tokens_keeps_current_card_value(self):
        from core import tuning_apply
        apply = {"n_gpu_layers": "10", "ctx_size": "4096", "parallel": "1",
                 "cache_type_k": "q8_0", "cache_type_v": "q8_0",
                 "flash_attn": "on", "vision": "false", "web": "false", "extra_args": ""}
        with mock.patch.object(tuning_apply, "parse_conf", return_value={"base": {}}), \
             mock.patch.object(tuning_apply, "all_roles", return_value=["base"]), \
             mock.patch.object(tuning_apply, "build_models", return_value={"base": {"vision_ok": False, "max_tokens": 12288}}), \
             mock.patch.object(tuning_apply, "backup_conf"), \
             mock.patch.object(tuning_apply, "update_conf") as upd, \
             mock.patch.object(tuning_apply, "log"):
            result = tuning_apply.apply_recommend({"model": "base", "apply": apply})
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(upd.call_args[0][0]["gpu"]["max_tokens"], "12288")


class ThinkMaxTokTest(unittest.TestCase):
    """W2-11：思考长度上限是请求级设置，0=不限，非法值 400 不落盘。"""

    def _app(self):
        import types
        app = types.SimpleNamespace()
        app.parse_conf = lambda: {"base": {}}
        app.all_roles = lambda values: {"base": {}}
        app.build_models = lambda values: {"base": {"max_tokens": 4096, "think_max_tok": 0}}
        app.backup_conf = mock.Mock()
        app.update_conf = mock.Mock()
        return app

    def _h(self):
        class H:
            out = None
            def _json(self, payload, status=200):
                self.out = (payload, status); return self.out
            def _error(self, message, status=400):
                self.out = ({"error": message}, status); return self.out
        return H()

    def test_saves_value(self):
        from api import post_models
        h, app = self._h(), self._app()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "think_max_tok": 2048}, app)
        self.assertEqual(h.out[1], 200)
        self.assertEqual(h.out[0]["think_max_tok"], 2048)
        app.update_conf.assert_called_once_with({"gpu": {"think_max_tok": "2048"}})

    def test_zero_means_unlimited(self):
        from api import post_models
        h, app = self._h(), self._app()
        post_models.post_22_model_request_params(
            h, "", {"model": "base", "think_max_tok": 0}, app)
        self.assertEqual(h.out[1], 200)
        self.assertEqual(h.out[0]["think_max_tok"], 0)

    def test_out_of_range_rejected(self):
        from api import post_models
        for bad in (-1, 65537, "abc"):
            h, app = self._h(), self._app()
            post_models.post_22_model_request_params(
                h, "", {"model": "base", "think_max_tok": bad}, app)
            self.assertEqual(h.out[1], 400, bad)
            app.update_conf.assert_not_called()


if __name__ == "__main__":
    unittest.main()
