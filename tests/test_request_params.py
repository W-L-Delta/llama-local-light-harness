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
        app.update_conf.assert_called_once_with({"base": {"max_tokens": "8192"}})
        # 关键：不能有后台任务（那会重启模型）
        app.JOB.start.assert_not_called()

    def test_out_of_range_rejected(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(h, "", {"model": "base", "max_tokens": 8}, app)
        payload, status = h.out
        self.assertEqual(status, 400)
        self.assertIn("16..32768", payload["error"])
        app.update_conf.assert_not_called()

    def test_unknown_model_rejected(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(h, "", {"model": "nope", "max_tokens": 512}, app)
        self.assertEqual(h.out[1], 400)
        app.update_conf.assert_not_called()

    def test_missing_key_rejected(self):
        h, app = _H(), _app()
        post_models.post_22_model_request_params(h, "", {"model": "base"}, app)
        self.assertEqual(h.out[1], 400)


if __name__ == "__main__":
    unittest.main()
