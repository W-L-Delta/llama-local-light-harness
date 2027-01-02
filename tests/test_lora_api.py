# -*- coding: utf-8 -*-
"""LoRA API 模块（panel/api/post_loras.py）的响应形状与错误映射测试。

不经过 post_routes（由主代理统一接线）：直接调用模块里的路由函数并断言
_json/_error 的结果。覆盖 list / import / delete（含 need_confirm 200）/
lora-scale（只改该项、400/404 错误映射）。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))

import config  # noqa: E402
from api import post_loras  # noqa: E402
from core import lora_store  # noqa: E402


class _Handler:
    def __init__(self):
        self.sent = None

    def _error(self, msg, code=400):
        self.sent = ("error", msg, code)
        return self.sent

    def _json(self, body, code=200):
        self.sent = ("json", body, code)
        return self.sent


class LoraApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-api-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.data = self.tmp / "data"
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text("[model]\nmodel = m.gguf\n[gpu]\n", encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {"LLAMA_PANEL_DATA": str(self.data)})
        self._env.start()
        self.addCleanup(self._env.stop)
        self._conf = mock.patch.object(config, "CONF", self.conf)
        self._conf.start()
        self.addCleanup(self._conf.stop)
        lora_store.set_data_dir(None)
        self.h = _Handler()
        self.src = self.tmp / "adapter.gguf"
        self.src.write_bytes(b"api-adapter-bytes")

    def _call(self, fn, payload):
        return fn(self.h, "/api/x", payload, None)

    # ---- list ----
    def test_routes_table_and_list_empty(self):
        self.assertEqual(set(post_loras.ROUTES), {
            "/api/loras/list", "/api/loras/import", "/api/loras/delete",
            "/api/model/lora-scale"})
        result = self._call(post_loras.post_loras_list, {})
        self.assertEqual(result[0], "json")
        self.assertEqual(result[2], 200)
        self.assertEqual(result[1], {"ok": True, "items": []})

    # ---- import ----
    def test_import_requires_paths_list(self):
        for payload in ({}, {"paths": []}, {"paths": None}, {"paths": 5}):
            result = self._call(post_loras.post_loras_import, payload)
            self.assertEqual(result[0], "error", payload)
            self.assertEqual(result[2], 400)

    def test_import_returns_results_and_items_with_partial_failures(self):
        missing = self.tmp / "missing.gguf"
        txt = self.tmp / "note.txt"
        txt.write_bytes(b"x")
        result = self._call(post_loras.post_loras_import,
                            {"paths": [str(self.src), str(missing), str(txt)]})
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 200)
        body = result[1]
        self.assertTrue(body["ok"])
        self.assertFalse(body["all_ok"])
        self.assertEqual(body["imported"], 1)
        self.assertEqual(body["failed"], 2)
        self.assertEqual(len(body["results"]), 3)
        self.assertTrue(body["results"][0]["ok"])
        self.assertEqual(body["results"][1]["code"], "missing")
        self.assertEqual(body["results"][2]["code"], "not_gguf")
        self.assertEqual(len(body["items"]), 1)
        item = body["items"][0]
        self.assertEqual(item["id"], body["results"][0]["id"])
        self.assertEqual(item["name"], "adapter.gguf")
        self.assertTrue(item["file_exists"])
        # 再导入同内容 → 去重成功，items 不变
        again = self._call(post_loras.post_loras_import, {"paths": str(self.src)})
        self.assertEqual(again[0], "json", again)
        self.assertTrue(again[1]["all_ok"])
        self.assertTrue(again[1]["results"][0]["deduplicated"])
        self.assertEqual(len(again[1]["items"]), 1)

    # ---- delete ----
    def test_delete_unknown_returns_404(self):
        result = self._call(post_loras.post_loras_delete,
                            {"id": "lora_0000000000000000"})
        self.assertEqual(result[0], "error")
        self.assertEqual(result[2], 404)
        missing_id = self._call(post_loras.post_loras_delete, {})
        self.assertEqual(missing_id[0], "error")
        self.assertEqual(missing_id[2], 400)

    def test_delete_enabled_need_confirm_is_http_200_then_cleans(self):
        imported = self._call(post_loras.post_loras_import, {"paths": [str(self.src)]})
        lid = imported[1]["items"][0]["id"]
        self.conf.write_text(
            "[model]\nmodel = m.gguf\n[gpu]\nn_gpu_layers = 12\n"
            "lora_enabled = " + lid + "\n"
            'lora_scales = {"' + lid + '":1.5,"lora_other":0.5}\n',
            encoding="utf-8")
        pending = self._call(post_loras.post_loras_delete, {"id": lid})
        self.assertEqual(pending[0], "json", pending)
        self.assertEqual(pending[2], 200)
        body = pending[1]
        self.assertFalse(body["ok"])
        self.assertTrue(body["need_confirm"])
        self.assertEqual(body["id"], lid)
        self.assertEqual([a["role"] for a in body["affected"]], ["base"])
        self.assertIn("label", body["affected"][0])
        # 未确认：条目和配置都在
        self.assertEqual(len(self._call(post_loras.post_loras_list, {})[1]["items"]), 1)
        values = config.parse_conf()
        self.assertEqual(values["gpu"]["lora_enabled"], lid)
        # 确认后：条目删除、引用与缩放清理、源文件仍在
        done = self._call(post_loras.post_loras_delete, {"id": lid, "confirm": True})
        self.assertEqual(done[0], "json", done)
        self.assertEqual(done[2], 200)
        self.assertTrue(done[1]["ok"])
        self.assertEqual(done[1]["deleted"], lid)
        self.assertEqual(self._call(post_loras.post_loras_list, {})[1]["items"], [])
        values = config.parse_conf()
        self.assertEqual(values["gpu"]["lora_enabled"], "")
        self.assertEqual(json.loads(values["gpu"]["lora_scales"]), {"lora_other": 0.5})
        self.assertEqual(values["gpu"]["n_gpu_layers"], "12")
        self.assertTrue(self.src.is_file())

    # ---- lora-scale ----
    def test_lora_scale_only_writes_that_scale(self):
        imported = self._call(post_loras.post_loras_import, {"paths": [str(self.src)]})
        lid = imported[1]["items"][0]["id"]
        other = "lora_0000000000000001"
        self.conf.write_text(
            "# comment\n[model]\nmodel = m.gguf\n[gpu]\n"
            "lora_enabled = " + lid + "," + other + "\n"
            'lora_scales = {"' + lid + '":1.5}\n'
            "extra_args = --keep\n",
            encoding="utf-8")
        before = self.conf.read_text(encoding="utf-8").splitlines()
        result = self._call(post_loras.post_model_lora_scale,
                            {"model": "base", "id": lid, "scale": "1.236"})
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 200)
        body = result[1]
        self.assertTrue(body["ok"])
        self.assertEqual(body["model"], "base")
        self.assertEqual(body["id"], lid)
        self.assertEqual(body["scale"], 1.24)
        self.assertEqual(body["lora_scales"], {lid: 1.24})
        after = self.conf.read_text(encoding="utf-8").splitlines()
        changed = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
        self.assertEqual(len(changed), 1)
        self.assertTrue(after[changed[0]].startswith("lora_scales = "))
        self.assertIn("lora_enabled = " + lid + "," + other, after)
        self.assertIn("extra_args = --keep", after)
        self.assertIn("# comment", after)

    def test_lora_scale_error_mapping(self):
        imported = self._call(post_loras.post_loras_import, {"paths": [str(self.src)]})
        lid = imported[1]["items"][0]["id"]
        missing_model = self._call(post_loras.post_model_lora_scale,
                                   {"id": lid, "scale": "1.0"})
        self.assertEqual(missing_model[2], 400)
        missing_id = self._call(post_loras.post_model_lora_scale,
                                {"model": "base", "scale": "1.0"})
        self.assertEqual(missing_id[2], 400)
        missing_scale = self._call(post_loras.post_model_lora_scale,
                                   {"model": "base", "id": lid})
        self.assertEqual(missing_scale[2], 400)
        for bad in ("3", "-1", "nan", "inf", "abc", None):
            result = self._call(post_loras.post_model_lora_scale,
                                {"model": "base", "id": lid, "scale": bad})
            self.assertEqual(result[0], "error", (bad, result))
            self.assertEqual(result[2], 400, (bad, result))
        unknown = self._call(post_loras.post_model_lora_scale,
                             {"model": "base", "id": "lora_ffffffffffffffff", "scale": "1.0"})
        self.assertEqual(unknown[0], "error")
        self.assertEqual(unknown[2], 404)
        unknown_card = self._call(post_loras.post_model_lora_scale,
                                  {"model": "nosuchcard", "id": lid, "scale": "1.0"})
        self.assertEqual(unknown_card[0], "error")
        self.assertEqual(unknown_card[2], 404)
        # 出错不写配置
        self.assertNotIn("lora_scales", config.parse_conf().get("gpu", {}))

    def test_non_dict_payload_is_handled(self):
        for fn in (post_loras.post_loras_list, post_loras.post_loras_import,
                   post_loras.post_loras_delete, post_loras.post_model_lora_scale):
            result = fn(self.h, "/api/x", None, None)
            self.assertIn(result[0], ("json", "error"), fn.__name__)


if __name__ == "__main__":
    unittest.main()
