# -*- coding: utf-8 -*-
"""模型外观 sidecar：主题色 / 聊天背景 的校验与持久化。"""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import modellook  # noqa: E402

PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 64).decode()


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="model-look-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        p = mock.patch.object(modellook, "LOOK_FILE", self.tmp / "model-themes.json")
        p.start()
        self.addCleanup(p.stop)


class AccentTest(_Base):
    def test_saves_and_normalizes_hex(self):
        modellook.save_accent("qwen_3_5", "#AABBCC")
        self.assertEqual(modellook.look_for("qwen_3_5")["accent"], "#aabbcc")

    def test_empty_or_default_clears(self):
        modellook.save_accent("r1", "#123456")
        modellook.save_accent("r1", "")
        self.assertEqual(modellook.look_for("r1")["accent"], "")
        modellook.save_accent("r1", "#123456")
        modellook.save_accent("r1", "default")
        self.assertEqual(modellook.look_for("r1")["accent"], "")

    def test_invalid_accent_rejected(self):
        for bad in ("red", "#12345", "rgb(1,2,3)", "#GGGGGG"):
            with self.assertRaises(ValueError):
                modellook.save_accent("r1", bad)

    def test_bad_role_rejected(self):
        for bad in ("", "../x", "a b", "x" * 60):
            with self.assertRaises(ValueError):
                modellook.save_accent(bad, "#123456")


class BackgroundTest(_Base):
    def test_saves_data_url(self):
        modellook.save_background("r1", PNG)
        self.assertTrue(modellook.look_for("r1")["background"].startswith("data:image/png"))

    def test_rejects_non_data_url(self):
        for bad in ("http://example.com/a.png", "data:text/plain;base64,AAA", "/tmp/a.png"):
            with self.assertRaises(ValueError):
                modellook.save_background("r1", bad)

    def test_rejects_too_large(self):
        big = "data:image/png;base64," + "A" * (modellook.MAX_BACKGROUND_CHARS + 10)
        with self.assertRaises(ValueError) as ctx:
            modellook.save_background("r1", big)
        self.assertIn("太大", str(ctx.exception))

    def test_clear(self):
        modellook.save_background("r1", PNG)
        modellook.clear_background("r1")
        self.assertEqual(modellook.look_for("r1")["background"], "")

    def test_empty_background_clears(self):
        modellook.save_background("r1", PNG)
        modellook.save_background("r1", "")
        self.assertEqual(modellook.look_for("r1")["background"], "")


class StateTest(_Base):
    def test_only_non_empty_entries(self):
        modellook.save_accent("a", "#010203")
        modellook.save_background("b", PNG)
        modellook.save_accent("c", "")
        state = modellook.state_look()
        self.assertEqual(sorted(state), ["a", "b"])
        self.assertEqual(state["a"], {"accent": "#010203"})

    def test_persists_across_reads(self):
        modellook.save_accent("a", "#010203")
        self.assertTrue(modellook.LOOK_FILE.exists())
        self.assertEqual(modellook.look_for("a")["accent"], "#010203")

    def test_corrupt_file_is_tolerated(self):
        modellook.LOOK_FILE.write_text("{not json", encoding="utf-8")
        self.assertEqual(modellook.state_look(), {})
        modellook.save_accent("a", "#010203")   # 仍可写
        self.assertEqual(modellook.state_look()["a"]["accent"], "#010203")


class PublicShapeTest(_Base):
    """对外形状：不允许把 data URL 塞进 state / model-look（会让 5 秒轮询变成 MB 级）。"""

    def test_public_entry_exposes_rev_not_data_url(self):
        modellook.save_background("r1", PNG)
        entry = modellook.public_entry("r1")
        self.assertNotIn("background", entry, "不应再回 data URL")
        self.assertTrue(entry["bg"], "应给出内容 rev")
        self.assertNotIn("data:", json.dumps(entry))

    def test_state_look_only_carries_rev(self):
        modellook.save_background("r1", PNG)
        modellook.save_accent("r1", "#010203")
        state = modellook.state_look()
        self.assertEqual(state["r1"]["accent"], "#010203")
        self.assertNotIn("data:", json.dumps(state))

    def test_background_bytes_roundtrip(self):
        modellook.save_background("r1", PNG)
        got = modellook.background_bytes("r1")
        self.assertIsNotNone(got)
        blob, mime = got
        self.assertTrue(blob.startswith(b"\x89PNG"))
        self.assertEqual(mime, "image/png")

    def test_background_bytes_missing(self):
        self.assertIsNone(modellook.background_bytes("nope"))
        self.assertIsNone(modellook.background_bytes(""))

    def test_rev_is_stable_and_content_addressed(self):
        a = modellook.background_rev(PNG)
        self.assertEqual(a, modellook.background_rev(PNG))
        self.assertEqual(len(a), 12)
        self.assertNotEqual(a, modellook.background_rev(PNG + "x"))
        self.assertEqual(modellook.background_rev(""), "")

    def test_global_default_background_uses_reserved_role_but_is_not_a_model_override(self):
        key = modellook.DEFAULT_BACKGROUND_ROLE
        self.assertEqual(key, "__default__")
        modellook.save_background(key, PNG)
        self.assertTrue(modellook.public_entry(key)["bg"])
        self.assertIsNotNone(modellook.background_bytes(key))
        self.assertEqual(modellook.state_look(), {}, "全局兜底图不能出现在模型卡 modelLook.entries")
        modellook.clear_background(key)
        self.assertIsNone(modellook.background_bytes(key))


if __name__ == "__main__":
    unittest.main()
