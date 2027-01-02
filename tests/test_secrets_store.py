# -*- coding: utf-8 -*-
"""本地凭据存储：DPAPI（Windows）/0600 文件、引用解析与脱敏。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.secrets_store import SecretError, SecretStore  # noqa: E402


class SecretStoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data" / "secrets.json"
        self.store = SecretStore(self.path)

    def test_set_get_has_delete_and_persistence(self):
        self.store.set("mcp.token", "s3cr3t-值")
        self.assertTrue(self.store.has("mcp.token"))
        self.assertEqual(self.store.get("mcp.token"), "s3cr3t-值")
        self.assertEqual(self.store.get("missing"), None)
        self.assertEqual(self.store.get("missing", "fallback"), "fallback")
        self.assertEqual(self.store.list_names(), ["mcp.token"])
        again = SecretStore(self.path)
        self.assertEqual(again.get("mcp.token"), "s3cr3t-值")
        self.assertTrue(again.delete("mcp.token"))
        self.assertFalse(again.delete("mcp.token"))
        self.assertIsNone(SecretStore(self.path).get("mcp.token"))

    def test_at_rest_file_does_not_contain_plaintext(self):
        self.store.set("api.key", "very-secret-plaintext")
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("very-secret-plaintext", raw)
        data = json.loads(raw)
        self.assertEqual(data["v"], 1)
        self.assertNotIn("value", json.dumps(data, ensure_ascii=False))
        if sys.platform == "win32":
            self.assertEqual(data["items"]["api.key"]["enc"], "dpapi")
        else:
            self.assertEqual(data["items"]["api.key"]["enc"], "file-0600")
            if os.name != "nt":
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_describe_never_exposes_values(self):
        self.store.set("a", "secret-value-a")
        info = self.store.describe()
        self.assertEqual(info["names"], ["a"])
        self.assertNotIn("secret-value-a", json.dumps(info, ensure_ascii=False))
        self.assertIn("updated", info["items"]["a"])

    def test_resolve_ref_and_redact(self):
        self.store.set("token", "abc123secret")
        self.assertEqual(self.store.resolve_ref("secret://token"), "abc123secret")
        self.assertEqual(self.store.resolve_ref("plain"), "plain")
        with self.assertRaises(SecretError):
            self.store.resolve_ref("secret://not-there")
        text = "Authorization: abc123secret and abc123secret"
        self.assertEqual(self.store.redact(text), "Authorization: [redacted:token] and [redacted:token]")
        self.assertEqual(self.store.redact("nothing"), "nothing")

    def test_rejects_bad_names_and_oversize_values(self):
        for name in ("", "../x", "a b", "x" * 65, ".hidden"):
            with self.subTest(name=name), self.assertRaises(SecretError):
                self.store.set(name, "x")
        with self.assertRaises(SecretError):
            self.store.set("ok", "x" * (64 * 1024 + 1))
        with self.assertRaises(SecretError):
            self.store.set("ok", 123)

    def test_corrupt_file_fails_closed(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(SecretError):
            self.store.get("any")
        self.path.write_text('{"v": 99, "items": {}}', encoding="utf-8")
        with self.assertRaises(SecretError):
            self.store.list_names()


if __name__ == "__main__":
    unittest.main()
