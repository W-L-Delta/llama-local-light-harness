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
        self.model.write_bytes(b"x" * 100)
        self.mtp.write_bytes(b"y" * 40)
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
        self.assertFalse(by_name[self.model.name]["mtp"])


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


class ScanMmprojOwnershipTest(unittest.TestCase):
    """扫描页的「已配置 → 哪张卡」必须和 build_models 里模型卡的 mmproj 完全一致。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-scan-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self.base = self.models_dir / "Qwen3.5-9B-Q4_K_M.gguf"
        self.base_mm = self.models_dir / "Qwen3.5-9B-mmproj-F16.gguf"
        self.custom = self.models_dir / "My-Model-Q4_K_M.gguf"
        self.custom_mm = self.models_dir / "My-Model-mmproj-F16.gguf"
        for path in (self.base, self.base_mm, self.custom, self.custom_mm):
            path.write_bytes(b"GGUF")
        # 拆分后 ROOT 在 modelcards、sidecar 文件常量在 modelsidecar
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

    def _scan_file(self, scan, path):
        target = str(path.resolve()).lower()
        for item in scan["files"]:
            if str((modelcards.ROOT / item["rel"]).resolve()).lower() == target:
                return item
        self.fail(f"{path} 不在扫描结果里")

    def test_base_uses_gpu_section_like_model_card(self):
        values = {
            "model": {"model": str(self.base), "mycard": str(self.custom)},
            "server": {"alias": "x", "alias_mycard": "My Card"},
            "gpu": {"mmproj": str(self.base_mm)},
        }
        build = models.build_models(values)
        self.assertEqual(build["base"]["mmproj"], str(self.base_mm))
        self.assertEqual(build["mycard"]["mmproj"], "")
        scan = models.scan_models(values)
        self.assertEqual(self._scan_file(scan, self.base_mm)["configured_as"], "base:mmproj")
        self.assertEqual(self._scan_file(scan, self.base)["configured_as"], "base")
        # 未配置投影的自建卡不能被 [gpu] 的投影「顺带领养」
        label = self._scan_file(scan, self.base_mm)["role_label"]
        self.assertTrue(label, "base 槽位应显示名字（从配置的文件名推导）")
        self.assertNotEqual(label, "Qwen3.5 9B", "默认名不许再写死")

    def test_legacy_model_mmproj_stays_with_base(self):
        values = {
            "model": {"model": str(self.base), "mycard": str(self.custom),
                      "mmproj": str(self.base_mm)},
            "server": {"alias": "x", "alias_mycard": "My Card"},
        }
        build = models.build_models(values)
        self.assertEqual(build["base"]["mmproj"], str(self.base_mm))
        self.assertEqual(build["mycard"]["mmproj"], "")
        scan = models.scan_models(values)
        self.assertEqual(self._scan_file(scan, self.base_mm)["configured_as"], "base:mmproj")

    def test_custom_card_own_mmproj_is_attributed(self):
        values = {
            "model": {"model": str(self.base), "mycard": str(self.custom)},
            "server": {"alias": "x", "alias_mycard": "My Card"},
            "gpu": {"mmproj": str(self.base_mm)},
            "mycard": {"mmproj": str(self.custom_mm)},
        }
        build = models.build_models(values)
        self.assertEqual(build["mycard"]["mmproj"], str(self.custom_mm))
        self.assertTrue(build["mycard"]["vision_ok"], build["mycard"]["vision_reason"])
        scan = models.scan_models(values)
        self.assertEqual(self._scan_file(scan, self.custom_mm)["configured_as"], "mycard:mmproj")


class BaseFallbackInheritanceTest(unittest.TestCase):
    """B-01：只有 base 卡回落 [model] mmproj / [model] think_max_tok；自建卡只读卡段。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-inherit-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self.base = self.models_dir / "Qwen3.5-9B-Q4_K_M.gguf"
        self.custom = self.models_dir / "My-Model-Q4_K_M.gguf"
        self.base_mm = self.models_dir / "Qwen3.5-9B-mmproj-F16.gguf"
        for path in (self.base, self.custom, self.base_mm):
            path.write_bytes(b"GGUF")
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

    def _build(self, **sections):
        values = {"model": {"model": str(self.base), "mycard": str(self.custom)},
                  "server": {"alias": "x", "alias_mycard": "My Card"}}
        values.update(sections)
        return models.build_models(values)

    def test_legacy_model_think_max_tok_falls_back_to_base_only(self):
        build = self._build(model={"model": str(self.base), "mycard": str(self.custom),
                                   "mmproj": str(self.base_mm), "think_max_tok": "123"})
        self.assertEqual(build["base"]["think_max_tok"], 123)
        self.assertEqual(build["mycard"]["think_max_tok"], 0)

    def test_card_think_max_tok_wins_over_legacy_model(self):
        build = self._build(
            model={"model": str(self.base), "mycard": str(self.custom),
                   "think_max_tok": "123"},
            gpu={"think_max_tok": "0"},
            mycard={"think_max_tok": "77"})
        # 卡段显式 0 不被 [model] 旧值覆盖；自建卡只认自己的卡段
        self.assertEqual(build["base"]["think_max_tok"], 0)
        self.assertEqual(build["mycard"]["think_max_tok"], 77)

    def test_legacy_model_mmproj_is_not_used_when_vision_enabled(self):
        # [vision] enabled=true + 自建卡没有自己的投影：不得用 base 的 [model] mmproj
        build = self._build(
            model={"model": str(self.base), "mycard": str(self.custom),
                   "mmproj": str(self.base_mm)},
            vision={"enabled": "true"})
        self.assertTrue(build["base"]["vision_ok"], build["base"]["vision_reason"])
        self.assertTrue(build["base"]["vision"])
        self.assertEqual(build["mycard"]["mmproj"], "")
        self.assertFalse(build["mycard"]["vision_ok"])
        self.assertFalse(build["mycard"]["vision"])

    def test_mmproj_directory_is_not_treated_as_a_projector(self):
        # B-08：build_models 用 is_file；同名目录不能算「存在投影」
        mm_dir = self.models_dir / "Qwen3.5-9B-mmproj-dir.gguf"
        mm_dir.mkdir()
        build = self._build(gpu={"mmproj": str(mm_dir)})
        self.assertFalse(build["base"]["vision_ok"])
        self.assertIn("投影文件不存在", build["base"]["vision_reason"])


class _RouteH:
    """最小 HTTP handler 替身：返回 (kind, body[, code])。"""

    def _error(self, msg, code=400):
        return "error", msg, code

    def _json(self, body, code=200):
        return "json", body, code


class MmprojValidationApiTest(unittest.TestCase):
    """B-08：/api/models/new 与 /api/model-auto-mmproj 共用同一套投影校验。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mmproj-validate-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "Qwen4-35B-A3B-UD-Q4_K_M.gguf"
        self.model.write_bytes(b"x")
        self.mm = self.tmp / "Qwen4-35B-A3B-UD-mmproj-F16.gguf"
        self.mm.write_bytes(b"y")
        self.updates, self.logs = [], []
        self.h = _RouteH()

    def _A(self, model_meta=None, mm_meta=None):
        model_meta = {"embd": 4096} if model_meta is None else model_meta
        mm_meta = {"proj_dim": 4096} if mm_meta is None else mm_meta
        tmp = self.tmp

        def gguf(path):
            if Path(path).name == self.mm.name:
                return dict(mm_meta)
            return dict(model_meta)

        class A:
            ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
            RESERVED_SECTIONS = set()
            TRUST_LEVELS = ("conservative", "standard", "lenient", "custom")
            TRUST_ASK_MODES = ("always", "kind", "risk", "never")
            os = os
            ROOT = tmp
            as_int = staticmethod(models.as_int)
            parse_conf = staticmethod(lambda: {})
            all_roles = staticmethod(lambda values: {"base": {}})
            resolve_path = staticmethod(lambda rel: Path(rel))
            split_of = staticmethod(models.split_of)
            trust_from_file = staticmethod(lambda rel: {"level": "standard"})
            backup_conf = staticmethod(lambda: None)
            update_conf = staticmethod(lambda upd: self.updates.append(upd))
            log = staticmethod(lambda msg: self.logs.append(msg))
            mmproj_matches = staticmethod(models.mmproj_matches)
            mmproj_dim_ok = staticmethod(models.mmproj_dim_ok)
            mmproj_identity = staticmethod(models.mmproj_identity)
            gguf_meta = staticmethod(gguf)
            build_models = staticmethod(lambda values: {"base": {"path": str(self.model)}})

        return A

    def _new(self, **over):
        payload = {"key": "qwen4", "label": "Qwen4", "file": str(self.model)}
        payload.update(over)
        return post_models.post_7_models_new(self.h, "/api/models/new", payload, self._A())

    def test_new_card_valid_mmproj_is_saved(self):
        out = self._new(mmproj=str(self.mm))
        self.assertEqual(out[0], "json", out)
        self.assertEqual(self.updates[-1]["qwen4"]["mmproj"], str(self.mm))

    def test_new_card_rejects_non_gguf_mmproj(self):
        bad = self.tmp / "mmproj-F16.bin"
        bad.write_bytes(b"y")
        out = self._new(mmproj=str(bad))
        self.assertEqual(out[0], "error", out)
        self.assertIn(".gguf", out[1])
        self.assertEqual(self.updates, [])

    def test_new_card_warns_name_mismatch(self):
        other = self.tmp / "Qwen3.5-9B-mmproj-F16.gguf"
        other.write_bytes(b"y")
        out = self._new(mmproj=str(other))
        self.assertEqual(out[0], "json", out)
        self.assertIn("不匹配", "；".join(out[1]["warnings"]))
        self.assertEqual(self.updates[-1]["qwen4"]["mmproj"], str(other))

    def test_new_card_warns_unreadable_gguf_metadata(self):
        payload = {"key": "qwen4", "file": str(self.model), "mmproj": str(self.mm)}
        out = post_models.post_7_models_new(
            self.h, "/api/models/new", payload, self._A(model_meta={}, mm_meta={}))
        self.assertEqual(out[0], "json", out)
        self.assertIn("GGUF", "；".join(out[1]["warnings"]))
        self.assertEqual(self.updates[-1]["qwen4"]["mmproj"], str(self.mm))

    def test_new_card_warns_dimension_mismatch(self):
        payload = {"key": "qwen4", "file": str(self.model), "mmproj": str(self.mm)}
        out = post_models.post_7_models_new(
            self.h, "/api/models/new", payload, self._A(mm_meta={"proj_dim": 2048}))
        self.assertEqual(out[0], "json", out)
        self.assertIn("投影维度与模型不匹配", "；".join(out[1]["warnings"]))
        self.assertEqual(self.updates[-1]["qwen4"]["mmproj"], str(self.mm))

    def test_new_card_rejects_directory_mmproj(self):
        mm_dir = self.tmp / "mmproj-dir.gguf"
        mm_dir.mkdir()
        out = self._new(mmproj=str(mm_dir))
        self.assertEqual(out[0], "error", out)
        self.assertIn("投影文件不存在", out[1])
        self.assertEqual(self.updates, [])

    # ---- 与 /api/model-auto-mmproj 同一口径 ----
    def _auto(self, **payload):
        return post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base", **payload}, self._A())

    def test_auto_mmproj_valid_manual_path(self):
        out = self._auto(path=str(self.mm))
        self.assertEqual(out[0], "json", out)
        self.assertTrue(out[1]["ok"])

    def test_auto_mmproj_warns_unreadable_metadata(self):
        out = post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base", "path": str(self.mm)},
            self._A(model_meta={}, mm_meta={}))
        self.assertEqual(out[0], "json", out)
        self.assertIn("GGUF", "；".join(out[1]["warnings"]))
        self.assertTrue(self.updates[-1]["gpu"]["mmproj"].endswith("mmproj-F16.gguf"))

    def test_auto_mmproj_warns_name_mismatch(self):
        other = self.tmp / "Qwen3.5-9B-mmproj-F16.gguf"
        other.write_bytes(b"y")
        out = self._auto(path=str(other))
        self.assertEqual(out[0], "json", out)
        self.assertIn("不匹配", "；".join(out[1]["warnings"]))
        self.assertTrue(self.updates[-1]["gpu"]["mmproj"].endswith("Qwen3.5-9B-mmproj-F16.gguf"))

    def test_auto_mmproj_keeps_unreadable_candidates_with_warning(self):
        # 自动配对同样只拦文件级错误；元数据读不出保留候选并给警告
        out = post_models.post_9_model_auto_mmproj(
            self.h, "/api/model-auto-mmproj", {"role": "base"},
            self._A(model_meta={}, mm_meta={}))
        self.assertEqual(out[0], "json", out)
        self.assertIn("GGUF", "；".join(out[1]["warnings"]))
        self.assertTrue(self.updates[-1]["gpu"]["mmproj"].endswith("mmproj-F16.gguf"))

    # ---- MoE 新卡默认与显式 CPU-MoE ----
    def test_new_card_defaults_moe_experts_to_ram(self):
        out = self._new()
        self.assertEqual(out[0], "json", out)
        self.assertNotIn("cpu_moe", self.updates[-1]["qwen4"])
        out = post_models.post_7_models_new(
            self.h, "/api/models/new",
            {"key": "qwen4b", "file": str(self.model)},
            self._A(model_meta={"embd": 4096, "experts": 8}))
        self.assertEqual(out[0], "json", out)
        self.assertEqual(self.updates[-1]["qwen4b"]["cpu_moe"], "true")
        self.assertEqual(self.updates[-1]["qwen4b"]["n_cpu_moe"], "0")

    def test_new_card_accepts_explicit_moe_layers(self):
        out = post_models.post_7_models_new(
            self.h, "/api/models/new",
            {"key": "qwen4b", "file": str(self.model), "n_cpu_moe": 4},
            self._A(model_meta={"embd": 4096, "experts": 8}))
        self.assertEqual(out[0], "json", out)
        self.assertEqual(self.updates[-1]["qwen4b"]["cpu_moe"], "false")
        self.assertEqual(self.updates[-1]["qwen4b"]["n_cpu_moe"], "4")

    def test_new_card_rejects_both_cpu_moe_flags(self):
        out = post_models.post_7_models_new(
            self.h, "/api/models/new",
            {"key": "qwen4b", "file": str(self.model),
             "cpu_moe": True, "n_cpu_moe": 4},
            self._A(model_meta={"embd": 4096, "experts": 8}))
        self.assertEqual(out[0], "error", out)
        self.assertIn("只能二选一", out[1])
        self.assertEqual(self.updates, [])


if __name__ == "__main__":
    unittest.main()
