# -*- coding: utf-8 -*-
"""组件上游验签：真实 RSA-2048 测试向量、fail-closed 与可扩展钩子。

向量由 OpenSSL 3.6.5 生成并用 `openssl dgst -sha256 -verify` 复核（私钥不入库）：
消息为 ``b"tlh-component-signature-test-vector-v1\\n"``，签名为 RSASSA-PKCS1-v1_5 + SHA-256。
"""
import base64
import hashlib
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_signature as SIG  # noqa: E402
from core.component_errors import (  # noqa: E402
    ComponentSpecError, SignatureError, SignatureMismatch, SignatureUnsupported,
)
from core.component_index import ComponentIndex  # noqa: E402

MESSAGE = b"tlh-component-signature-test-vector-v1\n"
SHA256 = "e1fde6a26c1a0f98b1c19dd424d254df2dfc7d8e963051f85ae673a54eae7872"
PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA7Gl1HxS6/UGo4iNMsG7t
Oo/nsidnecAKBbCaNeHQejzJPPcpxXNRK8SFA3l6JLKsHl76Q17Xi5iuR20AaUbK
Ly7neFbEkJ/vVJtmyz7vA4ah9Xq873CGl54+OwLjDPPENXlUAQats/FPR05SgVRe
xKzfdG571NbUPdWqqG0E7I5CVc203YMIB7dRh57r/w8JBSp7lXkknVHEZImB6hO/
hLq4bOeiU2GvW6zD7yaqtW5GvhGk/ErL2FQUskkeLWjhH/kZBY9zWuy2zXin3EAu
Jv+pK6pfazsH+Q4Vdk6wK5O4IsbS4JD9K1AzmQsjJJGIiwdIUpLsJRDy5LvC0jUY
QQIDAQAB
-----END PUBLIC KEY-----
"""
SIGNATURE = (
    "bA7Y0l+rLEg7yIMEepVEsRqZ2UfLUFhhjkiVH6Fqllp/G4FxEOJbIjLZLXLrYqEoP4RDkUpKg+k0k3vlik0oOV"
    "wc/3p9iGnl2FDSq3gpden84das446h+w/JcR+NNX3VwZwYK8YnoPzihKqZpeVvtFvYtI4ijQN76CJ9tAguvs0r"
    "tKnBJrrXpBqEjRI+K/WpBIX+eR+/bt8FQULmsnLL86JqroyH68rmDvg363Jkm5KZZhrap9U8m9Hag//fhu88AB"
    "bQWRcbviMRL9bErTHNFE4F5Pnq70HqUvkh0wCExt+hP5zvAmukcN+nprq/BW4Y6n8lIYxQ9aDU+1tlsk2JcQ=="
)


def declaration(**over):
    base = {"algorithm": "rsa-sha256", "publicKey": PUBLIC_KEY,
            "signature": SIGNATURE, "keyId": "test-2027"}
    base.update(over)
    return base


class SignatureVectorTests(unittest.TestCase):
    def test_vector_sha_and_valid_signature(self):
        self.assertEqual(hashlib.sha256(MESSAGE).hexdigest(), SHA256)
        parsed = SIG.parse_signature(declaration(), "variant.signature")
        result = SIG.verify_signature(parsed, artifact_sha256=SHA256)
        self.assertEqual(result, {
            "declared": True, "status": "verified", "algorithm": "rsa-sha256",
            "keyId": "test-2027",
        })

    def test_tampered_content_and_signature_fail_closed(self):
        parsed = SIG.parse_signature(declaration(), "x")
        other_sha = hashlib.sha256(b"other content").hexdigest()
        with self.assertRaises(SignatureMismatch) as ctx:
            SIG.verify_signature(parsed, artifact_sha256=other_sha)
        self.assertEqual(ctx.exception.code, "signature_mismatch")
        raw = bytearray(base64.b64decode(SIGNATURE))
        raw[-1] ^= 0x01
        bad = declaration(signature=base64.b64encode(bytes(raw)).decode("ascii"))
        with self.assertRaises(SignatureMismatch):
            SIG.verify_signature(bad, artifact_sha256=SHA256)

    def test_unsigned_is_explicitly_unverified(self):
        self.assertEqual(SIG.describe_signature({}), {
            "declared": False, "status": "unverified", "algorithm": "", "keyId": "",
        })
        self.assertEqual(SIG.describe_signature(None)["status"], "unverified")
        self.assertEqual(SIG.verify_signature({}, artifact_sha256=SHA256)["status"],
                         "unverified")

    def test_declared_but_unchecked_is_not_verified(self):
        described = SIG.describe_signature(declaration())
        self.assertTrue(described["declared"])
        self.assertEqual(described["status"], "unverified")

    def test_unsupported_algorithm_and_bad_key_fail_closed(self):
        with self.assertRaises(SignatureUnsupported):
            SIG.verify_signature(declaration(algorithm="ed25519"), artifact_sha256=SHA256)
        with self.assertRaises(SignatureError):
            SIG.verify_signature(declaration(publicKey="not-a-pem"), artifact_sha256=SHA256)
        with self.assertRaises(SignatureError):
            SIG.verify_signature(declaration(signature="%%%"), artifact_sha256=SHA256)

    def test_parse_signature_rejects_incomplete_declarations(self):
        for bad in ("x", 1, [], {"algorithm": "rsa-sha256"},
                    {"algorithm": "", "publicKey": PUBLIC_KEY, "signature": SIGNATURE},
                    {"algorithm": "rsa-sha256", "publicKey": "", "signature": SIGNATURE},
                    {"algorithm": "rsa-sha256", "publicKey": PUBLIC_KEY, "signature": "%%%"}):
            with self.assertRaises(ComponentSpecError, msg=repr(bad)):
                SIG.parse_signature(bad, "sig")

    def test_extensible_verifier_hook(self):
        def checker(public_key, signature, digest):
            self.assertEqual(public_key, "KEY")
            self.assertEqual(signature, b"sig")
            self.assertEqual(digest, SHA256)
            return True

        with mock.patch.dict(SIG._VERIFIERS, {"test-hook": checker}):
            self.assertIn("test-hook", SIG.supported_algorithms())
            result = SIG.verify_signature(
                {"algorithm": "test-HOOK", "publicKey": "KEY",
                 "signature": base64.b64encode(b"sig").decode("ascii")},
                artifact_sha256=SHA256)
        self.assertEqual(result["status"], "verified")
        self.assertNotIn("test-hook", SIG.supported_algorithms())

    def test_index_parses_signature_and_defaults_to_empty(self):
        raw = {"schemaVersion": 1, "components": [{
            "id": "mcp.demo", "name": "Demo", "category": "mcp",
            "versions": [{"version": "1.0.0", "variants": {
                "win-x64-cpu": {
                    "platform": "win32", "arch": "x64", "url": "https://example.invalid/a",
                    "size": 1, "sha256": "0" * 64, "installType": "single-binary",
                    "entry": "a.exe", "signature": declaration(),
                },
                "linux-x64-cpu": {
                    "platform": "linux", "arch": "x64", "url": "https://example.invalid/b",
                    "size": 1, "sha256": "1" * 64, "installType": "single-binary",
                    "entry": "b",
                },
            }}],
        }]}
        index = ComponentIndex.from_dict(raw)
        version = index.version("mcp.demo", "1.0.0")
        signed = version.variants["win-x64-cpu"]
        self.assertEqual(signed.signature["algorithm"], "rsa-sha256")
        self.assertEqual(signed.signature["keyId"], "test-2027")
        plain = version.variants["linux-x64-cpu"]
        self.assertEqual(plain.signature, {})


if __name__ == "__main__":
    unittest.main()
