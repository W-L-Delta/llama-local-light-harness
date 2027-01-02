# -*- coding: utf-8 -*-
"""P0 资产接口测试：自定义工具与组件路由。

使用 fake handler + tmp 根目录：不联网、不执行真实工具代码、不启动进程；
自定义工具试运行一律 mock ``custom_tools_exec.trial_run``。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_p0_assets as assets  # noqa: E402
from core.component_errors import DownloadTooLarge  # noqa: E402
from core.component_model import detect_platform  # noqa: E402
from core.custom_tools import CustomToolStore  # noqa: E402
from core.custom_tools_schema import CustomToolError  # noqa: E402


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None
        self.kind = ""

    def _json(self, payload, status=200, extra=None):
        self.kind = "json"
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400):
        self.kind = "error"
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


def tool_payload(name="hello"):
    return {
        "name": name,
        "display_name": "Greeter",
        "description": "Greet someone by name",
        "params": {
            "type": "object",
            "properties": {"who": {"type": "string"}},
            "required": ["who"],
        },
        "code": "import json, sys\nargs = json.load(sys.stdin)\nprint(args.get('who', ''))\n",
        "timeout_ms": 5000,
    }


def component_index(cid, platform, arch, versions=("1.0.0", "2.0.0", "3.0.0")):
    variant = {
        "installType": "link-only",
        "platform": platform,
        "arch": arch,
        "entry": "tool.exe",
        "files": ["tool.exe"],
    }
    return {
        "schemaVersion": 1,
        "components": [{
            "id": cid,
            "name": "Demo",
            "category": "mcp",
            "versions": [{"version": version, "variants": {"local": dict(variant)}}
                         for version in versions],
            "recommended": {"version": versions[-1], "variant": "local"},
        }],
    }


class ToolRouteCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="p0-tools-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.store_root = self.tmp / "custom-tools"
        patcher = mock.patch.object(assets, "STORE_ROOT", str(self.store_root))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.workspace = self.tmp / "ws"
        self.workspace.mkdir()
        self.A = SimpleNamespace(
            DATA_DIR=self.tmp,
            load_sessions=lambda: {
                "settings": {"rootWorkspace": str(self.workspace)},
                "workspaces": [{"id": "w1", "folder": str(self.workspace)}],
            },
        )

    def call(self, fn, payload=None, A=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload if payload is not None else {}, A or self.A)
        return handler.status, handler.payload

    def create_tool(self, name="hello"):
        status, body = self.call(assets.post_p0_tools_create, tool_payload(name))
        self.assertEqual(status, 201, body)
        return body["tool"]

    # ---- 列表 / 详情 ----
    def test_list_reports_empty_root_and_counts(self):
        status, body = self.call(assets.post_p0_tools_list)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertFalse(body["exists"])
        self.assertEqual(body["tools"], [])
        self.assertEqual(body["counts"]["total"], 0)

    def test_create_then_list_and_detail_hide_source(self):
        tool = self.create_tool()
        self.assertEqual(tool["name"], "custom_hello")
        self.assertEqual(tool["status"], "ready")
        self.assertTrue(tool["enabled"])
        self.assertEqual(tool["schema_stats"]["properties"], 1)
        self.assertEqual(tool["schema_stats"]["required"], 1)
        self.assertGreater(tool["schema_stats"]["estimated_tokens"], 0)
        self.assertNotIn("source_code", tool)
        self.assertNotIn("path", tool)
        self.assertNotIn("parameters", tool)

        status, body = self.call(assets.post_p0_tools_list)
        self.assertEqual(status, 200)
        self.assertEqual([item["name"] for item in body["tools"]], ["custom_hello"])
        self.assertEqual(body["counts"]["enabled"], 1)
        self.assertNotIn("source_code", body["tools"][0])

        status, body = self.call(assets.post_p0_tools_get, {"name": "custom_hello"})
        self.assertEqual(status, 200)
        self.assertNotIn("source_code", body["tool"])
        self.assertEqual(body["tool"]["description"], "Greet someone by name")

        status, body = self.call(assets.post_p0_tools_get,
                                 {"name": "custom_hello", "include_source": True})
        self.assertEqual(status, 200)
        self.assertIn("json.load", body["tool"]["source_code"])

    def test_get_unknown_tool_returns_404(self):
        status, body = self.call(assets.post_p0_tools_get, {"name": "custom_missing"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "not_found")

    # ---- 管理辅助：打开工具文件夹（只接受工具名，不接收路径） ----
    def test_open_folder_launches_only_the_scanned_tool_directory(self):
        self.create_tool()
        with mock.patch.object(assets, "_open_tool_folder") as opener:
            status, body = self.call(assets.post_p0_tools_open_folder,
                                     {"name": "custom_hello"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["name"], "custom_hello")
        self.assertEqual(body["slug"], "hello")
        opener.assert_called_once()
        self.assertEqual(Path(opener.call_args.args[0]), (self.store_root / "hello").resolve())

    def test_open_folder_rejects_unknown_broken_and_bad_names(self):
        with mock.patch.object(assets, "_open_tool_folder") as opener:
            status, body = self.call(assets.post_p0_tools_open_folder,
                                     {"name": "custom_missing"})
            self.assertEqual(status, 404, body)
            self.assertEqual(body["code"], "not_found")
            status, body = self.call(assets.post_p0_tools_open_folder,
                                     {"name": "../outside"})
            self.assertEqual(status, 400, body)
            self.assertIn(body["field"], ("name", "slug"))
            broken = self.store_root / "broken"
            broken.mkdir(parents=True)
            (broken / "tool.json").write_text("{not json", encoding="utf-8")
            (broken / "tool.py").write_text("print('x')\n", encoding="utf-8")
            status, body = self.call(assets.post_p0_tools_open_folder,
                                     {"name": "custom_broken"})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["code"], "invalid_tool")
        opener.assert_not_called()

    def test_open_folder_reports_launcher_failure(self):
        self.create_tool()
        with mock.patch.object(assets, "_open_tool_folder",
                               side_effect=OSError("no file manager")):
            status, body = self.call(assets.post_p0_tools_open_folder,
                                     {"name": "custom_hello"})
        self.assertEqual(status, 500)
        self.assertEqual(body["code"], "open_failed")
        self.assertIn("no file manager", body["error"])

    # ---- 前端表单字段：form_items 创建/更新与后端期望一致 ----
    def test_create_and_update_accept_form_items_and_trim_writes(self):
        payload = {
            "name": "formtool",
            "description": "表单创建",
            "permission": "full",
            "form_items": [
                {"name": "text", "type": "text", "required": True, "description": "文本"},
                {"name": "path", "type": "text", "required": False, "description": ""},
            ],
            "writes": {"params": ["path"], "snapshot": True},
            "code": "import json, sys\nprint(json.dumps(json.load(sys.stdin)))\n",
        }
        status, body = self.call(assets.post_p0_tools_create, payload)
        self.assertEqual(status, 201, body)
        tool = body["tool"]
        self.assertEqual(tool["params"]["properties"]["text"]["type"], "string")
        self.assertEqual(tool["params"]["required"], ["text"])
        self.assertEqual(tool["writes"], {"params": ["path"], "snapshot": True})
        self.assertEqual(tool["permission"], "full")
        # 更新只给 form_items：后端生成 schema，并把已不存在的写入参数剔除（快照开关保留）。
        status, body = self.call(assets.post_p0_tools_update, {
            "name": "custom_formtool",
            "form_items": [
                {"name": "text", "type": "text", "required": True, "description": "文本"},
            ],
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["tool"]["writes"], {"params": [], "snapshot": True})
        self.assertEqual(list(body["tool"]["params"]["properties"]), ["text"])

    def test_list_surfaces_scan_errors_for_broken_tool(self):
        broken = self.store_root / "broken"
        broken.mkdir(parents=True)
        (broken / "tool.json").write_text("{not json", encoding="utf-8")
        (broken / "tool.py").write_text("print('x')\n", encoding="utf-8")
        status, body = self.call(assets.post_p0_tools_list)
        self.assertEqual(status, 200)
        self.assertEqual(body["counts"]["error"], 1)
        self.assertEqual(body["errors"][0]["slug"], "broken")
        self.assertIn("tool.json", json.dumps(body["errors"], ensure_ascii=False))
        self.assertEqual(body["tools"], [])

        status, body = self.call(assets.post_p0_tools_get,
                                 {"name": "broken", "include_source": True})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "invalid_tool")
        self.assertIn("print('x')", body["source_code"])

    # ---- 创建校验 ----
    def test_create_duplicate_returns_409(self):
        self.create_tool()
        status, body = self.call(assets.post_p0_tools_create, tool_payload())
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "already_exists")

    def test_create_invalid_name_returns_400(self):
        payload = tool_payload("Bad Name")
        status, body = self.call(assets.post_p0_tools_create, payload)
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertIn(body["field"], ("name", "slug"))

    def test_create_oversized_code_returns_413(self):
        payload = tool_payload()
        payload["code"] = "print('" + "x" * 64 + "')\n"
        with mock.patch.object(assets, "MAX_CODE_BYTES", 16):
            status, body = self.call(assets.post_p0_tools_create, payload)
        self.assertEqual(status, 413)
        self.assertEqual(body["code"], "payload_too_large")

    def test_create_oversized_manifest_returns_413(self):
        payload = tool_payload()
        payload["description"] = "d" * 200
        with mock.patch.object(assets, "MAX_MANIFEST_BYTES", 32):
            status, body = self.call(assets.post_p0_tools_create, payload)
        self.assertEqual(status, 413)
        self.assertEqual(body["code"], "payload_too_large")

    # ---- 更新 / 启停 / 删除 ----
    def test_update_changes_fields_and_bumps_version(self):
        self.create_tool()
        status, body = self.call(assets.post_p0_tools_update, {
            "name": "custom_hello",
            "display_name": "Greeter 2",
            "description": "Greet someone by name, v2",
        })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["tool"]["display_name"], "Greeter 2")
        self.assertGreaterEqual(body["tool"]["version"], 2)
        self.assertNotIn("source_code", body["tool"])

    def test_update_name_change_is_rejected_with_409(self):
        self.create_tool()
        status, body = self.call(assets.post_p0_tools_update, {
            "name": "custom_hello",
            "slug": "renamed",
            "description": "still the same tool",
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "name_locked")

    def test_locked_store_returns_409(self):
        with mock.patch.object(assets, "_tool_store") as store:
            store.return_value.update.side_effect = CustomToolError(
                "工具存储被另一个进程占用", field="path", code="tool_locked")
            status, body = self.call(assets.post_p0_tools_update,
                                     {"name": "custom_hello", "description": "x"})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "tool_locked")

    def test_set_enabled_disables_tool(self):
        self.create_tool()
        status, body = self.call(assets.post_p0_tools_set_enabled,
                                 {"name": "custom_hello", "enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(body["tool"]["enabled"])
        self.assertEqual(body["tool"]["status"], "disabled")
        status, body = self.call(assets.post_p0_tools_set_enabled, {"name": "custom_hello"})
        self.assertEqual(status, 400)
        status, body = self.call(assets.post_p0_tools_set_enabled,
                                 {"name": "custom_hello", "enabled": "yes"})
        self.assertEqual(status, 400)

    def test_delete_removes_tool_and_unknown_is_404(self):
        self.create_tool()
        status, body = self.call(assets.post_p0_tools_delete, {"name": "custom_hello"})
        self.assertEqual(status, 200)
        self.assertTrue(body["deleted"])
        status, body = self.call(assets.post_p0_tools_get, {"name": "custom_hello"})
        self.assertEqual(status, 404)
        status, body = self.call(assets.post_p0_tools_delete, {"name": "custom_hello"})
        self.assertEqual(status, 404)

    # ---- 试运行（一律 mock 沙箱执行面） ----
    def test_trial_run_uses_exec_entry_and_explicit_workspace(self):
        self.create_tool()
        result = {"ok": True, "stdout": "hi", "stderr": "", "exit_code": 0,
                  "elapsed_ms": 5, "error_code": "", "error": ""}
        with mock.patch.object(assets.custom_tools_exec, "trial_run",
                               return_value=result) as trial:
            status, body = self.call(assets.post_p0_tools_trial_run, {
                "name": "custom_hello",
                "args": {"who": "A"},
                "workspace": str(self.workspace),
            })
        self.assertEqual(status, 200)
        self.assertEqual(body, result)
        self.assertEqual(trial.call_count, 1)
        args, kwargs = trial.call_args
        self.assertEqual(args[0], "custom_hello")
        self.assertEqual(args[1], {"who": "A"})
        self.assertEqual(args[2], str(self.workspace))
        self.assertIsInstance(kwargs["store"], CustomToolStore)

    def test_trial_run_defaults_to_panel_root_workspace(self):
        self.create_tool()
        with mock.patch.object(assets.custom_tools_exec, "trial_run",
                               return_value={"ok": True}) as trial:
            status, _body = self.call(assets.post_p0_tools_trial_run,
                                      {"name": "custom_hello", "args": {}})
        self.assertEqual(status, 200)
        self.assertEqual(trial.call_args[0][2], str(self.workspace))

    def test_trial_run_rejects_missing_workspace(self):
        self.create_tool()
        with mock.patch.object(assets.custom_tools_exec, "trial_run") as trial:
            status, _body = self.call(assets.post_p0_tools_trial_run, {
                "name": "custom_hello",
                "workspace": str(self.tmp / "does-not-exist"),
            })
        self.assertEqual(status, 400)
        trial.assert_not_called()

    def test_trial_run_maps_execution_error_codes(self):
        self.create_tool()
        with mock.patch.object(assets.custom_tools_exec, "trial_run",
                               return_value={"ok": False, "error_code": "not_found"}):
            status, body = self.call(assets.post_p0_tools_trial_run,
                                     {"name": "custom_missing"})
        self.assertEqual(status, 404)
        self.assertFalse(body["ok"])
        with mock.patch.object(assets.custom_tools_exec, "trial_run",
                               return_value={"ok": False, "error_code": "invalid_args"}):
            status, _body = self.call(assets.post_p0_tools_trial_run,
                                      {"name": "custom_hello", "args": []})
        self.assertEqual(status, 400)


class FakeResult:
    component_id = "mcp.demo"

    def as_dict(self):
        return {"component": self.component_id, "version": "1.0.0",
                "variant": "local", "switched": True}


class ComponentRouteCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="p0-components-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.root = self.tmp / "components"
        root_patch = mock.patch.object(assets, "COMPONENT_ROOT", str(self.root))
        root_patch.start()
        self.addCleanup(root_patch.stop)
        index_patch = mock.patch.object(assets, "COMPONENT_INDEX", None)
        index_patch.start()
        self.addCleanup(index_patch.stop)
        default_patch = mock.patch.object(assets, "DEFAULT_COMPONENT_INDEX",
                                          self.tmp / "no-default-index.json")
        default_patch.start()
        self.addCleanup(default_patch.stop)
        self.platform, self.arch = detect_platform()
        self.cid = "mcp.demo"
        self.index = component_index(self.cid, self.platform, self.arch)
        self.external = self.tmp / "external"
        self.external.mkdir()
        (self.external / "tool.exe").write_bytes(b"MZ external")
        (self.external / "tool.exe").chmod(0o755)
        self.A = SimpleNamespace(DATA_DIR=self.tmp, load_sessions=lambda: None)

    def call(self, fn, payload=None):
        handler = FakeHandler()
        fn(handler, "/api/test", payload if payload is not None else {}, self.A)
        return handler.status, handler.payload

    def use_index(self):
        patcher = mock.patch.object(assets, "COMPONENT_INDEX", self.index)
        patcher.start()
        self.addCleanup(patcher.stop)

    def link(self, version):
        return self.call(assets.post_p0_components_link, {
            "id": self.cid, "version": version, "variant": "local",
            "path": str(self.external),
        })

    # ---- 列表 ----
    def test_list_default_manager_with_injected_empty_root(self):
        status, body = self.call(assets.post_p0_components_list)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["index"], [])
        self.assertEqual(body["snapshot"]["components"], {})
        self.assertTrue(body["installSync"])
        self.assertEqual(body["root"], str(self.root))

    def test_list_returns_index_summary_and_snapshot(self):
        self.use_index()
        status, body = self.call(assets.post_p0_components_list)
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["index"]], [self.cid])
        spec = body["index"][0]
        self.assertEqual([v["version"] for v in spec["versions"]],
                         ["1.0.0", "2.0.0", "3.0.0"])
        self.assertEqual(spec["versions"][0]["variants"][0]["installType"], "link-only")
        blob = json.dumps(body["index"], ensure_ascii=False)
        self.assertNotIn("url", blob)
        self.assertNotIn("sha256", blob)

        status, body = self.link("1.0.0")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["component"], self.cid)
        status, body = self.call(assets.post_p0_components_list)
        state = body["snapshot"]["components"][self.cid]
        self.assertEqual(state["active"], {"version": "1.0.0", "variant": "local"})
        self.assertIsNone(state["previous"])

    # ---- link / pin / cleanup / uninstall / rollback ----
    def test_link_pin_cleanup_rollback_uninstall_flow(self):
        self.use_index()
        status, body = self.link("1.0.0")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["installType"], "link-only")
        self.link("2.0.0")
        status, body = self.link("3.0.0")
        state = body["snapshot"]["components"][self.cid]
        self.assertEqual(state["active"], {"version": "3.0.0", "variant": "local"})
        self.assertEqual(state["previous"], {"version": "2.0.0", "variant": "local"})

        status, body = self.call(assets.post_p0_components_pin,
                                 {"id": self.cid, "pinned": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["pinned"])
        self.assertTrue(body["snapshot"]["components"][self.cid]["pinned"])

        status, body = self.call(assets.post_p0_components_cleanup, {})
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["skipped"],
                         [{"component": self.cid, "reason": "pinned"}])
        self.assertIn("1.0.0", body["snapshot"]["components"][self.cid]["installed"])

        status, body = self.call(assets.post_p0_components_uninstall, {"id": self.cid})
        self.assertEqual(status, 409)
        self.assertEqual(body["code"], "component_pinned")

        status, body = self.call(assets.post_p0_components_rollback, {"id": self.cid})
        self.assertEqual(status, 200, body)
        state = body["snapshot"]["components"][self.cid]
        self.assertEqual(state["active"], {"version": "2.0.0", "variant": "local"})
        self.assertEqual(state["previous"], {"version": "3.0.0", "variant": "local"})

        status, body = self.call(assets.post_p0_components_uninstall,
                                 {"id": self.cid, "force": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["snapshot"]["components"], {})
        self.assertTrue((self.external / "tool.exe").is_file())

    def test_cleanup_after_unpin_removes_old_version(self):
        self.use_index()
        self.link("1.0.0")
        self.link("2.0.0")
        self.link("3.0.0")
        status, body = self.call(assets.post_p0_components_cleanup,
                                 {"id": self.cid, "prune_blobs": False})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        installed = body["snapshot"]["components"][self.cid]["installed"]
        self.assertEqual(sorted(installed), ["2.0.0", "3.0.0"])
        self.assertTrue((self.external / "tool.exe").is_file())

    # ---- 错误码映射 ----
    def test_component_errors_map_to_status_codes(self):
        self.use_index()
        status, body = self.call(assets.post_p0_components_rollback, {"id": self.cid})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "component_not_installed")
        status, body = self.call(assets.post_p0_components_install,
                                 {"id": self.cid, "version": "1.0.0", "variant": "local"})
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], "link_error")
        status, body = self.call(assets.post_p0_components_install,
                                 {"id": self.cid, "version": "9.9.9", "variant": "local"})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "unknown_version")
        status, body = self.call(assets.post_p0_components_pin,
                                 {"id": "bad id", "pinned": True})
        self.assertEqual(status, 400)
        status, body = self.call(assets.post_p0_components_pin,
                                 {"id": "mcp.ghost", "pinned": True})
        self.assertEqual(status, 404)
        self.assertEqual(body["code"], "component_not_installed")

    def test_install_is_sync_and_forwards_optional_fields(self):
        manager = mock.MagicMock()
        manager.install.return_value = FakeResult()
        manager.snapshot.return_value = {"schemaVersion": 1,
                                         "components": {self.cid: {"active": None}}}
        with mock.patch.object(assets, "_component_manager", return_value=manager):
            status, body = self.call(assets.post_p0_components_install, {"id": self.cid})
        self.assertEqual(status, 200, body)
        manager.install.assert_called_once_with(self.cid, None, None)
        self.assertTrue(body["sync"])
        self.assertEqual(body["result"]["component"], self.cid)
        manager.snapshot.assert_called_once_with(self.cid)

    def test_install_download_too_large_maps_to_413(self):
        manager = mock.MagicMock()
        manager.install.side_effect = DownloadTooLarge("too big", details={"limit": 8})
        with mock.patch.object(assets, "_component_manager", return_value=manager):
            status, body = self.call(assets.post_p0_components_install,
                                     {"id": self.cid, "version": "1.0.0"})
        self.assertEqual(status, 413)
        self.assertEqual(body["code"], "download_too_large")
        self.assertEqual(body["details"], {"limit": 8})


class RouteRegistrationTest(unittest.TestCase):
    def test_new_routes_are_merged_into_post_routes(self):
        from api import post_routes

        expected = {
            "/api/custom-tools/list", "/api/custom-tools/get",
            "/api/custom-tools/open-folder",
            "/api/custom-tools/create", "/api/custom-tools/update",
            "/api/custom-tools/set-enabled", "/api/custom-tools/delete",
            "/api/custom-tools/trial-run",
            "/api/components/list", "/api/components/install",
            "/api/components/rollback", "/api/components/cleanup",
            "/api/components/uninstall", "/api/components/pin",
            "/api/components/link", "/api/components/mcp-suggestion",
        }
        self.assertEqual(set(assets.ROUTES), expected)
        for path, fn in assets.ROUTES.items():
            self.assertIs(post_routes.ROUTES.get(path), fn, path)


if __name__ == "__main__":
    unittest.main()
