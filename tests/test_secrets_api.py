# -*- coding: utf-8 -*-
"""凭据 API：只列表/保存/删除，任何响应不回显凭据值。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_secrets as ps  # noqa: E402


class _H:
    def _json(self, body, status=200):
        return body, status

    def _error(self, message, status=400):
        return {"error": message}, status


class SecretApiCase(unittest.TestCase):
    def test_roundtrip_only_exposes_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ps.panelpaths, "DATA_DIR", Path(tmp)):
                body, status = ps.post_secret_set(_H(), "", {"name": "a.b", "value": "very-secret"}, None)
                self.assertEqual(status, 200)
                self.assertNotIn("very-secret", str(body))
                body, status = ps.post_secret_set(_H(), "", {"name": "a.b"}, None)
                self.assertEqual(status, 400)
                body, status = ps.post_secret_list(_H(), "", {}, None)
                self.assertEqual(status, 200)
                self.assertEqual(body["names"], ["a.b"])
                self.assertNotIn("very-secret", str(body))
                body, _ = ps.post_secret_delete(_H(), "", {"name": "a.b"}, None)
                self.assertTrue(body["deleted"])
                body, _ = ps.post_secret_list(_H(), "", {}, None)
                self.assertEqual(body["names"], [])

    def test_invalid_name_is_400(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ps.panelpaths, "DATA_DIR", Path(tmp)):
                body, status = ps.post_secret_set(_H(), "", {"name": "../x", "value": "v"}, None)
                self.assertEqual(status, 400)
                self.assertIn("凭据名", body["error"])


if __name__ == "__main__":
    unittest.main()
