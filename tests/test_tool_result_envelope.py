# -*- coding: utf-8 -*-
"""工具结果信封：成功/失败/截断/写工具 changed、effect_hash、meta 与旧兼容。"""
import hashlib
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
from agent import executor as executor_mod  # noqa: E402
from agent.executor import Executor  # noqa: E402
from agent.view import SessionView  # noqa: E402
from core import todo as todo_mod  # noqa: E402
from core import tool_envelope  # noqa: E402

READ_LEVELS = {"read_file": "read", "list_dir": "read", "view_image": "read",
               "ask_user": "read", "recall_context": "read", "write_file": "write"}


def make_view(workspace, names, perm="write"):
    return SessionView(
        conv="c1", perm=perm, effective_perm=perm, workspace=str(workspace),
        workspace_note="", role="base", alias="m", max_tokens=100,
        tool_names=tuple(names), all_tools=tuple(names),
        tool_levels={name: READ_LEVELS.get(name, "write") for name in names},
    )


def tools_runner(payload):
    return tools.run(payload["name"], payload["args"], payload["level"], payload["workspace"])


def make_executor(workspace, runner, names=("read_file", "write_file"), **over):
    kwargs = dict(headless=True, allow_write=True, interactive=False,
                  runner=runner, context_archive_enabled=False)
    kwargs.update(over)
    return Executor(make_view(workspace, names), **kwargs)


class EnvelopeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tlh-envelope-"))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def test_read_only_envelope_and_stable_effect_hash(self):
        (self.ws / "note.txt").write_text("hello", encoding="utf-8")
        first = tools.run("read_file", {"path": "note.txt"}, "read", str(self.ws))
        second = tools.run("read_file", {"path": "note.txt"}, "read", str(self.ws))
        self.assertTrue(first["ok"])
        self.assertIs(first["changed"], False)
        self.assertEqual(len(first["effect_hash"]), 16)
        self.assertEqual(first["effect_hash"], second["effect_hash"])
        self.assertEqual(first["meta"]["tool"], "read_file")
        self.assertEqual(first["meta"]["status"], "ok")
        self.assertEqual(first["meta"]["changed_source"], "read_only")
        self.assertIs(first["meta"]["truncated"], False)
        self.assertIsInstance(first["meta"]["elapsed_ms"], int)
        self.assertIn("elapsed", first)
        self.assertIn("hello", first["output"])

    def test_write_envelope_reports_observed_change_and_state_effect_hash(self):
        result = tools.run("write_file", {"path": "new.txt", "content": "abc"},
                           "write", str(self.ws))
        self.assertTrue(result["ok"])
        self.assertIs(result["changed"], True)
        self.assertEqual(result["meta"]["changed_source"], "observed")
        self.assertEqual(result["meta"]["tool"], "write_file")
        self.assertEqual(len(result["effect_hash"]), 16)
        text_hash = hashlib.sha256(result["output"].encode("utf-8", "replace")).hexdigest()[:16]
        self.assertNotEqual(result["effect_hash"], text_hash, "写工具的哈希应来自写后状态")
        self.assertEqual((self.ws / "new.txt").read_text(encoding="utf-8"), "abc")
        self.assertIn("已写入", result["output"])

    def test_failed_write_envelope_is_explicit_and_never_claims_changed(self):
        (self.ws / "blocked").mkdir()
        result = tools.run("write_file", {"path": "blocked", "content": "x"},
                           "write", str(self.ws))
        self.assertFalse(result["ok"])
        self.assertIs(result["changed"], False)
        self.assertEqual(result["meta"]["status"], "error")
        self.assertEqual(result["meta"]["changed_source"], "failed")
        self.assertEqual(len(result["effect_hash"]), 16)
        self.assertFalse(result["meta"].get("observed_change", False))
        self.assertIn("目录", result["error"])
        self.assertTrue((self.ws / "blocked").is_dir())

    def test_truncated_output_marks_meta_and_keeps_text(self):
        (self.ws / "long.txt").write_text("x" * 20000, encoding="utf-8")
        result = tools.run("read_file", {"path": "long.txt"}, "read", str(self.ws))
        self.assertTrue(result["ok"])
        self.assertIs(result["meta"]["truncated"], True)
        self.assertIs(result["changed"], False)
        self.assertIn("已截断", result["output"])
        self.assertGreater(len(result["output"]), tools.MAX_OUTPUT)
        self.assertTrue(result["output"].startswith("long.txt"))

    def test_dict_result_identity_is_kept_while_envelope_is_added(self):
        raw = {"ok": True, "output": "清单：", "items": [], "version": 0}
        with mock.patch.object(todo_mod, "apply_action", return_value=raw):
            result = tools.run("todo_write", {"_conv": "c1", "action": "list"}, "read", "")
        self.assertIs(result, raw, "旧 dict 身份与 items/version 字段必须保留")
        self.assertIs(result["changed"], False)
        self.assertEqual(result["meta"]["tool"], "todo_write")
        self.assertEqual(result["meta"]["status"], "ok")
        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["effect_hash"]), 16)

    def test_todo_set_and_list_report_changed_from_result(self):
        with mock.patch.object(todo_mod, "_DIR", self.tmp / "todos"):
            changed = tools.run("todo_write", {"_conv": "c1", "action": "set",
                                               "items": [{"text": "x", "done": False}]},
                                "read", "")
            listed = tools.run("todo_write", {"_conv": "c1", "action": "list"}, "read", "")
        self.assertIs(changed["changed"], True)
        self.assertEqual(changed["meta"]["changed_source"], "derived")
        self.assertEqual(changed["version"], 1)
        self.assertIs(listed["changed"], False)
        self.assertEqual(listed["meta"]["changed_source"], "read_only")

    def test_executor_forwards_write_envelope(self):
        ex = make_executor(self.ws, tools_runner)
        outcome = ex.run("write_file", {"path": "ex.txt", "content": "hi"})
        self.assertTrue(outcome.ok)
        self.assertIs(outcome.changed, True)
        self.assertEqual(len(outcome.effect_hash), 16)
        self.assertEqual(outcome.meta["tool"], "write_file")
        self.assertEqual(outcome.meta["status"], "ok")
        self.assertEqual(outcome.meta["changed_source"], "observed")
        self.assertIs(outcome.meta["truncated"], False)
        self.assertTrue((self.ws / "ex.txt").is_file())

    def test_executor_defaults_read_only_false_but_does_not_guess_write(self):
        ex = make_executor(self.ws, lambda payload: {"ok": True, "output": "x"},
                           names=("read_file", "write_file"))
        read = ex.run("read_file", {})
        self.assertTrue(read.ok)
        self.assertIs(read.changed, False)
        self.assertEqual(read.meta["changed_source"], "default")
        write = ex.run("write_file", {})
        self.assertTrue(write.ok)
        self.assertIsNone(write.changed, "没有前后状态证据时不能猜 changed=True")

    def test_executor_failure_forwards_meta_and_marks_error(self):
        def runner(payload):
            return {"ok": False, "error": "boom", "hint": "try",
                    "meta": {"elapsed_ms": 7, "changed_source": "failed"}}

        ex = make_executor(self.ws, runner, names=("write_file",))
        outcome = ex.run("write_file", {})
        self.assertFalse(outcome.ok)
        self.assertIs(outcome.changed, False)
        self.assertEqual(outcome.meta["tool"], "write_file")
        self.assertEqual(outcome.meta["status"], "error")
        self.assertEqual(outcome.meta["elapsed_ms"], 7)
        self.assertEqual(outcome.meta["changed_source"], "failed")
        self.assertIs(outcome.meta["truncated"], False)
        self.assertIn("❌ write_file 失败：boom", outcome.output)
        self.assertIn("提示：try", outcome.output)

    def test_executor_truncation_meta(self):
        ex = make_executor(self.ws, lambda payload: {"ok": True, "output": "x" * 9000},
                           names=("read_file",))
        outcome = ex.run("read_file", {})
        self.assertTrue(outcome.truncated)
        self.assertIs(outcome.meta["truncated"], True)
        self.assertEqual(outcome.meta["tool"], "read_file")
        self.assertTrue(outcome.output.endswith(executor_mod.TRUNCATE_NOTE))
        self.assertEqual(len(outcome.output),
                         executor_mod.TOOL_CAP + len(executor_mod.TRUNCATE_NOTE))
        self.assertIs(outcome.changed, False)

    def test_executor_pending_approval_envelope(self):
        def requester(conv, name, args, level, role, workspace, **kwargs):
            return {"ticket": "t1", "expires_at": int(time.time()) + 60}

        ex = make_executor(
            self.ws, lambda payload: {"ok": True, "output": "x"},
            names=("write_file",), interactive=True, allow_write=True,
            precheck=lambda *a, **k: {"needs_confirm": True, "reason": "写文件"},
            requester=requester)
        outcome = ex.run("write_file", {"path": "a.txt", "content": "x"})
        self.assertIsNotNone(outcome.pending)
        self.assertFalse(outcome.ok)
        self.assertIs(outcome.changed, False)
        self.assertEqual(outcome.meta["status"], "pending")
        self.assertEqual(outcome.meta["pending_kind"], "approval")
        self.assertEqual(outcome.meta["tool"], "write_file")
        self.assertEqual(outcome.meta["changed_source"], "not_executed")

    def test_executor_pending_ask_envelope(self):
        def ask_requester(conv, question, options):
            return {"ok": True, "ticket": "q1", "expires_at": int(time.time()) + 60}

        ex = make_executor(
            self.ws, lambda payload: {"ok": True, "output": "x"},
            names=("ask_user",), interactive=True, ask_requester=ask_requester)
        outcome = ex.run("ask_user", {"question": "是否继续？"})
        self.assertIsNotNone(outcome.pending)
        self.assertIs(outcome.changed, False)
        self.assertEqual(outcome.meta["status"], "pending")
        self.assertEqual(outcome.meta["pending_kind"], "ask")
        self.assertEqual(outcome.meta["tool"], "ask_user")

    def test_executor_archive_ref_is_exposed_in_meta(self):
        view = make_view(self.ws, ("read_file",))
        with mock.patch.object(executor_mod.context_archive, "ARCHIVE_MIN_CHARS", 1), \
             mock.patch.object(executor_mod.context_archive, "archive_text",
                               return_value="ctx_ref_1") as archive_text, \
             mock.patch.object(executor_mod.context_archive, "preview_block",
                               return_value="（预览）"):
            ex = Executor(view, headless=True,
                          runner=lambda payload: {"ok": True, "output": "x" * 50},
                          context_archive_enabled=True)
            outcome = ex.run("read_file", {})
        self.assertTrue(archive_text.called)
        self.assertEqual(outcome.archive_ref, "ctx_ref_1")
        self.assertEqual(outcome.meta["archive_ref"], "ctx_ref_1")
        self.assertEqual(outcome.output, "（预览）")
        self.assertIs(outcome.changed, False)

    def test_executor_recall_success_envelope(self):
        with mock.patch.object(executor_mod.context_recall, "handle",
                               return_value=(True, "归档正文")):
            ex = make_executor(self.ws, tools_runner, names=("recall_context",))
            outcome = ex.run("recall_context", {"ref": "ctx_x"})
        self.assertTrue(outcome.ok)
        self.assertIs(outcome.changed, False)
        self.assertEqual(outcome.effect_hash, tool_envelope.digest_text("归档正文"))
        self.assertEqual(outcome.meta["tool"], "recall_context")
        self.assertEqual(outcome.meta["changed_source"], "read_only")


if __name__ == "__main__":
    unittest.main()
