# -*- coding: utf-8 -*-
"""控制台「资源与并发」只读区守卫：标记、加载顺序、i18n、只读刷新与后端策略字段。"""
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "panel" / "assets" / "ui"
HTML = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
JS = UI / "resource-status.js"
CSS = (ROOT / "panel" / "assets" / "ui-console.css").read_text(encoding="utf-8")
DICTS = sorted(UI.glob("i18n-*.js"))
KEY_LINE = re.compile(r'^\s*"((?:[^"\\]|\\.)*)"\s*:')
T_CALL = re.compile(r'\bT\("((?:[^"\\]|\\.)+)"')
DATA_I18N = re.compile(r'data-i18n(?:-title|-placeholder|-aria-label)?="([^"]+)"')
JS_ID_REF = re.compile(r"""\$\("#([A-Za-z0-9_\-]+)"\)""")
API_CALL = re.compile(r'"(/api/[A-Za-z0-9_\-/?=&.]+)"')
FORBIDDEN = ("\u7528\u6237", "u" + "ser")

RESOURCE_IDS = (
    "resourceStatusGroup", "resourceSumPools", "resourceSumLeases", "resourceSumWaiting",
    "resourceUpdated", "resourceRefresh", "resourceStatusHint", "resourceError",
    "resourcePolicy", "resourcePools", "resourcePoolsEmpty", "resourceLeases",
    "resourceLeasesEmpty", "resourceWaiting", "resourceWaitingEmpty",
    "resourceConfigSave", "resourceConfigStatus", "resourceConfigEmpty",
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def resource_chunk() -> str:
    start = HTML.index('id="resourceStatusGroup"')
    return HTML[start:HTML.index("</details>", start)]


def dict_keys() -> set[str]:
    keys = set()
    for path in DICTS:
        for line in read(path).splitlines():
            match = KEY_LINE.match(line)
            if match:
                keys.add(match.group(1))
    return keys


def between(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


class ResourceMarkupTest(unittest.TestCase):
    def test_script_loaded_once_in_order(self):
        scripts = re.findall(r'<script[^>]+src="(/ui-assets/ui/[^"]+\.js)"[^>]*>', HTML)
        self.assertEqual(scripts.count("/ui-assets/ui/resource-status.js"), 1)
        self.assertLess(scripts.index("/ui-assets/ui/render-status.js"),
                        scripts.index("/ui-assets/ui/resource-status.js"))
        self.assertLess(scripts.index("/ui-assets/ui/resource-status.js"),
                        scripts.index("/ui-assets/ui/init.js"))

    def test_section_is_collapsed_in_global_harness_group(self):
        group = between(HTML, 'id="harnessGroup"', '<div class="rightcol">')
        self.assertIn('id="resourceStatusGroup"', group)
        self.assertIn('id="sandboxCard"', group)
        self.assertLess(group.index('id="sandboxCard"'), group.index('id="resourceStatusGroup"'))
        tag = HTML[HTML.rindex("<details", 0, HTML.index('id="resourceStatusGroup"')):]
        tag = tag[:tag.index(">") + 1]
        self.assertIn("<details", tag)
        self.assertNotIn(" open", tag)
        self.assertIn('data-i18n="资源与并发"', resource_chunk())
        self.assertIn('data-i18n="资源池"', resource_chunk())
        self.assertIn('data-i18n="当前租约"', resource_chunk())
        self.assertIn('data-i18n="等待队列"', resource_chunk())
        for ident in RESOURCE_IDS:
            self.assertIn(f'id="{ident}"', resource_chunk(), ident)

    def test_every_new_dom_id_is_referenced_by_script(self):
        referenced = set(JS_ID_REF.findall(read(JS)))
        for ident in RESOURCE_IDS:
            self.assertIn(ident, referenced, ident)

    def test_render_status_wiring_and_read_only(self):
        render_status = read(UI / "render-status.js")
        self.assertIn('if (typeof renderResourceStatus === "function") renderResourceStatus(d);',
                      render_status)
        js = read(JS)
        self.assertIn("window.renderResourceStatus = renderResourceStatus;", js)
        self.assertIn("window.refreshResourceStatus = refreshResourceStatus;", js)
        self.assertIn('api("/api/state")', js)
        self.assertEqual(set(API_CALL.findall(js)), {"/api/state", "/api/tools/config"},
                         "资源区只能读 /api/state，或向受控工具配置入口保存 resource_*")
        self.assertNotIn("fetch(", js)
        self.assertEqual(js.count('method: "POST"'), 1,
                         "只允许容量配置保存这一处 POST")
        self.assertNotIn("setTrust", js)
        self.assertIn('addEventListener("toggle"', js)
        self.assertIn('addEventListener("click"', js)
        self.assertIn('window.saveResourceConfig = saveResourceConfig;', js)

    def test_capacity_config_markup_lists_safe_keys(self):
        chunk = resource_chunk()
        for ident in ("resourceConfigBlock", "resourceConfigHint", "resourceConfigRows",
                      "resourceConfigEmpty", "resourceConfigStatus", "resourceConfigSave"):
            self.assertIn(f'id="{ident}"', chunk, ident)
        for key in ("resource_read_pool", "resource_network_pool", "resource_exec_pool",
                    "resource_heavy_pool", "resource_background_pool",
                    "resource_storage_pool", "resource_model_pool", "resource_mcp_pool",
                    "resource_ram_reserve_mb", "resource_vram_reserve_mb",
                    "resource_disk_reserve_mb", "resource_background_ram_mb",
                    "resource_background_ram_max_mb"):
            self.assertIn(f"<code>{key}</code>", chunk, key)
        self.assertIn('data-i18n="容量配置"', chunk)
        self.assertIn('data-i18n="保存容量配置"', chunk)

    def test_capacity_save_only_posts_control_route(self):
        js = read(JS)
        self.assertEqual(set(API_CALL.findall(js)), {"/api/state", "/api/tools/config"})
        self.assertEqual(js.count('method: "POST"'), 1)
        self.assertIn('/api/tools/config', js)
        for forbidden in ('/api/apply', '/api/restart', '/api/stop', '/api/trust',
                          '/api/sandbox', '/api/pool'):
            self.assertNotIn(forbidden, js, forbidden)

    def test_styles_exist(self):
        for needle in (".resource-block", ".resource-table", ".resource-policy-grid",
                       ".resource-table-wrap", ".resource-empty"):
            self.assertIn(needle, CSS, needle)


class ResourceI18nTest(unittest.TestCase):
    def test_i18n_covers_markup_and_scripts(self):
        keys = dict_keys()
        for key in DATA_I18N.findall(resource_chunk()):
            self.assertIn(key, keys, key)
        for key in T_CALL.findall(read(JS)):
            self.assertIn(key, keys, key)
        for key in ("只读", "写", "重型", "TLH", "MCP", "自定义",
                    "容量不足", "已暂停", "已关闭", "已取消", "前方有更高优先级",
                    "等待中", "准入信息不足", "内存", "显存", "磁盘"):
            self.assertIn(key, keys, key)

    def test_no_duplicate_keys_in_console_dicts(self):
        seen, dups = {}, []
        for path in DICTS:
            for no, line in enumerate(read(path).splitlines(), 1):
                match = KEY_LINE.match(line)
                if match:
                    key = match.group(1)
                    if key in seen:
                        dups.append("%r: %s 与 %s:%s" % (key, seen[key], path.name, no))
                    else:
                        seen[key] = "%s:%s" % (path.name, no)
        self.assertEqual(dups, [], "控制台词表重复键：\n" + "\n".join(dups))

    def test_new_copy_avoids_identity_wording(self):
        advice = read(UI / "i18n-advice.js")
        marker = "// ---------------- 资源与并发 ----------------"
        sources = [read(JS), resource_chunk(), advice[advice.index(marker):]]
        for text in sources:
            for word in FORBIDDEN:
                self.assertNotIn(word, text.lower() if word.isascii() else text)


class ResourceRuntimeTest(unittest.TestCase):
    def test_script_syntax_and_node_ui_suite(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 做语法检查与 UI 交互测试")
        for path in (JS, UI / "i18n-advice.js"):
            proc = subprocess.run([node, "--check", str(path)],
                                  capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=60)
            self.assertEqual(proc.returncode, 0, path.name + "\n" + proc.stderr)
        proc = subprocess.run([node, str(ROOT / "tests" / "js" / "resource_status_ui.test.cjs")],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
        self.assertEqual(proc.returncode, 0,
                         "资源区 UI 交互测试失败：\n%s\n%s" % (proc.stdout, proc.stderr))
        self.assertIn("全部通过", proc.stdout)


class ResourceBackendTest(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "panel"))
        from core import resource_runtime as rr
        from core.resource_governor import ResourceGovernor

        self.rr = rr
        self.ResourceGovernor = ResourceGovernor
        rr.reset()
        self.addCleanup(rr.reset)

    def _governor(self):
        gb = 1024 ** 3
        return self.ResourceGovernor(
            capacities={"read": 2, "network": 2, "exec": 1, "heavy": 1, "background": 1,
                        "storage": 1},
            model_capacity=1, probe=lambda: {"ram_total": 16 * gb, "ram_available": 8 * gb,
                                             "disk_total": 64 * gb, "disk_available": 32 * gb})

    def test_policy_snapshot_fields(self):
        from core import tool_parallel as tp

        policy = tp.parallel_policy_snapshot()
        self.assertTrue(policy["read_only"])
        self.assertEqual(policy["policy"], "conservative")
        self.assertEqual(policy["trust_caps"],
                         {"t1": 0, "t2": 0, "t3": 2, "t4": 4})
        self.assertEqual(policy["tool_caps"], {"read": 2, "write": 1, "heavy": 1})
        self.assertEqual(policy["source_caps"], {"tlh": 4, "mcp": 1, "custom": 1})
        self.assertEqual(policy["classes"], ["read", "write", "heavy"])
        self.assertEqual(policy["eligible_attrs"], ["parallel-read", "parallel-safe"])
        self.assertEqual((policy["max_workers"], policy["default_workers"]), (4, 2))

    def test_snapshot_adds_policy_and_keeps_old_fields(self):
        self.rr.set_governor(self._governor())
        snap = self.rr.snapshot()
        for key in ("pools", "waiting", "leases", "summary", "config", "resources"):
            self.assertIn(key, snap)
        self.assertEqual(snap["pools"]["read"]["capacity"], 2)
        self.assertEqual(snap["parallel"]["trust_caps"]["t4"], 4)
        self.assertEqual(snap["parallel"]["source_caps"]["mcp"], 1)
        self.assertEqual(snap["parallel"]["tool_caps"]["heavy"], 1)

    def test_policy_snapshot_failure_is_visible_and_fails_safe(self):
        self.rr.set_governor(self._governor())
        with mock.patch("core.tool_parallel.parallel_policy_snapshot",
                        side_effect=RuntimeError("boom")):
            snap = self.rr.snapshot()
        self.assertEqual(snap["parallel"]["policy"], "unavailable")
        self.assertEqual(snap["parallel"]["trust_caps"], {})
        self.assertIn("pools", snap)

    def test_state_route_exposes_policy_under_resources(self):
        from api import get_routes

        self.rr.set_governor(self._governor())

        class Handler:
            payload = None
            status = None

            def _json(self, payload, status=200):
                self.payload = payload
                self.status = status

        handler = Handler()
        app_like = SimpleNamespace(build_state=lambda: {"models": {}})
        with mock.patch("agent.runs.list_active", return_value=[]), \
                mock.patch("agent.orchestration_store.state_summary",
                           return_value={"schemaVersion": 1, "runs": []}):
            get_routes.get_0_state(handler, "/api/state", {}, app_like)
        self.assertEqual(handler.status, 200)
        resources = handler.payload["resources"]
        self.assertEqual(resources["pools"]["read"]["capacity"], 2)
        self.assertEqual(resources["parallel"]["policy"], "conservative")
        self.assertEqual(resources["parallel"]["trust_caps"]["t3"], 2)

    def test_state_route_snapshot_failure_has_policy_fallback(self):
        from api import get_routes

        self.rr.set_governor(self._governor())

        class Handler:
            payload = None
            status = None

            def _json(self, payload, status=200):
                self.payload = payload
                self.status = status

        handler = Handler()
        app_like = SimpleNamespace(build_state=lambda: {"models": {}})
        with mock.patch("core.resource_runtime.snapshot",
                        side_effect=RuntimeError("governor down")), \
                mock.patch("agent.runs.list_active", return_value=[]), \
                mock.patch("agent.orchestration_store.state_summary",
                           return_value={"schemaVersion": 1, "runs": []}):
            get_routes.get_0_state(handler, "/api/state", {}, app_like)
        self.assertEqual(handler.status, 200)
        resources = handler.payload["resources"]
        self.assertEqual(resources["parallel"]["policy"], "unavailable")
        self.assertEqual(resources["waiting"], [])
        self.assertEqual(resources["summary"]["leases"], 0)


if __name__ == "__main__":
    unittest.main()
