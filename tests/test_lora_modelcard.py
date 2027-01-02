# -*- coding: utf-8 -*-
"""模型卡 LoRA/Skill 字段构建与 /api/apply 保存语义测试。

覆盖：build_models/card_settings 新增三键（含坏值回退、提示、未知项不崩溃）；
ops._apply 只带键才写、新勾选补默认 1.0、取消勾选保留 scale、数组/逗号串、
未知 LoRA 拒绝、skill_store 缺失时仅语法校验/存在时校验存在性。
"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))

try:
    from _gguf import build  # noqa: E402
except ImportError:  # `-m unittest tests.x` 包模式
    from tests._gguf import build  # noqa: E402
import core  # noqa: E402
import models  # noqa: E402
import ops  # noqa: E402
from core import card_loraconf, lora_store  # noqa: E402


class ModelCardFieldsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-card-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))
        self.coder_model = self.tmp / "c.gguf"
        self.coder_model.write_bytes(build([]))
        for name, value in (("load_prompts", {}), ("load_names", {}),
                            ("load_vision", {}), ("load_avatars", {})):
            p = mock.patch(f"modelcards_build.{name}", lambda value=value: dict(value))
            p.start()
            self.addCleanup(p.stop)

    def _values(self, **gpu):
        values = {"model": {"model": str(self.model), "coder": str(self.coder_model)},
                  "server": {}, "gpu": gpu}
        return values

    def test_defaults_for_base_and_custom_card(self):
        values = self._values()
        values["coder"] = {"lora_enabled": "lora_coder"}
        cards = models.build_models(values)
        base = cards["base"]
        self.assertEqual(base["lora_enabled"], [])
        self.assertEqual(base["lora_scales"], {})
        self.assertEqual(base["skills_enabled"], [])
        self.assertEqual(base["lora_scale_issues"], {})
        self.assertEqual(base["lora_scale_warnings"], [])
        coder = cards["coder"]
        self.assertEqual(coder["lora_enabled"], ["lora_coder"])
        self.assertEqual(coder["lora_scales"], {})
        # 现有字段不受影响
        self.assertIn("ngl", base)
        self.assertIn("extra_args", base)

    def test_configured_fields_parsed_with_fallbacks(self):
        gpu = {
            "lora_enabled": "lora_aaa, lora_bbb,lora_aaa,not a valid id",
            "lora_scales": '{"lora_aaa": 1.5, "lora_bbb": 9, "lora_ccc": NaN}',
            "skills_enabled": "skill_a, skill_b, skill_a",
        }
        base = models.build_models(self._values(**gpu))["base"]
        self.assertEqual(base["lora_enabled"], ["lora_aaa", "lora_bbb"])
        self.assertEqual(base["lora_scales"],
                         {"lora_aaa": 1.5, "lora_bbb": 1.0, "lora_ccc": 1.0})
        self.assertIn("lora_bbb", base["lora_scale_issues"])
        self.assertIn("lora_ccc", base["lora_scale_issues"])
        self.assertTrue(any("非法 ID" in w for w in base["lora_scale_warnings"]))
        self.assertEqual(base["skills_enabled"], ["skill_a", "skill_b"])

    def test_custom_role_reads_own_section_not_gpu(self):
        values = self._values(lora_enabled="lora_base")
        values["coder"] = {"lora_enabled": "lora_coder,lora_other",
                           "lora_scales": '{"lora_coder": 0.25}',
                           "skills_enabled": "skill_c"}
        cards = models.build_models(values)
        self.assertEqual(cards["base"]["lora_enabled"], ["lora_base"])
        self.assertEqual(cards["coder"]["lora_enabled"], ["lora_coder", "lora_other"])
        self.assertEqual(cards["coder"]["lora_scales"]["lora_coder"], 0.25)
        self.assertEqual(cards["coder"]["skills_enabled"], ["skill_c"])

    def test_corrupt_values_never_crash_build_models(self):
        base = models.build_models(self._values(
            lora_enabled="{broken", lora_scales="[1,2]", skills_enabled="a b,c"))["base"]
        self.assertEqual(base["lora_enabled"], [])
        self.assertEqual(base["lora_scales"], {})
        self.assertEqual(base["skills_enabled"], ["c"])
        self.assertTrue(base["lora_scale_warnings"])
        # cfg_get 拿到非字符串（测试手工构造）也不能崩
        weird = models.build_models(self._values(
            lora_enabled=["lora_x", None, 3], lora_scales={"lora_x": "abc"}))["base"]
        self.assertEqual(weird["lora_enabled"], ["lora_x", "3"])
        self.assertEqual(weird["lora_scales"], {"lora_x": 1.0})
        self.assertIn("lora_x", weird["lora_scale_issues"])

    def test_card_settings_carries_resource_fields(self):
        values = self._values(
            lora_enabled="lora_aaa,lora_bbb",
            lora_scales='{"lora_aaa": 1.25, "lora_bbb": 2}',
            skills_enabled="skill_a",
        )
        settings = models.card_settings(values, "base")
        self.assertEqual(settings["lora_enabled"], ["lora_aaa", "lora_bbb"])
        self.assertEqual(settings["lora_scales"], {"lora_aaa": 1.25, "lora_bbb": 2.0})
        self.assertEqual(settings["skills_enabled"], ["skill_a"])
        self.assertIn("lora_scale_issues", settings)
        self.assertIn("lora_scale_warnings", settings)
        self.assertIn("extra_args", settings)

    def test_card_settings_missing_role_is_empty(self):
        settings = models.card_settings(self._values(), "nope")
        self.assertEqual(settings["lora_enabled"], [])
        self.assertEqual(settings["lora_scales"], {})
        self.assertEqual(settings["skills_enabled"], [])


class ApplyTest(unittest.TestCase):
    class _Handler(ops.OpsMixin):
        def __init__(self):
            self.sent = None

        def _error(self, msg, code=400):
            self.sent = ("error", msg, code)
            return self.sent

        def _json(self, body, code=200):
            self.sent = ("json", body, code)
            return self.sent

    BASE_PAYLOAD = {
        "model": "base", "ngl": 10, "ctx": 4096, "threads": 8, "parallel": 1,
        "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False,
    }

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lora-apply-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.data = self.tmp / "data"
        self._env = mock.patch.dict(os.environ, {"LLAMA_PANEL_DATA": str(self.data)})
        self._env.start()
        self.addCleanup(self._env.stop)
        lora_store.set_data_dir(None)
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))
        src1 = self.tmp / "a.gguf"
        src1.write_bytes(b"AAAA")
        src2 = self.tmp / "b.gguf"
        src2.write_bytes(b"BBBB")
        self.id1 = lora_store.import_paths([str(src1)])[0]["id"]
        self.id2 = lora_store.import_paths([str(src2)])[0]["id"]
        self.values = {"models": {"active": "base"}, "gpu": {}, "server": {"threads": "8"}}
        self.updates = []
        self.h = self._Handler()
        patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: self.values),
            mock.patch.object(ops, "all_roles",
                              lambda v: {"base": {"label": "Base", "switch": "base",
                                                  "file_key": "model", "alias_key": "alias"}}),
            mock.patch.object(ops, "build_models",
                              lambda v: {"base": {"path": str(self.model), "vision_ok": True}}),
            mock.patch.object(ops, "save_vision", lambda *a, **k: None),
            mock.patch.object(ops, "backup_conf", lambda: None),
            mock.patch.object(ops, "update_conf", lambda upd: self.updates.append(upd)),
            mock.patch.object(ops, "pool_cfg", lambda v: {"enabled": False}),
            mock.patch.object(ops.JOB, "snapshot", lambda: {"running": False}),
            mock.patch.object(ops.JOB, "start", lambda *a, **k: True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _apply(self, **extra):
        payload = dict(self.BASE_PAYLOAD)
        payload.update(extra)
        return self.h._apply(payload)

    def test_writes_array_lora_enabled_with_default_scale(self):
        result = self._apply(lora_enabled=[self.id1, self.id2], extra_args="--foo")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 202)
        gpu = self.updates[0]["gpu"]
        self.assertEqual(gpu["lora_enabled"], self.id1 + "," + self.id2)
        self.assertEqual(json.loads(gpu["lora_scales"]),
                         {self.id1: 1.0, self.id2: 1.0})
        self.assertEqual(gpu["extra_args"], "--foo")
        self.assertNotIn("skills_enabled", gpu)

    def test_writes_comma_string_lora_enabled(self):
        result = self._apply(lora_enabled=f" {self.id1} , {self.id2} , {self.id1} ")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["lora_enabled"], self.id1 + "," + self.id2)

    def test_new_check_adds_default_while_keeping_unselected_scales(self):
        self.values["gpu"] = {"lora_enabled": "", "lora_scales": json.dumps({self.id2: 0.5})}
        result = self._apply(lora_enabled=[self.id1])
        self.assertEqual(result[0], "json", result)
        gpu = self.updates[0]["gpu"]
        self.assertEqual(gpu["lora_enabled"], self.id1)
        self.assertEqual(json.loads(gpu["lora_scales"]), {self.id1: 1.0, self.id2: 0.5})

    def test_uncheck_keeps_scale_map_and_does_not_rewrite_it(self):
        self.values["gpu"] = {"lora_enabled": self.id1 + "," + self.id2,
                              "lora_scales": json.dumps({self.id1: 1.5, self.id2: 0.5})}
        result = self._apply(lora_enabled=[self.id2])
        self.assertEqual(result[0], "json", result)
        gpu = self.updates[0]["gpu"]
        self.assertEqual(gpu["lora_enabled"], self.id2)
        self.assertNotIn("lora_scales", gpu)
        # 未勾选的 id1 的缩放仍保存在配置里（未被删除）
        self.assertEqual(self.values["gpu"]["lora_scales"],
                         json.dumps({self.id1: 1.5, self.id2: 0.5}))

    def test_payload_lora_scales_validated_and_merged(self):
        self.values["gpu"] = {"lora_scales": json.dumps({self.id2: 0.5})}
        result = self._apply(lora_enabled=[self.id1], lora_scales={self.id1: "1.236"})
        self.assertEqual(result[0], "json", result)
        gpu = self.updates[0]["gpu"]
        self.assertEqual(json.loads(gpu["lora_scales"]),
                         {self.id1: 1.24, self.id2: 0.5})
        for bad in ({"x": 1}, {self.id1: 3}, {self.id1: "nan"}):
            result = self._apply(lora_scales=bad)
            self.assertEqual(result[0], "error", (bad, result))
        self.assertEqual(len(self.updates), 1)

    def test_unknown_or_malformed_lora_id_is_rejected(self):
        for bad in (["lora_ffffffffffffffff"], ["not a valid id"], "lora_ffffffffffffffff"):
            result = self._apply(lora_enabled=bad)
            self.assertEqual(result[0], "error", (bad, result))
        self.assertEqual(self.updates, [])

    def test_without_resource_keys_conf_is_untouched(self):
        result = self._apply()
        self.assertEqual(result[0], "json", result)
        gpu = self.updates[0]["gpu"]
        for key in ("lora_enabled", "lora_scales", "skills_enabled"):
            self.assertNotIn(key, gpu)

    def test_skills_csv_and_array_are_saved(self):
        with mock.patch.object(card_loraconf, "_skill_store_ids", return_value=None):
            result = self._apply(skills_enabled="skill_a, skill_b,skill_a")
            self.assertEqual(result[0], "json", result)
            self.assertEqual(self.updates[0]["gpu"]["skills_enabled"], "skill_a,skill_b")
            result = self._apply(skills_enabled=["skill_c", "skill_d"])
            self.assertEqual(result[0], "json", result)
            self.assertEqual(self.updates[1]["gpu"]["skills_enabled"], "skill_c,skill_d")
        self.assertNotIn("lora_enabled", self.updates[0]["gpu"])

    def test_skills_syntax_checked_when_store_missing(self):
        with mock.patch.object(card_loraconf, "_skill_store_ids", return_value=None):
            result = self._apply(skills_enabled="bad id!,ok-id")
        self.assertEqual(result[0], "error", result)
        self.assertEqual(self.updates, [])

    def test_skills_validated_against_skill_store_when_present(self):
        fake = types.ModuleType("core.skill_store")
        fake.list_items = lambda *a, **k: [{"id": "skill_known"}, {"id": "builtin_a"}]
        with mock.patch.dict(sys.modules, {"core.skill_store": fake}), \
                mock.patch.object(core, "skill_store", fake, create=True):
            ok = self._apply(skills_enabled=["skill_known", "builtin_a"])
            self.assertEqual(ok[0], "json", ok)
            bad = self._apply(skills_enabled="skill_unknown")
            self.assertEqual(bad[0], "error", bad)
            self.assertIn("未知技能", bad[1])
        self.assertEqual(len(self.updates), 1)

    def test_skills_store_failure_falls_back_to_syntax(self):
        fake = types.ModuleType("core.skill_store")

        def boom(*a, **k):
            raise RuntimeError("store broken")

        fake.list_items = boom
        with mock.patch.dict(sys.modules, {"core.skill_store": fake}), \
                mock.patch.object(core, "skill_store", fake, create=True):
            result = self._apply(skills_enabled="skill_any")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(self.updates[0]["gpu"]["skills_enabled"], "skill_any")


if __name__ == "__main__":
    unittest.main()
