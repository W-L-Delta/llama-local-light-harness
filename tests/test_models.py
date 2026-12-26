# -*- coding: utf-8 -*-
"""模型命名/槽位/扫描的单元测试。"""
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build, kv_u32  # noqa: E402
import modelcards  # noqa: E402
import models  # noqa: E402
import modelsidecar  # noqa: E402
from api import post_models  # noqa: E402
from models import (all_roles, base_family_of, family_of, mmproj_matches,
                    model_base_name, split_of, strip_quant, strip_split)  # noqa: E402


class NamingTest(unittest.TestCase):
    def test_family(self):
        self.assertEqual(family_of("DeepSeek-R1-Qwen-7B.gguf"), "deepseek")
        self.assertEqual(family_of("Qwen3.5-9B.gguf"), "qwen")
        self.assertEqual(family_of("llama-3-8b.gguf"), "other")

    def test_base_family_prefers_later_name(self):
        self.assertEqual(base_family_of("DeepSeek-V4-Pro-Qwen3.5-9B.gguf"), "qwen")
        self.assertEqual(base_family_of("Qwen-DeepSeek-Distill.gguf"), "deepseek")

    def test_strip_quant(self):
        self.assertEqual(strip_quant("Qwen3.5-9B-Q4_K_M"), "Qwen3.5-9B")
        self.assertEqual(model_base_name("Qwen3.5-9B-Q4_K_M.gguf"), "Qwen3.5-9B")

    def test_mmproj_matches(self):
        self.assertTrue(mmproj_matches("Qwen3.5-9B-Q4_K_M.gguf", "Qwen3.5-9B-mmproj-F16.gguf"))
        self.assertTrue(mmproj_matches("Qwen3.5-9B-Q4_K_M.gguf", "Qwen3.5-9B-UD-mmproj.gguf"))
        self.assertFalse(mmproj_matches("Qwen3.5-9B-Q4_K_M.gguf",
                                        "DeepSeek-V4-Pro-Qwen3.5-9B-mmproj.gguf"))


class SplitGgufTest(unittest.TestCase):
    """分片 GGUF：只认第一片，名字/尺寸/投影匹配都要按整组看。"""

    def test_split_naming(self):
        shard1 = "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
        shard2 = "Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf"
        self.assertEqual(split_of(shard1), (1, 2))
        self.assertEqual(split_of(shard2), (2, 2))
        self.assertIsNone(split_of("Qwen3.5-9B-Q4_K_M.gguf"))
        self.assertEqual(strip_split(shard1), "Qwen4-35B-A3B-UD-Q4_K_M")
        self.assertEqual(model_base_name(shard1), "Qwen4-35B-A3B-UD")
        self.assertEqual(model_base_name(shard2), "Qwen4-35B-A3B-UD")

    def test_mmproj_matching_with_split_and_generic(self):
        shard1 = "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
        # 通用投影名（Unsloth 的 mmproj-F16.gguf）没有模型信息：显式选中就认
        self.assertTrue(mmproj_matches(shard1, "mmproj-F16.gguf"))
        self.assertTrue(mmproj_matches(shard1, "mmproj-BF16.gguf"))
        # 带模型名的投影仍旧按名字匹配（跨模型的仍拒绝）
        self.assertTrue(mmproj_matches(shard1, "Qwen4-35B-A3B-UD-mmproj-F16.gguf"))
        self.assertFalse(mmproj_matches(shard1, "Qwen3.5-9B-mmproj-F16.gguf"))


class SplitScanTest(unittest.TestCase):
    """扫描页/模型卡：分片只展示第一片，尺寸按整组求和。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-split-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self.shard1 = self.models_dir / "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
        self.shard2 = self.models_dir / "Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf"
        self.mm = self.models_dir / "mmproj-F16.gguf"
        self.shard1.write_bytes(b"x" * 100)
        self.shard2.write_bytes(b"x" * 50)
        self.mm.write_bytes(b"x" * 10)
        self._saved = {name: getattr(modelsidecar, name) for name in
                       ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE")}
        self._saved_root = modelcards.ROOT
        modelcards.ROOT = self.dir
        for name in ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE"):
            setattr(modelsidecar, name, self.dir / f"{name.lower()}.json")
        self.addCleanup(self._restore)

    def _restore(self):
        modelcards.ROOT = self._saved_root
        for name, value in self._saved.items():
            setattr(modelsidecar, name, value)

    def test_scan_marks_split_parts(self):
        values = {"model": {"model": str(self.shard1)}, "gpu": {"mmproj": str(self.mm)}}
        scan = modelcards.scan_models(values)
        by_name = {f["name"]: f for f in scan["files"]}
        self.assertTrue(by_name[self.shard1.name]["split_primary"])
        self.assertEqual(by_name[self.shard1.name]["split_total"], 2)
        self.assertFalse(by_name[self.shard2.name]["split_primary"])
        self.assertEqual(by_name[self.shard2.name]["split_no"], 2)
        # 第一片的尺寸按整组求和
        self.assertEqual(by_name[self.shard1.name]["size"], 150)

    def test_build_models_size_sums_shards(self):
        values = {"model": {"model": str(self.shard1)}, "gpu": {"mmproj": str(self.mm)}}
        info = models.build_models(values)["base"]
        self.assertEqual(info["size"], 150)
        self.assertTrue(info["vision_ok"], info["vision_reason"])


class SplitRouteGuardTest(unittest.TestCase):
    """新建模型卡时，第 2..N 片必须被拒绝（llama.cpp 只认第一片）。"""

    def test_second_shard_rejected(self):
        import os as _os
        import re
        from api import post_models

        d = Path(tempfile.mkdtemp(prefix="panel-split-route-"))
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        shard2 = d / "Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf"
        shard2.write_bytes(b"x")

        class H:
            def _error(self, msg, code):
                return code, msg

        class A:
            ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
            RESERVED_SECTIONS = set()
            os = _os
            as_int = staticmethod(models.as_int)
            parse_conf = staticmethod(lambda: {})
            all_roles = staticmethod(lambda values: {})
            resolve_path = staticmethod(lambda rel: Path(rel))
            split_of = staticmethod(models.split_of)

        code, body = post_models.post_7_models_new(
            H(), "/api/models/new", {"key": "qwen4b", "file": str(shard2)}, A)
        self.assertEqual(code, 400)
        self.assertIn("第 2/2 片", body)


class MmprojDimensionTest(unittest.TestCase):
    """通用命名投影靠 GGUF 里的 projection_dim == embedding_length 判断兼容。"""

    def test_dim_ok_helper(self):
        self.assertTrue(models.mmproj_dim_ok({"embd": 2048}, {"proj_dim": 2048}))
        self.assertFalse(models.mmproj_dim_ok({"embd": 2048}, {"proj_dim": 4096}))
        self.assertIsNone(models.mmproj_dim_ok({}, {"proj_dim": 4096}))
        self.assertIsNone(models.mmproj_dim_ok({"embd": 2048}, {}))

    def test_build_models_warns_dim_mismatch(self):
        with mock.patch.object(modelcards, "gguf_meta",
                               side_effect=lambda p: ({"embd": 2048} if p.endswith("model.gguf")
                                                      else {"proj_dim": 4096})):
            d = Path(tempfile.mkdtemp(prefix="panel-dim-"))
            self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
            model = d / "model.gguf"
            mm = d / "mmproj-F16.gguf"
            model.write_bytes(b"x")
            mm.write_bytes(b"y")
            values = {"model": {"model": str(model)}, "gpu": {"mmproj": str(mm)}}
            info = models.build_models(values)["base"]
            # 校验不通过只警告，不再禁用/阻止使用
            self.assertTrue(info["vision_ok"])
            self.assertIn("维度", info["vision_reason"])
            self.assertIn("仍可使用", info["vision_reason"])

    def test_build_models_accepts_dim_match(self):
        with mock.patch.object(modelcards, "gguf_meta",
                               side_effect=lambda p: ({"embd": 2048} if p.endswith("model.gguf")
                                                      else {"proj_dim": 2048})):
            d = Path(tempfile.mkdtemp(prefix="panel-dim2-"))
            self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
            model = d / "model.gguf"
            mm = d / "mmproj-F16.gguf"
            model.write_bytes(b"x")
            mm.write_bytes(b"y")
            values = {"model": {"model": str(model)}, "gpu": {"mmproj": str(mm)}}
            info = models.build_models(values)["base"]
            self.assertTrue(info["vision_ok"], info["vision_reason"])
            self.assertIn("维度匹配", info["vision_reason"])


class AutoMmprojTest(unittest.TestCase):
    """手填绝对路径建的卡：扫描可以额外指定目录，投影身份能区分通用/具名。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-amm-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.model = self.dir / "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
        self.mm = self.dir / "mmproj-F16.gguf"
        self.model.write_bytes(b"x")
        self.mm.write_bytes(b"y")

    def test_mmproj_identity(self):
        self.assertEqual(models.mmproj_identity("mmproj-F16.gguf"), "")
        self.assertEqual(models.mmproj_identity("Qwen3.6-35B-A3B-mmproj-F16.gguf"),
                         "qwen3635ba3b")

    def test_scan_extra_dirs_includes_projector(self):
        values = {"model": {"model": str(self.model)}}
        scan = modelcards.scan_models(values, extra_dirs=[str(self.dir)])
        names = {f["name"]: f for f in scan["files"]}
        self.assertIn(self.mm.name, names)
        self.assertTrue(names[self.mm.name]["mmproj"])


class MtpCardTest(unittest.TestCase):
    """模型卡的 MTP 开关：build_models 要读出开关/草稿文件/大小，扫描页要标记 mtp 文件。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-mtp-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self.model = self.models_dir / "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
        self.mtp = self.models_dir / "mtp-Qwen4-35B-A3B-Q4_K_M.gguf"
        self.dspark = self.models_dir / "Qwen3.5-0.8B-DSpark.gguf"
        self.model.write_bytes(b"x" * 100)
        self.mtp.write_bytes(b"y" * 40)
        self.dspark.write_bytes(build([], [kv_u32("dflash.block_size", 5)]))
        self._saved = {name: getattr(modelsidecar, name) for name in
                       ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE")}
        self._saved_root = modelcards.ROOT
        modelcards.ROOT = self.dir
        for name in ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE"):
            setattr(modelsidecar, name, self.dir / f"{name.lower()}.json")
        self.addCleanup(self._restore)

    def _restore(self):
        modelcards.ROOT = self._saved_root
        for name, value in self._saved.items():
            setattr(modelsidecar, name, value)

    def test_build_models_reads_mtp(self):
        values = {"model": {"model": str(self.model)},
                  "gpu": {"mtp": "true", "mtp_model": str(self.mtp),
                          "extra_args": "--load-mode mmap --lazy-mode on"}}
        info = models.build_models(values)["base"]
        self.assertTrue(info["mtp"])
        self.assertTrue(info["mtp_ok"])
        self.assertEqual(info["mtp_size"], 40)
        self.assertEqual(info["extra_args"], "--load-mode mmap --lazy-mode on")

    def test_missing_mtp_file_turns_it_off(self):
        values = {"model": {"model": str(self.model)},
                  "gpu": {"mtp": "true", "mtp_model": str(self.dir / "nope.gguf")}}
        info = models.build_models(values)["base"]
        self.assertFalse(info["mtp"])
        self.assertFalse(info["mtp_ok"])

    def test_scan_marks_mtp_file(self):
        values = {"model": {"model": str(self.model)},
                  "gpu": {"mtp_model": str(self.mtp)}}
        scan = modelcards.scan_models(values)
        by_name = {f["name"]: f for f in scan["files"]}
        self.assertTrue(by_name[self.mtp.name]["mtp"])
        self.assertFalse(by_name[self.mtp.name]["dspark"])
        self.assertFalse(by_name[self.model.name]["mtp"])

    def test_scan_marks_dspark_file(self):
        values = {"model": {"model": str(self.model)},
                  "gpu": {"mtp_model": str(self.dspark)}}
        scan = modelcards.scan_models(values)
        by_name = {f["name"]: f for f in scan["files"]}
        self.assertTrue(by_name[self.dspark.name]["mtp"])
        self.assertTrue(by_name[self.dspark.name]["dspark"])
        self.assertFalse(by_name[self.model.name]["dspark"])

    def test_build_models_reads_dspark_type_and_block(self):
        values = {"model": {"model": str(self.model)},
                  "gpu": {"draft_type": "dspark", "mtp": "true",
                          "mtp_model": str(self.dspark)}}
        info = models.build_models(values)["base"]
        self.assertEqual(info["draft_type"], "dspark")
        self.assertTrue(info["mtp"])
        self.assertTrue(info["mtp_ok"])
        self.assertEqual(info["draft_block_size"], 5)
        self.assertEqual(info["draft_n_max"], "5")
        self.assertEqual(info["mtp_size"], self.dspark.stat().st_size)

    def test_build_models_mtp_defaults_to_type_mtp(self):
        values = {"model": {"model": str(self.model)}, "gpu": {}}
        info = models.build_models(values)["base"]
        self.assertEqual(info["draft_type"], "mtp")
        self.assertEqual(info["draft_block_size"], 0)
        self.assertEqual(info["draft_n_max"], "2")


class RolesTest(unittest.TestCase):
    def test_builtin_and_custom(self):
        values = {
            "model": {"model": "models/base.gguf", "mycard": "models/mine.gguf"},
            "server": {"alias": "base-alias", "alias_mycard": "My Card"},
        }
        roles = all_roles(values)
        self.assertIn("base", roles)
        self.assertIn("mycard", roles)
        self.assertTrue(roles["base"]["builtin"])
        self.assertFalse(roles["mycard"]["builtin"])
        self.assertEqual(roles["mycard"]["label"], "My Card")

    def test_reserved_and_bad_keys_ignored(self):
        values = {"model": {"model": "models/base.gguf", "tools": "x.gguf", "BAD!": "y.gguf"}}
        roles = all_roles(values)
        self.assertEqual(set(roles), {"base"})



if __name__ == "__main__":
    unittest.main()
