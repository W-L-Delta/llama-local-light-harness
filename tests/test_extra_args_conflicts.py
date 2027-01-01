# -*- coding: utf-8 -*-
"""extra_args 与模型卡参数的冲突：默认额外启动参数优先（约定）。

保存并重启时先返回 409 + 冲突列表，控制台弹窗确认；取消则什么都不做，
确认后带 `force` 重发，配置照常写入，launcher 仍把 extra_args 拼在最后。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:  # `-m unittest tests.x`（包模式）与 `discover -s tests`（tests 目录在 sys.path）两种入口都可用
    from tests._console import actions_source, console_en
except ImportError:  # 直接 `python tests/test_x.py` 时只有 tests 目录在 sys.path 上
    from _console import actions_source, console_en

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from _gguf import build  # noqa: E402
import ops  # noqa: E402
from api import post_sys  # noqa: E402
from core import tuning, tuning_apply  # noqa: E402
from core.extra_args import card_flags, conflicts, parse_extra  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CORE = (ROOT / "panel" / "assets" / "ui" / "core.js").read_text(encoding="utf-8")
ACTIONS = actions_source()
UI = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
I18N_EN = console_en()


def _eff(**over):
    base = {
        "model": "C:/models/m.gguf", "ctx": 8192, "ngl": 40, "threads": 8,
        "parallel": 1, "threads_batch": "", "batch_size": "", "ubatch_size": "",
        "cont_batching": True, "ctk": "q8_0", "ctv": "q8_0", "fa": True,
        "sampling": {}, "mtp": False, "mtp_model": "", "thinking_budget": 0,
        "draft_type": "mtp", "draft_block_size": 0, "draft_n_max": "",
        "draft_n_min": "", "draft_threads": "", "draft_threads_batch": "",
        "no_kv_offload": False, "no_op_offload": False, "mlock": False,
        "no_mmap": False, "cpu_moe": False, "n_cpu_moe": 0,
        "engram_mode": "", "engram_path": "",
    }
    base.update(over)
    return base


class ParseExtraTest(unittest.TestCase):
    def test_space_and_equals_forms(self):
        self.assertEqual(parse_extra("--ctx-size 32768 -ngl 20"),
                         {"--ctx-size": "32768", "--n-gpu-layers": "20"})
        self.assertEqual(parse_extra("--ctx-size=32768"), {"--ctx-size": "32768"})

    def test_boolean_pairs_keep_their_semantics(self):
        self.assertEqual(parse_extra("--no-mmap")["--mmap"], "off")
        self.assertEqual(parse_extra("--mmap")["--mmap"], "on")
        self.assertEqual(parse_extra("--no-cont-batching")["--no-cont-batching"], "off")

    def test_unknown_and_last_wins(self):
        parsed = parse_extra("--unknown 1 --ctx-size 2048 --ctx-size 4096")
        self.assertEqual(parsed, {"--ctx-size": "4096"})


class ConflictTest(unittest.TestCase):
    def test_different_value_is_a_conflict(self):
        rows = conflicts(_eff(), "--ctx-size 32768")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["flag"], "--ctx-size")
        self.assertEqual(rows[0]["card"], "8192")
        self.assertEqual(rows[0]["extra"], "32768")

    def test_same_value_is_not_a_conflict(self):
        self.assertEqual(conflicts(_eff(), "--ctx-size 8192"), [])

    def test_no_extra_means_no_conflict(self):
        self.assertEqual(conflicts(_eff(), ""), [])

    def test_flash_attn_and_moe(self):
        self.assertEqual(conflicts(_eff(), "-fa off")[0]["flag"], "-fa")
        self.assertEqual(conflicts(_eff(n_cpu_moe=7), "--n-cpu-moe 3")[0]["card"], "7")
        self.assertEqual(conflicts(_eff(n_cpu_moe=7), "--cpu-moe")[0]["extra"], "all")

    def test_engram_flags(self):
        ssd = _eff(engram_mode="ssd")
        self.assertEqual(conflicts(ssd, "--lazy-mode off")[0]["flag"], "--lazy-mode")
        self.assertEqual(conflicts(ssd, "-ot per_layer_token_embd=CUDA0")[0]["flag"], "-ot")
        self.assertEqual(conflicts(ssd, "--lazy-mode on"), [])
        vram = _eff(engram_mode="vram")
        self.assertEqual(conflicts(vram, "--lazy-mode on")[0]["flag"], "--lazy-mode")
        self.assertEqual(conflicts(vram, "--lazy-mode off"), [])
        self.assertEqual(conflicts(vram, "-ot per_layer_token_embd=CPU")[0]["flag"], "-ot")

    def test_mmap_pair(self):
        self.assertEqual(conflicts(_eff(no_mmap=True), "--no-mmap"), [])
        rows = conflicts(_eff(no_mmap=True), "--mmap")
        self.assertEqual(rows[0]["card"], "off")
        self.assertEqual(rows[0]["extra"], "on")

    def test_ple_is_only_a_card_flag_when_engram_mode_is_enabled(self):
        # B-07：空 mode = 不启用外置表，启动器不发 --ple，冲突列表也不能出现它
        self.assertNotIn("--ple", card_flags(_eff(engram_path="ext.gguf")))
        self.assertEqual(conflicts(_eff(engram_path="ext.gguf"), "--ple other.gguf"), [])
        self.assertIn("--ple", card_flags(_eff(engram_mode="ssd", engram_path="ext.gguf")))
        rows = conflicts(_eff(engram_mode="ssd", engram_path="ext.gguf"), "--ple other.gguf")
        self.assertEqual([r["flag"] for r in rows], ["--ple"])

    def test_sampling(self):
        rows = conflicts(_eff(sampling={"temp": "0.7"}), "--temp 0.9")
        self.assertEqual(rows[0]["label"], "采样 temp")
        self.assertEqual(rows[0]["extra"], "0.9")

    def test_card_flags_only_lists_what_the_launcher_emits(self):
        flags = card_flags(_eff())
        self.assertIn("--ctx-size", flags)
        self.assertNotIn("--threads-batch", flags)   # 留空 = 不传
        self.assertNotIn("--moe", flags)

    def test_draft_head_flags_are_generic_and_type_aware(self):
        dspark = _eff(mtp=True, draft_type="dspark",
                      mtp_model="C:/models/Qwen3.5-0.8B-DSpark.gguf",
                      draft_threads="4", draft_threads_batch="5",
                      draft_n_min="1", draft_n_max="7")
        flags = card_flags(dspark)
        self.assertEqual(flags["--spec-type"], ("draft-dspark", "草稿头"))
        self.assertEqual(flags["--spec-draft-model"],
                         ("C:/models/Qwen3.5-0.8B-DSpark.gguf", "草稿头"))
        self.assertEqual(flags["--spec-draft-n-max"], ("7", "草稿头"))
        self.assertEqual(flags["--spec-draft-n-min"], ("1", "草稿头"))
        self.assertEqual(flags["--threads-draft"], ("4", "草稿头"))
        self.assertEqual(flags["--threads-batch-draft"], ("5", "草稿头"))
        # 空 n_max：DSpark 默认 7；MTP 仍默认 2
        self.assertEqual(card_flags(_eff(mtp=True, draft_type="dspark",
                                         draft_n_max=""))["--spec-draft-n-max"], ("7", "草稿头"))
        self.assertEqual(card_flags(_eff(mtp=True, draft_type="mtp",
                                         draft_n_max=""))["--spec-draft-n-max"], ("2", "草稿头"))
        # 冲突检测按 --spec-type 的值比较（dspark 卡 vs 手写 draft-mtp）
        rows = conflicts(dspark, "--spec-type draft-mtp")
        self.assertEqual([r["flag"] for r in rows], ["--spec-type"])
        self.assertEqual(rows[0]["label"], "草稿头")
        self.assertEqual(rows[0]["card"], "draft-dspark")
        self.assertEqual(rows[0]["extra"], "draft-mtp")
        self.assertEqual(conflicts(dspark, "--spec-type draft-dspark"), [])


class ApplyConflictTest(unittest.TestCase):
    class _Handler(ops.OpsMixin):
        def __init__(self):
            self.sent = None

        def _error(self, msg, code=400):
            self.sent = ("error", msg, code)
            return self.sent

        def _json(self, body, code=200):
            self.sent = ("json", body, code)
            return self.sent

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="extra-conflict-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(build([]))
        self.updates = []
        self.h = self._Handler()
        self.info = {"path": str(self.model), "vision_ok": True, "sampling": {},
                     "engram_mode": "", "engram_path_cfg": ""}
        patches = [
            mock.patch.object(ops, "parse_conf", lambda *a, **k: {"models": {"active": "base"}}),
            mock.patch.object(ops, "all_roles", lambda v: {"base": {"label": "Base"}}),
            mock.patch.object(ops, "build_models", lambda v: {"base": self.info}),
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

    def _apply(self, extra, **payload_extra):
        payload = {"model": "base", "ngl": 40, "ctx": 8192, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False,
                   "extra_args": extra}
        payload.update(payload_extra)
        return self.h._apply(payload)

    def test_conflict_asks_for_confirmation_without_writing(self):
        result = self._apply("--ctx-size 32768")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 409)
        self.assertTrue(result[1]["need_confirm"])
        self.assertEqual(len(result[1]["conflicts"]), 1)
        self.assertEqual(self.updates, [])

    def test_force_proceeds_and_keeps_extra_args(self):
        result = self._apply("--ctx-size 32768", force=True)
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 202)
        self.assertEqual(self.updates[0]["gpu"]["extra_args"], "--ctx-size 32768")

    def test_same_value_is_saved_without_a_prompt(self):
        result = self._apply("--ctx-size 8192")
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 202)
        self.assertEqual(self.updates[0]["gpu"]["extra_args"], "--ctx-size 8192")

    def test_missing_extra_args_key_still_guards_against_existing_conf(self):
        # B-10：payload 不带 extra_args 时不写它，但卡上已有的 extra_args 仍参与冲突检测
        self.info["extra_args"] = "--ctx-size 32768"
        payload = {"model": "base", "ngl": 40, "ctx": 8192, "threads": 8, "parallel": 1,
                   "ctk": "q8_0", "ctv": "q8_0", "flash_attn": True, "vision": False}
        result = self.h._apply(payload)
        self.assertEqual(result[0], "json", result)
        self.assertEqual(result[2], 409)
        self.assertTrue(result[1]["need_confirm"])
        self.assertEqual(self.updates, [])

    def test_save_only_writes_without_starting_job(self):
        with mock.patch.object(ops.JOB, "start") as start:
            result = self._apply("", save_only=True)
            self.assertEqual(result[0], "json", result)
            self.assertEqual(result[2], 200)
            self.assertTrue(result[1].get("saved_only"))
            self.assertEqual(self.updates[0]["gpu"]["n_gpu_layers"], "40")
            start.assert_not_called()


class RecommendApplyConflictTest(unittest.TestCase):
    """一键推荐写入也走同一套确认（/api/recommend/apply）。"""

    def setUp(self):
        self.updates = []
        self.info = {"path": "C:/models/m.gguf", "vision_ok": True, "sampling": {},
                     "threads": 8, "parallel": 1, "batch_size": "", "ubatch_size": "",
                     "threads_batch": "", "cont_batching": True, "mtp": False,
                     "mtp_model": "", "engram_mode": "", "engram_path_cfg": ""}
        patches = [
            mock.patch.object(tuning_apply, "parse_conf", lambda: {"models": {"active": "base"}}),
            mock.patch.object(tuning_apply, "all_roles", lambda v: {"base": {}}),
            mock.patch.object(tuning_apply, "build_models", lambda v: {"base": self.info}),
            mock.patch.object(tuning_apply, "backup_conf", lambda: None),
            mock.patch.object(tuning_apply, "update_conf", lambda upd: self.updates.append(upd)),
            mock.patch.object(tuning_apply, "log", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _apply(self, extra, force=False):
        payload = {"model": "base", "force": force, "apply": {
            "n_gpu_layers": 40, "ctx_size": 8192, "parallel": 1,
            "cache_type_k": "q8_0", "cache_type_v": "q8_0", "flash_attn": "on",
            "extra_args": extra,
        }}
        return tuning_apply.apply_recommend(payload)

    def test_conflict_returns_need_confirm_without_writing(self):
        result = self._apply("--ctx-size 32768")
        self.assertTrue(result.get("need_confirm"), result)
        self.assertEqual(result["conflicts"][0]["flag"], "--ctx-size")
        self.assertEqual(self.updates, [])

    def test_force_writes(self):
        result = self._apply("--ctx-size 32768", force=True)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.updates[0]["gpu"]["extra_args"], "--ctx-size 32768")

    def test_same_value_writes_directly(self):
        result = self._apply("--ctx-size 8192")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.updates[0]["gpu"]["extra_args"], "--ctx-size 8192")

    def test_route_maps_need_confirm_to_409(self):
        class _H:
            def __init__(self):
                self.sent = None

            def _json(self, body, code=200):
                self.sent = ("json", body, code)
                return self.sent

        h = _H()
        A = SimpleNamespace(apply_recommend=lambda p: {"need_confirm": True})
        self.assertEqual(post_sys.post_18_recommend_apply(h, "", {}, A)[2], 409)
        A2 = SimpleNamespace(apply_recommend=lambda p: {"ok": True})
        self.assertEqual(post_sys.post_18_recommend_apply(h, "", {}, A2)[2], 200)


class ConflictUiTest(unittest.TestCase):
    def test_api_errors_keep_status_and_body(self):
        self.assertIn("err.status = res.status", CORE)
        self.assertIn("err.body = body", CORE)

    def test_apply_retries_with_force_after_confirm(self):
        self.assertIn("need_confirm", ACTIONS)
        self.assertIn("force: true", ACTIONS)
        self.assertIn("extra_args", ACTIONS)

    def test_hint_says_extra_args_win(self):
        self.assertIn("与卡上参数同名时以这里为准", UI)
        self.assertIn("与卡上参数同名时以这里为准（额外启动参数优先）", I18N_EN)

    def test_dialog_and_label_texts_are_translated(self):
        for zh in ("{label}：卡片 {card} → 额外 {extra}",
                   r"额外启动参数与模型卡设置的参数冲突，将按额外启动参数传参（也可用于对照调参）：\n\n{list}\n\n继续保存并重启？",
                   "已取消：没有写入配置，也没有重启。", "（开）", "采样 {key}"):
            self.assertIn('"%s"' % zh, I18N_EN, zh)


if __name__ == "__main__":
    unittest.main()
