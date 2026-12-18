# -*- coding: utf-8 -*-
"""GGUF 头解析的单元测试：用合成的最小 GGUF，不依赖真实模型文件。"""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core.gguf import gguf_meta  # noqa: E402


def _kv_str(name, value):
    raw = value.encode("utf-8")
    return struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", 8) + struct.pack("<Q", len(raw)) + raw


def _kv_u32(name, value):
    return struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", 4) + struct.pack("<I", value)


def _kv_i32(name, value):
    return struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", 5) + struct.pack("<i", value)


def _kv_str_array(name, items):
    out = struct.pack("<Q", len(name)) + name.encode() + struct.pack("<I", 9)
    out += struct.pack("<I", 8) + struct.pack("<Q", len(items))
    for item in items:
        raw = item.encode("utf-8")
        out += struct.pack("<Q", len(raw)) + raw
    return out


def _build(pairs):
    return (b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0)
            + struct.pack("<Q", len(pairs)) + b"".join(pairs))


class GgufMetaTest(unittest.TestCase):
    def _write(self, data):
        fd, name = tempfile.mkstemp(suffix=".gguf")
        with open(fd, "wb") as fh:
            fh.write(data)
        self.addCleanup(lambda: Path(name).unlink(missing_ok=True))
        return name

    def test_parses_scalars_and_tools(self):
        path = self._write(_build([
            _kv_str("general.architecture", "qwen2"),
            _kv_u32("general.file_type", 15),
            _kv_u32("qwen2.block_count", 32),
            _kv_u32("qwen2.attention.head_count", 32),
            _kv_u32("qwen2.attention.head_count_kv", 8),
            _kv_u32("qwen2.embedding_length", 4096),
            _kv_u32("qwen2.context_length", 32768),
            _kv_u32("qwen2.expert_count", 0),
            _kv_str("tokenizer.chat_template", "{% if tools %}{{ x }}{% endif %}"),
        ]))
        meta = gguf_meta(path)
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["arch"], "qwen2")
        self.assertEqual(meta["file_type"], 15)
        self.assertEqual(meta["layers"], 32)
        self.assertEqual(meta["heads"], 32)
        self.assertEqual(meta["heads_kv"], 8)
        self.assertEqual(meta["embd"], 4096)
        self.assertEqual(meta["ctx_train"], 32768)
        self.assertEqual(meta["experts"], 0)
        self.assertTrue(meta["has_tools"])

    def test_parses_projector_metadata(self):
        path = self._write(_build([
            _kv_str("general.architecture", "clip"),
            _kv_str("general.type", "mmproj"),
            _kv_str("general.name", "Qwen4-35B-A3B"),
            _kv_u32("clip.vision.projection_dim", 2048),
            _kv_u32("clip.vision.embedding_length", 1152),
            _kv_u32("clip.vision.block_count", 27),
        ]))
        meta = gguf_meta(path)
        self.assertEqual(meta["type"], "mmproj")
        self.assertEqual(meta["name"], "Qwen4-35B-A3B")
        self.assertEqual(meta["proj_dim"], 2048)
        self.assertEqual(meta["clip_embd"], 1152)

    def test_skips_large_token_array(self):
        path = self._write(_build([
            _kv_str_array("tokenizer.ggml.tokens", ["a", "bb", "ccc"]),
            _kv_u32("llama.block_count", 24),
        ]))
        meta = gguf_meta(path)
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["layers"], 24)

    def test_split_shard_reads_first_shard_metadata(self):
        # 外部/Linux 卡路径有时指到后几片；KV 段只在第一片，能力字段仍要从第一片读。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "Qwen4-35B-A3B-00001-of-00002.gguf"
            p2 = root / "Qwen4-35B-A3B-00002-of-00002.gguf"
            p1.write_bytes(_build([
                _kv_str("general.architecture", "qwen4exp"),
                _kv_u32("qwen4exp.block_count", 41),
                _kv_str("tokenizer.chat_template",
                        "{% if reasoning_effort not in ('high','low') %}{% endif %}"),
            ]))
            p2.write_bytes(_build([]))
            meta = gguf_meta(str(p2))
            self.assertTrue(meta["ok"], meta)
            self.assertEqual(meta["arch"], "qwen4exp")
            self.assertEqual(meta["layers"], 41)
            self.assertEqual(meta["thinking_kwarg"], "reasoning_effort")
            self.assertEqual(gguf_meta(str(p1))["layers"], 41)

    def test_bad_magic(self):
        path = self._write(b"NOPE" + b"\x00" * 32)
        self.assertFalse(gguf_meta(path)["ok"])

    def test_truncated(self):
        data = _build([_kv_u32("qwen2.block_count", 32)])
        path = self._write(data[:-2])
        self.assertFalse(gguf_meta(path)["ok"])

    def test_truncated_string_array(self):
        """故障注入：词表字符串数组少最后一字节时不能让解析崩或误报 ok。"""
        data = _build([_kv_str_array("tokenizer.ggml.tokens", ["a", "bb"])])
        path = self._write(data[:-1])
        meta = gguf_meta(path)
        self.assertFalse(meta["ok"])
        self.assertEqual(meta["layers"], 0)

    def test_missing(self):
        self.assertFalse(gguf_meta(str(Path(tempfile.gettempdir()) / "no-such-model.gguf"))["ok"])
        self.assertFalse(gguf_meta("")["ok"])


if __name__ == "__main__":
    unittest.main()
