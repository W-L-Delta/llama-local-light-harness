# -*- coding: utf-8 -*-
"""Engram 收尾（W3-08/09/12/13）。

覆盖：
- 卡详情四分量（主干 / Engram / MTP / 投影）与 bundle_size；
- trust 自动判定、推荐参数量按主干权重算，不把内置 Engram 表算进参数；
- 主模型与 Engram 表不同精度，替换分片后重新解析；
- 新建模型卡的 Engram / MTP 预填接口与前端守卫。
"""
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import console_en, render_card_source
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import console_en, render_card_source

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from _gguf import build, kv_str, kv_u32  # noqa: E402
import ctl  # noqa: E402
import modelcards  # noqa: E402
import models  # noqa: E402
import modelsidecar  # noqa: E402
from api import post_models  # noqa: E402
from core import gguf, tuning  # noqa: E402
from core.engram import ENGRAM_TENSOR  # noqa: E402
from core.recommend import params_b as estimate_params_b  # noqa: E402

F16 = 1
Q8_0 = 8
IQ4_NL = 20
ENGRAM_DIMS = [128, 64]
ENGRAM_BYTES = 128 * 64 // 32 * 18
Q8_BYTES = 128 * 64 // 32 * 34
MIB = 1024 * 1024


class EngramPartsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="engram-parts-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self._old_cache = dict(gguf._CACHE)
        gguf._CACHE.clear()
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
        gguf._CACHE.clear()
        gguf._CACHE.update(self._old_cache)

    def _pair(self, part2_pad=20_000):
        p1 = self.models_dir / "Qwen4-UD-Q4_K_M-00001-of-00002.gguf"
        p2 = self.models_dir / "Qwen4-UD-Q4_K_M-00002-of-00002.gguf"
        p1.write_bytes(build([("blk.0.attn_q.weight", [8, 8], F16)],
                             [kv_str("general.architecture", "qwen4exp")]) + b"\0" * 20_000)
        p2.write_bytes(build([(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)],
                             [kv_u32("split.no", 1), kv_u32("split.count", 2)])
                       + b"\0" * part2_pad)
        return p1, p2

    def _attachments(self, prefix="Qwen4-UD"):
        mtp = self.models_dir / f"mtp-{prefix}-Q4_K_M.gguf"
        mtp.write_bytes(build([("blk.0.attn_q.weight", [4, 4], F16)],
                              [kv_str("general.architecture", "qwen4exp")]) + b"\0" * 100)
        mm = self.models_dir / f"mmproj-{prefix}-F16.gguf"
        mm.write_bytes(build([], [kv_str("general.architecture", "clip")]) + b"\0" * 200)
        return mtp, mm

    def _info(self, p1, mtp, mm):
        values = {
            "model": {"model": str(p1)},
            "gpu": {
                "engram_mode": "ssd",
                "mtp": "true", "mtp_model": str(mtp),
                "mmproj": str(mm),
            },
        }
        return models.build_models(values)["base"]

    def test_card_has_four_parts_and_bundle_total(self):
        p1, _p2 = self._pair()
        mtp, mm = self._attachments()
        info = self._info(p1, mtp, mm)
        self.assertEqual(info["quant"], "Q4_K_M")
        self.assertEqual(info["engram_quant"], "IQ4_NL")
        self.assertEqual(info["engram_size"], ENGRAM_BYTES)
        self.assertEqual(info["weights_size"], info["size"] - info["engram_size"])
        self.assertEqual(info["mtp_size"], mtp.stat().st_size)
        self.assertEqual(info["mmproj_size"], mm.stat().st_size)
        self.assertEqual(
            info["bundle_size"],
            info["weights_size"] + info["engram_size"]
            + info["mtp_size"] + info["mmproj_size"],
        )
        # 内置表：主模型 size + 两个附件 = bundle_size
        self.assertEqual(info["bundle_size"], info["size"] + info["mtp_size"] + info["mmproj_size"])

    def test_replacing_table_precision_refreshes_without_cache_staleness(self):
        p1, p2 = self._pair()
        mtp, mm = self._attachments()
        first = self._info(p1, mtp, mm)
        self.assertEqual(first["engram_quant"], "IQ4_NL")

        # 换成 Q8_0 表；mtime 前进，模拟文件被替换后刷新卡
        p2.write_bytes(build([(ENGRAM_TENSOR, ENGRAM_DIMS, Q8_0)],
                             [kv_u32("split.no", 1), kv_u32("split.count", 2)])
                       + b"\0" * 20_000)
        st = p2.stat()
        os.utime(p2, (st.st_atime + 5, st.st_mtime + 5))
        second = self._info(p1, mtp, mm)
        self.assertEqual(second["engram_quant"], "Q8_0")
        self.assertEqual(second["engram_size"], Q8_BYTES)
        self.assertNotEqual(second["engram_quant"], second["quant"])


class TrustParamsTest(unittest.TestCase):
    def test_trust_suggestion_uses_weights_size(self):
        info = {"file": "Qwen4-Q4_K_M.gguf", "size": 100 * MIB,
                "weights_size": 60 * MIB, "family": "qwen", "path": ""}
        with mock.patch.object(ctl, "build_models", return_value={"base": info}), \
             mock.patch.object(ctl, "gguf_meta", return_value={"has_tools": True}), \
             mock.patch.object(ctl, "trust_judge", return_value={}) as judge:
            ctl.trust_suggestion({}, "base")
        self.assertEqual(judge.call_args[0][1], 60 * MIB)

    def test_trust_from_file_excludes_single_file_embedded_table(self):
        tmp = Path(tempfile.mkdtemp(prefix="trust-engram-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        path = tmp / "single.gguf"
        path.write_bytes(b"x" * 100)
        info = {"present": True, "embedded": True, "path": str(path), "size": 40}
        with mock.patch.object(ctl, "resolve_path", return_value=path), \
             mock.patch.object(ctl, "engram_info", return_value=info), \
             mock.patch.object(ctl, "gguf_meta", return_value={}), \
             mock.patch.object(ctl, "trust_judge", return_value={}) as judge:
            ctl.trust_from_file("single.gguf")
        self.assertEqual(judge.call_args[0][1], 60)


class TuningPartsTest(unittest.TestCase):
    def test_card_parts_fallbacks_and_sum(self):
        p = tuning.card_parts_mb({"size": 100 * MIB, "weights_size": 60 * MIB,
                                  "engram_size": 20 * MIB, "mtp_size": 10 * MIB,
                                  "mmproj_size": 5 * MIB})
        self.assertEqual(p["backbone_mb"], 60)
        self.assertEqual(p["total_mb"], 95)
        old = tuning.card_parts_mb({"size": 100 * MIB})
        self.assertEqual(old["backbone_mb"], 100)
        self.assertEqual(old["total_mb"], 100)

    def _ref(self, mode="ssd"):
        info = {"path": "", "label": "Qwen4", "quant": "Q4_K_M", "ngl": 40,
                "ctx": 8192, "ctk": "q8_0", "ctv": "q8_0", "vision_ok": False,
                "size": 1000 * MIB, "weights_size": 600 * MIB,
                "engram_size": 200 * MIB, "engram_present": True,
                "engram_mode": mode, "mtp_size": 50 * MIB, "mmproj_size": 25 * MIB}
        hw = {"gpu_name": "RTX", "vram_total_mb": 24576, "vram_used_mb": 0,
              "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
              "vram_free_mb": 24000, "ram_total_gb": 64, "ram_used_gb": 8,
              "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100}
        meta = {"layers": 40, "heads": 32, "heads_kv": 8, "embd": 4096,
                "experts": 0, "experts_used": 0, "ctx_train": 0}
        cur = {"parallel": 1, "flash_attn": True, "vision": False,
               "web": False, "extra_args": ""}
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "gguf_meta", return_value=meta), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.tuning_reference("base")

    def test_tuning_reference_has_parts_without_mixing_engram(self):
        ref = self._ref()
        f = ref["facts"]
        self.assertEqual(f["backbone_mb"], 600)
        self.assertEqual(f["engram_mb"], 200)
        self.assertEqual(f["mtp_size_mb"], 50)
        self.assertEqual(f["mmproj_size_mb"], 25)
        self.assertEqual(f["bundle_mb"], 875)
        self.assertEqual(f["weights_mb"], 600)

    def test_recommend_params_use_backbone_weights(self):
        info = {"path": "", "label": "Qwen4", "file": "q.gguf", "quant": "Q4_K_M",
                "ngl": 40, "ctx": 8192, "ctk": "q8_0", "ctv": "q8_0",
                "vision_ok": False, "max_tokens": 4096, "sampling": {},
                "size": 1000 * MIB, "weights_size": 600 * MIB,
                "engram_size": 200 * MIB, "engram_present": True,
                "engram_mode": "ssd", "mtp_size": 50 * MIB,
                "mmproj_size": 25 * MIB, "mtp": False, "mmproj": ""}
        hw = {"gpu_name": "RTX", "vram_total_mb": 24576, "vram_used_mb": 0,
              "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
              "vram_free_mb": 24000, "ram_total_gb": 64, "ram_used_gb": 8,
              "ram_channels": 2, "ram_bw_gbs": 80.0, "cpu_threads": 16, "disk_free_gb": 100}
        meta = {"layers": 40, "experts": 0, "experts_used": 0, "ctx_train": 0}
        cur = {"parallel": 1, "flash_attn": True, "vision": False,
               "web": False, "extra_args": ""}
        answers = {"purposes": ["chat"], "quality": 60, "ctx_per": 8192,
                   "sessions": 1, "offload": True, "vision": False, "web": False}
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value={"base": {}}), \
             mock.patch.object(tuning, "build_models", return_value={"base": info}), \
             mock.patch.object(tuning, "gguf_meta", return_value=meta), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=hw), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            rec = tuning.recommend_card({"model": "base", "answers": answers})
        self.assertEqual(rec["parts"]["backbone_mb"], 600)
        self.assertEqual(rec["parts"]["engram_mb"], 200)
        self.assertEqual(rec["estimate"]["params_b"],
                         round(estimate_params_b(600, "Q4_K_M"), 1))


class NewCardEngramMtpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="engram-newcard-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.main = self.tmp / "Qwen4-UD-Q4_K_M-00001-of-00002.gguf"
        self.main.write_bytes(build([("blk.0.attn_q.weight", [8, 8], F16)],
                                    [kv_str("general.architecture", "qwen4exp")]))
        self.main2 = self.tmp / "Qwen4-UD-Q4_K_M-00002-of-00002.gguf"
        self.main2.write_bytes(build([(ENGRAM_TENSOR, ENGRAM_DIMS, IQ4_NL)]))
        self.table = self.tmp / "engram-Qwen4-Q8_0.gguf"
        self.table.write_bytes(build([(ENGRAM_TENSOR, ENGRAM_DIMS, Q8_0)],
                                     [kv_str("general.architecture", "qwen4exp")]))
        self.mtp = self.tmp / "mtp-Qwen4-Q4_K_M.gguf"
        self.mtp.write_bytes(b"draft")
        self.updates = []
        self.h = _H()

    def _A(self):
        updates = self.updates
        tmp = self.tmp

        def resolve(rel):
            p = Path(str(rel))
            return p if p.is_absolute() else tmp / p

        class A:
            ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
            RESERVED_SECTIONS = set()
            TRUST_LEVELS = ("conservative", "standard", "lenient", "custom")
            TRUST_ASK_MODES = ("always", "kind", "risk", "never")
            os = os
            as_int = staticmethod(models.as_int)
            parse_conf = staticmethod(lambda: {})
            all_roles = staticmethod(lambda values: {})
            resolve_path = staticmethod(resolve)
            split_of = staticmethod(models.split_of)
            gguf_meta = staticmethod(lambda p: gguf.gguf_meta(str(p)))
            re = re
            trust_from_file = staticmethod(lambda rel: {"level": "standard"})
            backup_conf = staticmethod(lambda: None)
            update_conf = staticmethod(lambda upd: updates.append(upd))
            log = staticmethod(lambda msg: None)

        return A

    def test_new_card_saves_discovered_engram_and_mtp(self):
        payload = {"key": "qwen4", "label": "Qwen4", "file": str(self.main),
                   "engram": str(self.table), "mtp": str(self.mtp), "mtp_on": True}
        code, body = post_models.post_7_models_new(self.h, "/api/models/new", payload, self._A())
        self.assertEqual(code, 200, body)
        self.assertTrue(body["ok"])
        upd = self.updates[-1]
        self.assertEqual(upd["model"]["qwen4"], str(self.main))
        self.assertEqual(upd["qwen4"]["engram_path"], str(self.table))
        # B-07：建卡没单独选位置时默认 SSD 分页，建完就能生效（空 mode 只表示禁用）
        self.assertEqual(upd["qwen4"]["engram_mode"], "ssd")
        self.assertEqual(upd["qwen4"]["mtp_model"], str(self.mtp))
        self.assertEqual(upd["qwen4"]["mtp"], "true")
        # 旧 payload（不带 draft_type）不写类型键，按缺省 mtp 读回
        self.assertNotIn("draft_type", upd["qwen4"])

    def test_new_card_explicit_empty_engram_mode_keeps_it_disabled(self):
        # 显式传 engram_mode="" = 不启用外置表；不套用「未传时默认 ssd」
        payload = {"key": "qwen4", "file": str(self.main),
                   "engram": str(self.table), "engram_mode": ""}
        code, body = post_models.post_7_models_new(self.h, "/api/models/new", payload, self._A())
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["qwen4"]
        self.assertEqual(upd["engram_path"], str(self.table))
        self.assertNotIn("engram_mode", upd)

    def test_new_card_discovered_engram_and_builtin_mtp_together(self):
        """B-06 + B-07 组合：自动带出外置表（未传 mode → 默认 ssd）+ 内置 MTP（无草稿文件）。"""
        payload = {"key": "qwen4", "file": str(self.main),
                   "engram": str(self.table), "mtp_on": True}
        code, body = post_models.post_7_models_new(self.h, "/api/models/new", payload, self._A())
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["qwen4"]
        self.assertEqual(upd["engram_mode"], "ssd")
        self.assertEqual(upd["engram_path"], str(self.table))
        self.assertEqual(upd["mtp"], "true")
        self.assertNotIn("mtp_model", upd)
        # 行为级：按写入结果出卡——外置表按 ssd 生效，内置 MTP 已启用（无独立草稿文件）
        info = models.build_models({"model": {"qwen4": str(self.main)},
                                    "qwen4": dict(upd)})["qwen4"]
        self.assertTrue(info["engram_present"])
        self.assertFalse(info["engram_embedded"])
        self.assertTrue(info["engram_external"])
        # 主模型带内置表也能用选中的外置 Q8 表建卡；启用后外置表替代内置表。
        self.assertTrue(info["engram_override_embedded"])
        self.assertEqual(info["engram_quant"], "Q8_0")
        self.assertEqual(info["engram_path"], str(self.table))
        self.assertEqual(info["engram_mode"], "ssd")
        self.assertEqual(info["engram_path_cfg"], str(self.table))
        self.assertTrue(info["mtp"])
        self.assertFalse(info["mtp_ok"])
        self.assertEqual(info["mtp_model"], "")

    def test_new_card_accepts_builtin_mtp_without_draft_file(self):
        """B-06：mtp_on=true 且没有 mtp_model = 启用模型内置 MTP 头（与 apply/启动器一致）。"""
        code, body = post_models.post_7_models_new(
            self.h, "/api/models/new",
            {"key": "qwen4", "file": str(self.main), "mtp_on": True}, self._A())
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["qwen4"]
        self.assertEqual(upd["mtp"], "true")
        self.assertNotIn("mtp_model", upd)
        # 行为级：按写入结果重新出卡，内置 MTP 显示为已启用（mtp_ok=False 表示没有独立草稿文件）
        values = {"model": {"qwen4": str(self.main)}, "qwen4": dict(upd)}
        info = models.build_models(values)["qwen4"]
        self.assertTrue(info["mtp"])
        self.assertFalse(info["mtp_ok"])
        self.assertEqual(info["mtp_model"], "")

    def test_new_card_mtp_off_writes_false_and_keeps_no_draft(self):
        code, body = post_models.post_7_models_new(
            self.h, "/api/models/new",
            {"key": "qwen4", "file": str(self.main), "mtp_on": False}, self._A())
        self.assertEqual(code, 200, body)
        upd = self.updates[-1]["qwen4"]
        self.assertEqual(upd["mtp"], "false")
        self.assertNotIn("mtp_model", upd)

    def test_mtp_path_requires_gguf(self):
        bad = self.tmp / "draft.bin"
        bad.write_bytes(b"x")
        payload = {"key": "qwen4", "file": str(self.main), "mtp": str(bad), "mtp_on": True}
        code, body = post_models.post_7_models_new(self.h, "/api/models/new", payload, self._A())
        self.assertEqual(code, 400)
        self.assertIn(".gguf", body)


class _H:
    def _error(self, msg, code=400):
        return code, msg

    def _json(self, body, code=200):
        return code, body


class AiGuardTest(unittest.TestCase):
    def test_new_card_ui_has_engram_mtp_discovery(self):
        js = render_card_source()
        for needle in ("nmEngram", "nmMtp", "nmMtpOn", "nmDraftType", "embeddedEngramFor",
                       "sameAttach", "applyScanFiles", "refreshPicks", "mtp_on", "draft_type"):
            self.assertIn(needle, js)
        # 内置表存在时不再禁用 Engram 下拉/浏览；选中外置表时提示将替换内置表。
        self.assertNotIn("engSel.disabled = disabled", js)
        self.assertNotIn("engBrowse.disabled = disabled", js)
        self.assertIn("engSel.disabled = false;", js)
        self.assertIn("if (engBrowse) engBrowse.disabled = false;", js)
        self.assertIn("if (embedded && engSel.value)", js)
        self.assertIn('T("外置 Engram 表：{file}（将替换内置表）"', js)
        ui = console_en()
        for key in ("Engram 表（自动发现；不需要外置表时留空）",
                    "草稿头文件（可选；Eagle3 / DSpark 需选）", "启用草稿头", "不使用草稿头",
                    "内置 Engram 表：{file}（自动随主模型分片加载）",
                    "外置 Engram 表：{file}（将替换内置表）", "外置表替代内置表",
                    "草稿头文件：{file}"):
            self.assertIn(key, ui)

    def test_edit_card_has_auto_discover_button(self):
        actions = (ROOT / "panel" / "assets" / "ui" / "actions.js").read_text(encoding="utf-8")
        html = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        self.assertIn("btnAutoDiscover", actions)
        self.assertIn("/api/models/scan?dir=", actions)
        self.assertIn("btnAutoDiscover", html)
        self.assertIn("自动发现附件", html)

    def test_card_parts_and_recommendation_ui(self):
        render = (ROOT / "panel" / "assets" / "ui" / "render.js").read_text(encoding="utf-8")
        recommend = (ROOT / "panel" / "assets" / "ui" / "recommend.js").read_text(encoding="utf-8")
        ui = console_en()
        for needle in ("m.engram_quant", "m.mtp_size", "m.mmproj_size", "m.bundle_size"):
            self.assertIn(needle, render)
        self.assertIn("r.parts", recommend)
        self.assertIn("参数约 {n}B", recommend)
        for key in ("主干 {quant} {gb} GB", "Engram {quant} {gb} GB",
                    "草稿头 {gb} GB", "投影 {gb} GB", "合计 {gb} GB",
                    "模型构成：主干 {weights} MiB", "参数约 {n}B"):
            self.assertIn(key, ui)
        self.assertNotIn('"MTP {gb} GB":', ui)


if __name__ == "__main__":
    unittest.main()
