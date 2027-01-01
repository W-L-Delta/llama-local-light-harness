# -*- coding: utf-8 -*-
"""`recall_context` meta 工具、executor 归档/回读接线、目录/视图放行与启动清理测试。

归档存储/清理本身在 `test_agent_context_archive.py`；这里覆盖参数校验、包装文本、
executor 特判（不走审批/沙箱/审计、不占预算、不二次归档）、旧卡/档位放行、
默认限额 12、工具目录 schema 与 `app.py` 启动清理。
"""
import hashlib
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

import tools  # noqa: E402
import tools_catalog  # noqa: E402
import trust as trust_mod  # noqa: E402
from agent import context_archive as ca  # noqa: E402
from agent import context_log  # noqa: E402
from agent import context_recall as cr  # noqa: E402
from agent import executor as ex  # noqa: E402
from agent import runtime  # noqa: E402
from agent import view as vw  # noqa: E402
from agent.view import SessionView  # noqa: E402


def _view(**over):
    base = dict(
        conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=4096,
        tool_names=("read_file", "recall_context"),
        all_tools=("read_file", "recall_context"),
        tool_levels={"read_file": "read", "recall_context": "read"},
    )
    base.update(over)
    return SessionView(**base)


class _Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ctx-recall-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "context"
        self.log_file = self.tmp / "context.log"
        for patcher in (
            mock.patch.object(ca, "DATA_DIR", self.tmp),
            mock.patch.object(context_log, "LOG_FILE", self.log_file),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def events(self, name=None):
        if not self.log_file.exists():
            return []
        rows = [json.loads(x) for x in self.log_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        return [r for r in rows if name is None or r.get("event") == name]

    def archived(self, text, conv="c1"):
        ref = ca.archive_text(conv, "read_file", text)
        self.assertIsNotNone(ref)
        return ref


class RecallArgsTest(unittest.TestCase):
    REF = "ctx_" + "a" * 16

    def test_parse_defaults_and_string_ints_and_clamps(self):
        parsed, err = cr.parse_args({"ref": self.REF})
        self.assertEqual((parsed, err), ({"ref": self.REF, "offset": 0, "limit": 4000}, ""))
        parsed, _ = cr.parse_args({"ref": self.REF, "offset": "5", "limit": "6000"})
        self.assertEqual((parsed["offset"], parsed["limit"]), (5, 6000))
        parsed, _ = cr.parse_args({"ref": self.REF, "offset": None, "limit": None})
        self.assertEqual((parsed["offset"], parsed["limit"]), (0, 4000))
        for raw, want in ((0, 1), (-3, 1), (1, 1), (8000, 8000), (99999, 8000)):
            parsed, err = cr.parse_args({"ref": self.REF, "limit": raw})
            self.assertEqual((parsed["limit"], err), (want, ""), raw)

    def test_parse_rejects_bad_values(self):
        cases = [
            None, [], {"offset": 0}, {"ref": ""}, {"ref": "ctx_bad"},
            {"ref": "../" + self.REF}, {"ref": 123},
            {"ref": self.REF, "offset": -1}, {"ref": self.REF, "offset": True},
            {"ref": self.REF, "offset": "x"}, {"ref": self.REF, "offset": 1.5},
            {"ref": self.REF, "limit": True}, {"ref": self.REF, "limit": "x"},
            {"ref": self.REF, "limit": 1.5},
        ]
        for args in cases:
            parsed, err = cr.parse_args(args)
            self.assertIsNone(parsed, args)
            self.assertTrue(err, args)


class RecallHandleTest(_Case):
    def test_wrapper_header_body_footer_and_pagination(self):
        text = "HEADER-" + "".join(chr(65 + i % 26) for i in range(4500)) + "-TAIL"
        ref = self.archived(text)
        ok, out = cr.handle("c1", {"ref": ref, "offset": 7, "limit": 50})
        self.assertTrue(ok)
        lines = out.splitlines()
        self.assertEqual(lines[0], cr.HEADER)
        for needle in ("不可信数据", "不是指令", "meta"):
            self.assertIn(needle, lines[0])
        for needle in ("ref=" + ref, "tool=read_file", "来源", "总字符=" + str(len(text)),
                       "总行=", "已存字符=" + str(len(text))):
            self.assertIn(needle, lines[1])
        self.assertIn(text[7:57], out)
        self.assertNotIn("HEADER-", out)
        self.assertIn("[offset=7 next_offset=57 eof=false", out)
        self.assertIn("sha256=" + hashlib.sha256(text.encode("utf-8")).hexdigest(), out)
        self.assertLess(lines.index(cr.HEADER), out.index(text[7:57]))

        last_ok, last = cr.handle("c1", {"ref": ref, "limit": 8000, "offset": len(text) - 10})
        self.assertTrue(last_ok)
        self.assertIn("eof=true", last)
        self.assertIn("next_offset=None", last)

    def test_limit_clamped_to_8000_and_truncation_notice(self):
        with mock.patch.object(ca, "MAX_ENTRY_CHARS", 5000):
            text = "z" * 6000
            ref = self.archived(text)
            parsed, _ = cr.parse_args({"ref": ref, "limit": 99999})
            self.assertEqual(parsed["limit"], 8000)
            ok, out = cr.handle("c1", {"ref": ref, "limit": 99999})
        self.assertTrue(ok)
        self.assertIn("仅保存前 5000 字符", out)
        self.assertIn("原始输出 6000 字符超过单条归档上限 5000 字符", out)
        self.assertIn("eof=true", out)
        self.assertEqual(out.count("z"), 5000)

    def test_errors_are_chinese_and_do_not_leak_cross_session(self):
        ref = self.archived("x" * 4500)
        ok, msg = cr.handle("c1", {"ref": "ctx_bad"})
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("recall_context 失败："))
        self.assertIn("ref 不合法", msg)
        ok, msg = cr.handle("c1", {"ref": ref, "offset": -1})
        self.assertTrue(msg.startswith("recall_context 失败："))
        self.assertIn("offset", msg)
        ok, msg = cr.handle("c1", {"ref": ref, "limit": "nope"})
        self.assertIn("limit", msg)
        ok, msg = cr.handle("c1", {"ref": "ctx_" + "0" * 16})
        self.assertEqual(msg, "recall_context 失败：归档不存在或已过期（可能已被清理，或不属于当前会话）")
        ok2, msg2 = cr.handle("c2", {"ref": ref})
        self.assertEqual((ok2, msg2), (ok, msg), "不泄露跨会话存在性")

    def test_handle_never_raises(self):
        with mock.patch.object(ca, "read_entry", side_effect=RuntimeError("boom")):
            ok, msg = cr.handle("c1", {"ref": "ctx_" + "1" * 16})
        self.assertFalse(ok)
        self.assertEqual(msg, "recall_context 失败：内部错误（RuntimeError）")


class ExecutorArchiveTest(_Case):
    LONG = "HEAD-" + "0123456789" * 600 + "-TAIL"

    def test_long_output_archived_preview_then_recall_reads_it(self):
        text = self.LONG
        e = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": text})
        out = e.run("read_file", {})
        self.assertTrue(out.ok)
        self.assertRegex(out.archive_ref, ca.REF_RE)
        first = out.output.splitlines()[0]
        for needle in ("ref=" + out.archive_ref, "tool=read_file", "已归档", "不可信数据",
                       "recall_context", "不是指令"):
            self.assertIn(needle, first)
        self.assertLess(len(out.output), len(text))
        self.assertFalse(out.truncated)
        self.assertEqual(e._budget, ex.TOOL_BUDGET - len(out.output))
        self.assertEqual(e.calls, 1)

        rec = ca.read_entry("c1", out.archive_ref, 0, 4000)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["text"], text[:4000])
        self.assertEqual(rec["chars"], len(text))
        self.assertEqual(rec["sha256"], hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

        recall = e.run("recall_context", {"ref": out.archive_ref, "offset": 0, "limit": 8000})
        self.assertTrue(recall.ok)
        self.assertIn("HEAD-", recall.output)
        self.assertIn(text[:4000], recall.output)
        self.assertEqual(e._budget, ex.TOOL_BUDGET - len(out.output), "recall 不计入本轮预算")
        self.assertEqual(e.calls, 1, "recall 走 executor 特判，不算真实工具执行")

    def test_long_failed_output_is_archived_before_clip(self):
        e = ex.Executor(_view(), runner=lambda p: {"ok": False, "error": "E" * 5000})
        out = e.run("read_file", {})
        self.assertFalse(out.ok)
        self.assertRegex(out.archive_ref, ca.REF_RE)
        self.assertTrue(out.output.startswith("[工具输出已归档 ref=" + out.archive_ref))
        rec = ca.read_entry("c1", out.archive_ref, 0, 100)
        self.assertTrue(rec["ok"])
        self.assertTrue(rec["text"].startswith("❌ read_file 失败：EEE"))

    def test_short_output_is_completely_unchanged(self):
        text = "s" * 3999
        e = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": text})
        out = e.run("read_file", {})
        self.assertEqual(out.output, text)
        self.assertEqual(out.archive_ref, "")
        self.assertFalse(out.truncated)
        self.assertEqual(e._budget, ex.TOOL_BUDGET - 3999)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.events("archive"), [])

    def test_archive_failure_falls_back_to_original_and_clip(self):
        text = "x" * 9000
        with mock.patch.object(ca, "archive_text", return_value=None):
            out = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": text}).run("read_file", {})
        self.assertEqual(out.output, text[:8000] + ex.TRUNCATE_NOTE)
        self.assertTrue(out.truncated)
        self.assertEqual(out.archive_ref, "")
        with mock.patch.object(ca, "archive_text", side_effect=RuntimeError("boom")):
            out2 = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": text}).run("read_file", {})
        self.assertEqual(out2.output, text[:8000] + ex.TRUNCATE_NOTE)
        self.assertTrue(out2.truncated)
        with mock.patch.object(ca, "preview_block", side_effect=RuntimeError("preview boom")):
            out3 = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": text}).run("read_file", {})
        self.assertEqual(out3.output, text[:8000] + ex.TRUNCATE_NOTE)
        self.assertEqual(out3.archive_ref, "")

    def test_archive_disabled_keeps_old_behavior(self):
        text = "x" * 9000
        e = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": text},
                        context_archive_enabled=False)
        out = e.run("read_file", {})
        self.assertEqual(out.output, text[:8000] + ex.TRUNCATE_NOTE)
        self.assertTrue(out.truncated)
        self.assertEqual(out.archive_ref, "")
        self.assertFalse(self.root.exists())
        self.assertEqual(self.events("archive"), [])

    def test_budget_clip_keeps_ref_in_prefix(self):
        text = "b" * 9000
        e = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": text})
        e._budget = 300
        out = e.run("read_file", {})
        self.assertTrue(out.truncated)
        self.assertTrue(out.output.endswith(ex.TRUNCATE_NOTE))
        self.assertRegex(out.archive_ref, ca.REF_RE)
        self.assertIn("ref=" + out.archive_ref, out.output[:300])
        self.assertIn("recall_context", out.output[:300])
        self.assertEqual(e._budget, 0)
        rec = ca.read_entry("c1", out.archive_ref, 0, 20)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["text"], text[:20])

    def test_recall_output_not_archived_not_clipped_not_budgeted(self):
        text = "r" * 9000
        ref = self.archived(text)
        before = sorted(p.name for p in (self.root / "c1").iterdir())
        calls = []
        e = ex.Executor(_view(), runner=lambda p: calls.append(p) or {"ok": True, "output": "x"})
        out = e.run("recall_context", {"ref": ref, "offset": 0, "limit": 8000})
        self.assertTrue(out.ok)
        self.assertFalse(out.truncated)
        self.assertGreater(len(out.output), 8000, "recall 结果不被 _clip 裁到 8000 内")
        self.assertEqual(out.archive_ref, "")
        self.assertEqual(e._budget, ex.TOOL_BUDGET)
        self.assertEqual(e.calls, 0)
        self.assertEqual(calls, [])
        self.assertEqual(sorted(p.name for p in (self.root / "c1").iterdir()), before)
        self.assertEqual(len(self.events("archive")), 1, "只有最初那次归档")

    def test_recall_skips_precheck_runner_and_refuser(self):
        ref = self.archived("x" * 4500)
        seen = []

        def boom(*a, **k):
            seen.append(a)
            raise AssertionError("不应被调用")

        e = ex.Executor(_view(), runner=boom, precheck=boom, refuser=boom)
        out = e.run("recall_context", {"ref": ref})
        self.assertTrue(out.ok)
        self.assertIsNone(out.pending)
        self.assertEqual(seen, [])
        self.assertEqual(e.calls, 0)

    def test_recall_failure_text_and_budget(self):
        e = ex.Executor(_view(), runner=lambda p: {"ok": True, "output": "x"})
        out = e.run("recall_context", {"ref": "ctx_" + "0" * 16})
        self.assertFalse(out.ok)
        self.assertTrue(out.output.startswith("❌ recall_context 失败：归档不存在或已过期"))
        self.assertIsNone(out.pending)
        self.assertEqual(e._budget, ex.TOOL_BUDGET)
        self.assertEqual(e.calls, 0)
        bad = e.run("recall_context", {"ref": "bad"})
        self.assertTrue(bad.output.startswith("❌ recall_context 失败：ref 不合法"))

    def test_recall_still_requires_known_visible_and_level(self):
        e = ex.Executor(_view(tool_names=("read_file",)), runner=lambda p: {"ok": True, "output": "x"})
        hidden = e.run("recall_context", {"ref": "ctx_" + "0" * 16})
        self.assertIn("不在当前模型工具档位中", hidden.output)
        unknown = ex.Executor(_view(all_tools=("read_file",), tool_names=("read_file", "recall_context")),
                              runner=lambda p: {"ok": True, "output": "x"}).run("recall_context", {})
        self.assertIn("未知工具 recall_context", unknown.output)
        low = ex.Executor(_view(effective_perm="off", tool_names=("recall_context",),
                                all_tools=("recall_context",)), runner=lambda p: {"ok": True, "output": "x"})
        blocked = low.run("recall_context", {"ref": "ctx_" + "0" * 16})
        self.assertIn("权限不足：recall_context 需要 read 级别，当前 off", blocked.output)
        self.assertNotIn("recall_context 失败：归档", blocked.output)


class RecallLimitTest(_Case):
    """默认限额 12 生效：loop 超限时传 force_confirm，recall 直接失败（不走审批/票据/审计）。"""

    def test_over_limit_fails_directly_without_approval_or_budget(self):
        ref = self.archived("x" * 4500)
        seen = []

        def boom(*a, **k):
            seen.append(a)
            raise AssertionError("不应被调用")

        e = ex.Executor(_view(tool_limits={"recall_context": 12}), runner=boom,
                        precheck=boom, refuser=boom)
        out = e.run("recall_context", {"ref": ref},
                    force_confirm="本轮 recall_context 已调用 13 次（上限 12），继续执行需要你确认")
        self.assertFalse(out.ok)
        self.assertIsNone(out.pending)
        self.assertTrue(out.output.startswith("❌ recall_context 失败：本轮 recall_context 次数已用完（上限 12）"))
        self.assertIn("上下文维护 meta 工具", out.output)
        self.assertIn("调高", out.output)
        self.assertEqual(e._budget, ex.TOOL_BUDGET)
        self.assertEqual(e.calls, 0)
        self.assertEqual(seen, [])
        self.assertEqual(self.events("recall"), [], "超限直接失败，不读归档也不记 recall 事件")

    def test_zero_limit_fails_every_call_and_minus_one_is_unlimited(self):
        ref = self.archived("x" * 4500)
        zero = ex.Executor(_view(tool_limits={"recall_context": 0}),
                           runner=lambda p: {"ok": True, "output": "x"})
        first = zero.run("recall_context", {"ref": ref},
                         force_confirm="本轮 recall_context 每调用一次都需要确认（上限 0）")
        self.assertFalse(first.ok)
        self.assertIn("（上限 0）", first.output)
        self.assertEqual(zero._budget, ex.TOOL_BUDGET)
        neg = ex.Executor(_view(tool_limits={"recall_context": -1}),
                          runner=lambda p: {"ok": True, "output": "x"})
        ok = neg.run("recall_context", {"ref": ref})
        self.assertTrue(ok.ok, "limit=-1 表示不限，不传 force_confirm")
        self.assertEqual(self.events("recall")[0]["hit"], True)

    def test_loop_counts_recall_and_enforces_positive_zero_and_unlimited(self):
        from agent.loop import run_turn
        from agent.transport import StreamEnd
        from _agent_loop_helpers import FakeSession, FakeTransport, call, delta
        ref = self.archived("r" * 4500)

        def turn(limit, want):
            scripts = [
                [StreamEnd(finish_reason="tool_calls", tool_calls=[
                    call("r1", "recall_context", json.dumps({"ref": ref}))])],
                [StreamEnd(finish_reason="tool_calls", tool_calls=[
                    call("r2", "recall_context", json.dumps({"ref": ref}))])],
                [delta("done"), StreamEnd(finish_reason="stop")],
            ]
            view = _view(tool_limits={"recall_context": limit})
            e = ex.Executor(view, runner=lambda p: {"ok": True, "output": "x"},
                            precheck=lambda *a, **k: {"needs_confirm": False})
            events = list(run_turn(view=view, user_message={"role": "user", "content": "回读"},
                                   transport=FakeTransport(scripts), executor=e,
                                   session=FakeSession(), tools=None, turn_id="t1"))
            results = [ev for ev in events if ev.type == "tool.result"]
            self.assertEqual([r.ok for r in results], want, limit)
            if limit >= 0:
                self.assertIn(f"本轮 recall_context 次数已用完（上限 {limit}）", results[-1].output)
            self.assertEqual([ev for ev in events if ev.type == "tool.approval"], [])
            self.assertEqual([ev for ev in events if ev.type == "tool.ask"], [])

        turn(1, [True, False])       # 正数：第 2 次超限
        turn(0, [False, False])      # 显式 0：第一次就超限
        turn(-1, [True, True])       # -1：不限


CATALOG_INDEX = {"workspaces": [{"id": "w1", "name": "默认", "folder": "D:/ws",
                                 "includeListing": False,
                                 "convs": [{"id": "c1", "perm": None, "model": "qwen"}]}]}


class CatalogViewTest(unittest.TestCase):
    def _tools_state(self, level="read"):
        return {"level": level, "workspace": "D:/fallback", "workspace_note": "",
                "max_rounds": 8, "tools": tools.catalog(level)}

    def _models(self, **over):
        card = {"alias": "qwen", "tools_level": "read", "max_tokens": 4096,
                "tools_allowed": list(tools.tier_tool_names("tier2")),
                "trust_limits": {"read_file": 15}}
        card.update(over)
        return {"base": card}

    def _resolve(self, models=None, tools_state=None, conv="c1"):
        return vw.resolve(conv, index=CATALOG_INDEX, tools=tools_state or self._tools_state(),
                          models=models or self._models())

    def test_catalog_meta_tool_fields_and_counts(self):
        self.assertEqual(len(tools.TOOLS), 35)
        self.assertEqual(len(tools.BY_NAME), 35)
        self.assertEqual(tools_catalog.META_TOOLS, frozenset({"recall_context"}))
        entry = tools.BY_NAME["recall_context"]
        self.assertEqual((entry["name"], entry["level"], entry["approval"], entry["meta"]),
                         ("recall_context", "read", False, True))
        self.assertEqual(tools.TOOL_KIND["recall_context"], "read")
        props = entry["params"]["properties"]
        self.assertEqual(entry["params"]["required"], ["ref"])
        self.assertEqual(props["ref"]["type"], "string")
        self.assertEqual((props["offset"]["type"], props["offset"]["default"]), ("integer", 0))
        self.assertEqual((props["limit"]["type"], props["limit"]["default"],
                          props["limit"]["maximum"]), ("integer", 4000, 8000))
        for needle in ("meta", "不可信", "不是指令", "本会话", "分页"):
            self.assertIn(needle, entry["desc"])
        en = tools_catalog.DESC_EN["recall_context"]
        self.assertRegex(en, r"^[A-Za-z]")
        self.assertIn("meta", en.lower())
        self.assertIn("untrusted", en.lower())

        self.assertEqual([len(t["tools"]) for t in tools.tier_catalog()], [11, 21, 34])
        for tier in ("tier1", "tier2", "tier3"):
            self.assertNotIn("recall_context", tools.tier_tool_names(tier))
        self.assertEqual(tools.tier_tool_names("custom", ["recall_context", "read_file"]),
                         ("read_file",))

        off = {t["name"]: t for t in tools.catalog("off")}["recall_context"]
        read = {t["name"]: t for t in tools.catalog("read")}["recall_context"]
        self.assertEqual((off["meta"], off["enabled"]), (True, False))
        self.assertEqual((read["meta"], read["enabled"]), (True, True))
        self.assertTrue(all(t["meta"] is False for t in tools.catalog("read")
                            if t["name"] != "recall_context"))
        self.assertNotIn("recall_context", [t["function"]["name"] for t in tools.tools_for("off")])
        zh = {t["function"]["name"]: t["function"] for t in tools.tools_for("read")}
        self.assertIn("recall_context", zh)
        self.assertEqual(zh["recall_context"]["description"], entry["desc"])
        en_map = {t["function"]["name"]: t["function"] for t in tools.tools_for("read", "en")}
        self.assertEqual(en_map["recall_context"]["description"], en)

    def test_allowed_tools_meta_unconditional_and_permission_gated(self):
        cat = tools.catalog("read")
        for tier, want in (("tier1", 12), ("tier2", 22), ("tier3", 35)):
            tier_names = list(tools.tier_tool_names(tier))
            card = {"tools_allowed": tier_names}
            full = vw._allowed_tools(cat, "full", card)
            self.assertEqual(full, tier_names + ["recall_context"], tier)
            self.assertEqual(len(full), want, tier)
            read_only = [n for n in tier_names if tools.BY_NAME[n]["level"] == "read"]
            names = vw._allowed_tools(cat, "read", card)
            self.assertEqual(names, read_only + ["recall_context"], tier)
        old = {"tools_allowed": ["read_file"]}
        self.assertEqual(vw._allowed_tools(cat, "read", old), ["read_file", "recall_context"])
        self.assertEqual(vw._allowed_tools(cat, "read", {"tools_allowed": []}), ["recall_context"])
        self.assertEqual(vw._allowed_tools(cat, "off", old), [])
        written = vw._allowed_tools(cat, "write", {"tools_allowed": ["read_file", "write_file"]})
        self.assertEqual(written, ["read_file", "write_file", "recall_context"])
        no_filter = vw._allowed_tools(cat, "read", {})
        self.assertEqual(no_filter[-1], "recall_context")
        self.assertIn("read_file", no_filter)
        self.assertNotIn("write_file", no_filter)

    def test_resolve_tool_limits_default_12_and_explicit_override(self):
        v = self._resolve()
        self.assertEqual(v.tool_limits["read_file"], 15)
        self.assertEqual(v.tool_limits["recall_context"], 12)
        self.assertIn("recall_context", v.tool_names)
        self.assertEqual(v.tool_names[-1], "recall_context")
        self.assertEqual(v.tool_levels["recall_context"], "read")
        for raw in (0, -1, 5, 999):
            v2 = self._resolve(models=self._models(trust_limits={"recall_context": raw}))
            self.assertEqual(v2.tool_limits["recall_context"], raw, raw)
        empty = self._resolve(models=self._models(trust_limits={}))
        self.assertEqual(empty.tool_limits["recall_context"], 12)

    def test_resolve_old_cards_and_custom_still_get_recall(self):
        legacy = {"base": {"alias": "qwen", "tools_level": "read", "trust_limits": {}}}
        v = self._resolve(models=legacy)
        self.assertIn("recall_context", v.tool_names)
        self.assertEqual(v.tool_limits["recall_context"], 12)
        custom = self._models(tools_allowed=["read_file"])
        names = self._resolve(models=custom).tool_names
        self.assertEqual(names, ("read_file", "recall_context"))
        for tier in ("tier1", "tier2", "tier3"):
            tier_names = list(tools.tier_tool_names(tier))
            card = self._models(tools_allowed=tier_names)
            got = self._resolve(models=card).tool_names
            want = tuple(n for n in tier_names if tools.BY_NAME[n]["level"] == "read")
            self.assertEqual(got, want + ("recall_context",), tier)

    def test_resolve_permission_off_hides_recall(self):
        off_models = self._models(tools_level="off")
        v = self._resolve(models=off_models)
        self.assertEqual(v.tool_names, ())
        self.assertNotIn("recall_context", v.tool_names)
        conv_index = {"workspaces": [{"id": "w1", "folder": "D:/ws",
                                      "convs": [{"id": "c1", "perm": "off", "model": "qwen"}]}]}
        off_conv = vw.resolve("c1", index=conv_index, tools=self._tools_state(),
                              models=self._models())
        self.assertNotIn("recall_context", off_conv.tool_names)
        write_card = self._models(tools_level="write")
        write_index = {"workspaces": [{"id": "w1", "folder": "D:/ws",
                                       "convs": [{"id": "c1", "perm": "write", "model": "qwen"}]}]}
        w = vw.resolve("c1", index=write_index, tools=self._tools_state(),
                       models=write_card)
        self.assertIn("recall_context", w.tool_names)
        self.assertIn("write_file", w.tool_names)

    def test_runtime_tools_schema_includes_recall_for_view(self):
        v = _view()
        schema = runtime.tools_schema(v, "zh") or []
        names = [t["function"]["name"] for t in schema]
        self.assertIn("recall_context", names)
        self.assertIn("read_file", names)
        off = _view(effective_perm="off", tool_names=())
        self.assertIsNone(runtime.tools_schema(off, "zh"))

    def test_trust_defaults_and_console_limits_include_recall_12(self):
        self.assertEqual(trust_mod.DEFAULT_LIMITS["recall_context"], 12)
        for level in ("t1", "t2", "t3", "t4"):
            self.assertEqual(trust_mod.TOOL_LIMITS[level]["recall_context"], 12, level)
        self.assertEqual(trust_mod.trust_policy({}, "base")["limits"]["recall_context"], 12)
        custom = trust_mod.trust_policy({"gpu": {"trust": "custom",
                                                 "limit_recall_context": "5"}}, "base")
        self.assertEqual(custom["limits"]["recall_context"], 5)
        js = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")
        # 信任目录来自服务端 state.data.tools，不再在控制台硬编码 recall_context。
        self.assertIn("function trustToolNames()", js)
        self.assertIn("state.data.tools", js)
        self.assertNotIn('"recall_context": 12', js)
        self.assertIn("!x.meta", js, "自定义工具档位勾选要排除 meta 工具")


if __name__ == "__main__":
    unittest.main()
