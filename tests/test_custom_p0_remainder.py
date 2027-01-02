# -*- coding: utf-8 -*-
"""自定义工具 P0 剩余：writes 快照/产物边界与卡片显式启用。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import modelcards_fields  # noqa: E402
import modelcards_build  # noqa: E402
import tools_catalog  # noqa: E402
import tool_surface_admin as admin  # noqa: E402
from agent import prompt  # noqa: E402
from agent import view as vw  # noqa: E402
from core import checkpoints, custom_tools_exec as ex  # noqa: E402
from core import dynamic_exec as de  # noqa: E402
from core import source_runtime, tool_metadata, tool_surface  # noqa: E402
from core.custom_tools import CustomToolStore  # noqa: E402

WRITER = (
    "import json, sys\n"
    "from pathlib import Path\n"
    "args = json.load(sys.stdin)\n"
    "Path(args['path']).write_text(args.get('content', 'new'), encoding='utf-8')\n"
    "print('written')\n"
)
FAIL_WRITER = (
    "import json, sys\n"
    "from pathlib import Path\n"
    "args = json.load(sys.stdin)\n"
    "Path(args['path']).write_text('broken', encoding='utf-8')\n"
    "sys.stderr.write('boom\\n')\n"
    "sys.exit(2)\n"
)


class LocalWorker:
    """替代 sandbox.run_tool('run_python')，在本机子进程执行同一份运行器源码。"""

    def __init__(self):
        self.calls = []

    def __call__(self, name, args, workspace, permission, **kwargs):
        self.calls.append({"name": name, "args": dict(args), "workspace": workspace,
                           "permission": permission, "kwargs": dict(kwargs)})
        if name != "run_python":
            raise AssertionError(f"unexpected host tool: {name}")
        if permission != "full":
            raise AssertionError(f"unexpected permission: {permission}")
        fd, path = tempfile.mkstemp(suffix=".py", prefix="ct-p0-worker-")
        os.close(fd)
        try:
            Path(path).write_bytes(args["code"].encode("utf-8"))
            proc = subprocess.run(
                [sys.executable, "-I", path], cwd=workspace,
                capture_output=True, timeout=60)
            text = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
            return {"ok": True, "tool": "run_python",
                    "output": f"exit={proc.returncode}\n" + text, "elapsed": 0.01}
        finally:
            os.unlink(path)


class WritesTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ct-p0-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "custom-tools"
        self.workspace = self.base / "ws"
        self.workspace.mkdir()
        self.store = CustomToolStore(root=self.root)
        self.worker = LocalWorker()
        patcher = mock.patch.object(ex.sandbox, "run_tool", side_effect=self.worker)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cp_dir = self.base / "checkpoints"
        cp_patch = mock.patch.object(checkpoints, "checkpoints_dir",
                                     return_value=self.cp_dir)
        cp_patch.start()
        self.addCleanup(cp_patch.stop)

    def create(self, name, code, **extra):
        payload = {"name": name, "description": f"{name} 测试工具",
                   "form": [{"name": "path", "type": "text", "required": True}]}
        payload.update(extra)
        return self.store.create(payload, code)

    def run_tool(self, name, args, **kwargs):
        return ex.run_custom_tool(name, args, str(self.workspace),
                                  store=self.store, **kwargs)

    def test_snapshot_before_write_and_undo_restores(self):
        self.create("writer", WRITER, writes={"params": ["path"], "snapshot": True})
        (self.workspace / "note.txt").write_text("old", encoding="utf-8")
        result = self.run_tool("writer", {"path": "note.txt", "content": "new"}, conv="c1")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["snapshot"]["status"], "created")
        self.assertEqual(result["artifacts"], ["note.txt"])
        self.assertTrue(result["changed"])
        self.assertEqual((self.workspace / "note.txt").read_text(encoding="utf-8"), "new")
        listed = checkpoints.list_checkpoints(str(self.workspace), "c1")
        self.assertEqual(len(listed), 1)
        restored = checkpoints.undo(str(self.workspace), "c1", listed[0]["id"])
        self.assertTrue(restored.get("ok"), restored)
        self.assertEqual((self.workspace / "note.txt").read_text(encoding="utf-8"), "old")

    def test_snapshot_failure_refuses_execution(self):
        self.create("writer", WRITER, writes={"params": ["path"], "snapshot": True})
        (self.workspace / "note.txt").write_text("old", encoding="utf-8")
        with mock.patch.object(checkpoints, "snapshot_paths",
                               return_value={"ok": False, "error": "disk full"}):
            result = self.run_tool("writer", {"path": "note.txt", "content": "new"}, conv="c1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "snapshot_failed")
        self.assertIn("disk full", result["error"])
        self.assertEqual(self.worker.calls, [])
        self.assertEqual((self.workspace / "note.txt").read_text(encoding="utf-8"), "old")
        self.assertEqual(result["artifacts"], [])

    def test_declared_target_outside_workspace_is_rejected_for_snapshot(self):
        self.create("declared", "print('ok')\n",
                    writes={"params": ["path"], "snapshot": True})
        outside = self.base / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        for raw in ("../outside.txt", str(outside)):
            with self.subTest(raw=raw):
                result = self.run_tool("declared", {"path": raw}, conv="c1")
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["snapshot"]["status"], "no_targets")
                self.assertEqual(result["artifacts"], [])
                self.assertEqual(outside.read_text(encoding="utf-8"), "keep")
        self.assertEqual(checkpoints.list_checkpoints(str(self.workspace), "c1"), [])

    def test_write_params_are_reported_without_snapshot_request(self):
        self.create("plainwriter", WRITER, writes={"params": ["path"], "snapshot": False})
        (self.workspace / "note.txt").write_text("old", encoding="utf-8")
        result = self.run_tool("plainwriter", {"path": "note.txt", "content": "new"}, conv="c1")
        self.assertTrue(result["ok"], result)
        self.assertNotIn("snapshot", result)
        self.assertEqual(result["artifacts"], ["note.txt"])
        self.assertTrue(result["changed"])
        self.assertEqual(checkpoints.list_checkpoints(str(self.workspace), "c1"), [])

    def test_failed_call_reports_no_artifacts_but_keeps_snapshot(self):
        self.create("failwriter", FAIL_WRITER,
                    writes={"params": ["path"], "snapshot": True})
        (self.workspace / "note.txt").write_text("old", encoding="utf-8")
        result = self.run_tool("failwriter", {"path": "note.txt"}, conv="c1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "nonzero_exit")
        self.assertEqual(result["artifacts"], [])
        self.assertFalse(result["changed"])
        self.assertEqual(result["snapshot"]["status"], "created")
        self.assertEqual((self.workspace / "note.txt").read_text(encoding="utf-8"), "broken")

    def test_trial_run_never_claims_a_snapshot(self):
        self.create("trialwriter", WRITER, writes={"params": ["path"], "snapshot": True})
        (self.workspace / "note.txt").write_text("old", encoding="utf-8")
        result = ex.trial_run("trialwriter", {"path": "note.txt", "content": "new"},
                              str(self.workspace), store=self.store)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["snapshot"]["status"], "skipped_trial")
        self.assertEqual(checkpoints.list_checkpoints(str(self.workspace), "c1"), [])

    def test_dynamic_facade_passes_conv_and_reports_artifacts(self):
        fake = {"ok": True, "tool": "custom_writer", "stdout": "done", "stderr": "",
                "exit_code": 0, "elapsed_ms": 5, "truncated": False, "audit": {"x": 1},
                "artifacts": ["notes/out.txt"],
                "snapshot": {"requested": True, "status": "created", "id": "cp-1"},
                "changed": True}
        with mock.patch.object(source_runtime, "custom_store", return_value=object()), \
                mock.patch.object(ex, "run_custom_tool", return_value=fake) as run:
            out = de.run("custom_writer", {"path": "notes/out.txt"}, "ws", "full", conv="c1")
        self.assertTrue(out["ok"])
        self.assertEqual(run.call_args.kwargs["conv"], "c1")
        self.assertIn("[产物] notes/out.txt", out["output"])
        self.assertEqual(out["meta"]["artifacts"], ["notes/out.txt"])
        self.assertEqual(out["meta"]["snapshot"]["id"], "cp-1")
        self.assertTrue(out["meta"]["mutating"])
        self.assertTrue(out["changed"])

    def test_dynamic_tools_are_not_reported_read_only(self):
        self.assertTrue(tool_metadata.mutates_call("custom_x", {}))
        self.assertTrue(tool_metadata.mutates_call("mcp__srv__x", {}))
        self.assertIsNone(tool_metadata.default_changed("custom_x", {}))
        self.assertIsNone(tool_metadata.default_changed("mcp__srv__x", {}))


class CardExplicitEnableTestCase(unittest.TestCase):
    def setUp(self):
        self.records = [
            {"name": "write_file", "source": "tlh", "level": "full",
             "tags": {"standard": 1, "office": 1, "code": 1}},
            {"name": "custom_std", "source": "tlh", "level": "full", "origin": "user",
             "tags": {"standard": 1, "code": 2}},
            {"name": "custom_office", "source": "tlh", "level": "full", "origin": "user",
             "tags": {"office": 1}},
        ]

    def names(self, card, perm="full"):
        return tool_surface.resolve_tool_surface(card, perm, self.records).tool_names

    def test_standard_office_code_require_explicit_extra(self):
        base = {"source": "tlh", "trust": "t2", "permission": "full"}
        self.assertEqual(self.names({**base, "mode": "standard", "tier": "tier1"}), ("write_file",))
        self.assertEqual(
            self.names({**base, "mode": "standard", "tier": "tier1",
                        "extra_custom_tools": ["custom_std", "custom_office"]}),
            ("write_file", "custom_std"))
        self.assertEqual(
            self.names({**base, "mode": "office", "tier": "tier3",
                        "extra_custom_tools": ["custom_std"]}),
            ("write_file",))
        self.assertEqual(
            self.names({**base, "mode": "code", "tier": "tier1",
                        "extra_custom_tools": ["custom_std"]}),
            ("write_file",))
        self.assertEqual(
            self.names({**base, "mode": "code", "tier": "tier2",
                        "extra_custom_tools": ["custom_std"]}),
            ("write_file", "custom_std"))

    def test_custom_mode_keeps_old_selection_and_ignores_extra(self):
        base = {"source": "tlh", "mode": "custom", "tier": "tier1",
                "trust": "t2", "permission": "full"}
        self.assertEqual(self.names({**base, "custom_tools": ["custom_std"]}),
                         ("custom_std",))
        self.assertEqual(self.names({**base, "custom_tools": [],
                                     "extra_custom_tools": ["custom_std"]}), ())

    def test_extra_cannot_override_builtin_tools(self):
        names = self.names({"source": "tlh", "mode": "standard", "tier": "tier1",
                            "trust": "t2", "permission": "full",
                            "extra_custom_tools": ["write_file"]})
        self.assertEqual(names.count("write_file"), 1)

    def test_view_and_signature_include_explicit_extra(self):
        index = {"workspaces": [{"folder": "D:/ws", "convs": [
            {"id": "c1", "perm": "full", "model": "qwen"}]}]}
        tool_state = {"level": "full", "workspace": "D:/ws", "workspace_note": "",
                      "max_rounds": 8, "tools": self.records}
        dims = {"source": "tlh", "mode": "standard", "tier": "tier1",
                "trust": "t2", "permission": "full", "custom_tools": []}
        card = {"tools_level": "full", "max_tokens": 4096,
                "tool_dims": {**dims, "extra_custom_tools": ["custom_std"]}}
        view = vw.resolve("c1", index=index, tools=tool_state,
                          models={"base": {"alias": "qwen", **card}}, active="base")
        self.assertIn("custom_std", view.tool_names)
        sig_on = prompt.permission_signature(view.perm, view.tool_names)
        card_off = {"tools_level": "full", "max_tokens": 4096,
                    "tool_dims": {**dims, "extra_custom_tools": []}}
        view_off = vw.resolve("c1", index=index, tools=tool_state,
                              models={"base": {"alias": "qwen", **card_off}},
                              active="base")
        self.assertNotIn("custom_std", view_off.tool_names)
        self.assertNotEqual(sig_on, prompt.permission_signature(view_off.perm, view_off.tool_names))

    def test_read_side_produces_field_and_tools_allowed(self):
        values = {"gpu": {"tools_mode": "standard", "tools_tier": "tier1",
                          "tools_level": "full", "tools_custom_extra": "custom_std"}}
        custom = {"name": "custom_std", "source": "tlh", "level": "full",
                  "origin": "user", "tags": {"standard": 1}}
        with mock.patch.object(modelcards_fields, "surface_records",
                               return_value=tools_catalog.surface_records()), \
                mock.patch.object(source_runtime, "external_records", return_value=[custom]):
            fields = modelcards_build._tools_tier_fields(
                values, "gpu", {"experts": 0}, 5800000000, "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(fields["tools_custom_extra"], ["custom_std"])
        self.assertEqual(fields["tool_dims"]["extra_custom_tools"], ["custom_std"])
        self.assertIn("custom_std", fields["tools_allowed"])
        self.assertIn("write_file", fields["tools_allowed"])
        values_off = {"gpu": {"tools_mode": "standard", "tools_tier": "tier1",
                              "tools_level": "full"}}
        with mock.patch.object(modelcards_fields, "surface_records",
                               return_value=tools_catalog.surface_records()), \
                mock.patch.object(source_runtime, "external_records", return_value=[custom]):
            off = modelcards_build._tools_tier_fields(
                values_off, "gpu", {"experts": 0}, 5800000000, "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(off["tools_custom_extra"], [])
        self.assertNotIn("custom_std", off["tools_allowed"])

    def test_save_preview_and_set_trust_accept_extra_field(self):
        update = {}
        self.assertTrue(admin.apply_surface_fields(
            {"tools_custom_extra": "custom_std, custom_office, custom_std"}, update))
        self.assertEqual(update["tools_custom_extra"], "custom_std,custom_office")
        for bad in ("write_file", ["custom_ok", "read_file"]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    admin.apply_surface_fields({"tools_custom_extra": bad}, {})
        custom = {"name": "custom_std", "source": "tlh", "level": "full",
                  "origin": "user", "tags": {"standard": 1}}
        card = {"tool_dims": {"source": "tlh", "mode": "standard", "tier": "tier1",
                              "trust": "t2", "permission": "full",
                              "custom_tools": [], "extra_custom_tools": []}}
        with mock.patch.object(admin, "parse_conf", return_value={}), \
                mock.patch.object(admin, "all_roles", return_value={"base": {}}), \
                mock.patch.object(admin, "build_models", return_value={"base": card}), \
                mock.patch.object(admin.tools_catalog, "surface_records",
                                  return_value=tools_catalog.surface_records()), \
                mock.patch.object(source_runtime, "external_records", return_value=[custom]):
            preview = admin.preview_tool_surface(
                {"model": "base", "tools_custom_extra": ["custom_std"]})
        self.assertIn("custom_std", preview["tool_names"])
        self.assertEqual(preview["tool_dims"]["extra_custom_tools"], ["custom_std"])
        values = {"model": {"model": "m.gguf"}, "gpu": {}, "models": {"active": "base"}}
        with mock.patch.object(ctl, "parse_conf", return_value=values), \
                mock.patch.object(ctl, "all_roles", return_value=["base"]), \
                mock.patch.object(ctl, "backup_conf"), \
                mock.patch.object(ctl, "update_conf") as upd, \
                mock.patch.object(ctl, "trust_policy", return_value={}), \
                mock.patch.object(ctl, "log"):
            res = ctl.set_trust({"model": "base", "tools_source": "tlh",
                                 "tools_mode": "standard", "tools_tier": "tier1",
                                 "tools_custom_extra": ["custom_std"]})
        self.assertTrue(res["ok"])
        self.assertEqual(upd.call_args[0][0]["gpu"]["tools_custom_extra"], "custom_std")

    def test_ui_guards_and_new_controls_are_wired(self):
        ui = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        surface = (ROOT / "panel" / "assets" / "ui" / "tool-surface.js").read_text(encoding="utf-8")
        matrix = (ROOT / "panel" / "assets" / "ui" / "trust-matrix.js").read_text(encoding="utf-8")
        render = (ROOT / "panel" / "assets" / "ui" / "render-card.js").read_text(encoding="utf-8")
        my_tools = (ROOT / "panel" / "assets" / "ui" / "my-tools.js").read_text(encoding="utf-8")
        for needle in ("tsExtraCustomBox", "tsExtraCustomSummary", "tsExtraCustomPick",
                       "tsExtraCustomTools"):
            self.assertIn('id="%s"' % needle, ui, needle)
        for needle in ("tools_custom_extra", "extra_custom_tools", "tsOpenExtraPicker",
                       "tsApplyExtraSelection", "customCandidates"):
            self.assertIn(needle, surface, needle)
        self.assertIn("tools_custom_extra: d.extra_custom_tools", surface)
        self.assertIn("tools_custom_extra: surfaceCtl.extraCustomTools()", render)
        self.assertIn("extra_custom_tools", matrix)
        self.assertIn("suggestedText", my_tools)


class NodeGuardTestCase(unittest.TestCase):
    def test_node_tests(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node 不在 PATH，跳过 Node 测试")
        for rel in ("tests/js/tool_picker.test.cjs", "tests/js/custom_tools_p0.test.cjs"):
            proc = subprocess.run([node, str(ROOT / rel)], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(proc.returncode, 0, rel + "\n" + proc.stdout + proc.stderr)
            self.assertIn("全部通过", proc.stdout, rel)


if __name__ == "__main__":
    unittest.main()
