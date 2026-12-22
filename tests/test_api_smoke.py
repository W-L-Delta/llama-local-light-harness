# -*- coding: utf-8 -*-
"""API 冒烟：起一个临时面板（临时 conf/data + 随机端口），只打接口，不碰真实会话。

覆盖：
- 静态页 / 聊天页 / 资源
- /api/state、/api/tools、/api/skins、/api/sessions
- /api/sessions 写入回读
- /api/fs/mkdir + /api/fs/move 及越界/覆盖保护
- 未知路由 404

会改配置的写接口（payload 校验 / web 配置 / 池开关 / 头像并发 / 删卡清理）见
test_api_smoke_mutations.py。
"""
import os
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

try:
    from _api_smoke import ROOT, PanelSmokeBase, _free_port, _spawn_panel
except ImportError:  # 从 repo 根以 tests.test_api_smoke 方式加载
    from tests._api_smoke import ROOT, PanelSmokeBase, _free_port, _spawn_panel


CONF_TEXT = """[models]
active = base

[model]
model = models/none.gguf

[server]
port = 8080
threads = 4

[gpu]
n_gpu_layers = 0
ctx_size = 4096

[tools]
level = read
workspace = {workspace}

[web]
enabled = false
"""


class PanelApiSmokeTest(PanelSmokeBase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-api-"))
        cls.data = cls.tmp / "data"
        cls.data.mkdir()
        cls.workspace = cls.tmp / "ws"
        cls.workspace.mkdir()
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(CONF_TEXT.format(workspace=cls.workspace), encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"

        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(cls.conf),
            "LLAMA_PANEL_DATA": str(cls.data),
            # B-19：panel.log 也写到临时目录，测试不能污染仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
        })
        cls.proc, cls.spawn_fh, cls.spawn_log = _spawn_panel(env, cls.port, cls.tmp)
        cls._wait_ready()

    def test_static_pages(self):
        for path in ("/", "/chat", "/assets/chat.css", "/skins/skins.json"):
            status, raw = self._request(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(raw, path)

    def test_security_headers(self):
        for path in ("/", "/chat"):
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                headers = dict(resp.headers)
            csp = headers.get("Content-Security-Policy", "")
            self.assertIn("script-src 'self'", csp, path)
            self.assertIn("frame-ancestors 'none'", csp, path)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff", path)
            self.assertEqual(headers.get("Referrer-Policy"), "no-referrer", path)

    def test_state_and_tools(self):
        status, st = self._json("/api/state")
        self.assertEqual(status, 200)
        self.assertIn("models", st)
        self.assertIn("base", st["models"])
        status, tools = self._json("/api/tools")
        self.assertEqual(status, 200)
        self.assertEqual(Path(tools["workspace"]).resolve(), self.workspace.resolve())
        self.assertIn("tools", tools)

    def test_sessions_roundtrip(self):
        payload = {"v": 3, "settings": {"system": "smoke"}, "workspaces": [],
                   "activeWs": "", "activeConv": "", "baseUpdatedAt": 0}
        status, j = self._json("/api/sessions", "POST", payload)
        self.assertEqual(status, 200)
        self.assertTrue(j.get("ok"))
        status, got = self._json("/api/sessions")
        self.assertEqual(status, 200)
        self.assertTrue(got.get("exists"))
        self.assertEqual(got["data"]["settings"]["system"], "smoke")

    def test_sessions_without_base_is_428(self):
        """S3：多窗口保护——整包写必须带 baseUpdatedAt。"""
        payload = {"v": 3, "settings": {"system": "no-base"}, "workspaces": []}
        status, j = self._json("/api/sessions", "POST", payload)
        self.assertEqual(status, 428)
        self.assertTrue(j.get("missing_base"))

    def test_fs_mkdir_move_and_guards(self):
        src = self.workspace / "move-src"
        dst = self.workspace / "move-dst"
        status, j = self._json("/api/fs/mkdir", "POST", {"path": str(src)})
        self.assertEqual(status, 200)
        self.assertTrue(src.is_dir())
        status, j = self._json("/api/fs/move", "POST", {"src": str(src), "dst": str(dst)})
        self.assertEqual(status, 200)
        self.assertTrue(dst.is_dir())
        self.assertFalse(src.exists())
        # 相对路径
        status, _ = self._json("/api/fs/mkdir", "POST", {"path": "relative"})
        self.assertEqual(status, 400)
        # 目标已存在
        status, _ = self._json("/api/fs/move", "POST", {"src": str(dst), "dst": str(self.workspace)})
        self.assertEqual(status, 400)
        # 工作区外拒绝
        outside = self.tmp / "outside"
        outside.mkdir()
        status, _ = self._json("/api/fs/move", "POST", {"src": str(outside), "dst": str(self.workspace / "nope")})
        self.assertEqual(status, 400)

    def test_tools_exec_route_is_gone(self):
        # 工具执行只允许 agent 执行面调用 ctl.exec_tool；HTTP 不再接受可伪造的
        # level/workspace/role 入口（设计 §5.4）。
        status, j = self._json("/api/tools/exec", "POST",
                               {"name": "list_dir", "args": {"path": "."},
                                "level": "read", "role": "base"})
        self.assertEqual(status, 404)
        self.assertIn("error", j)
        # 2026-12-14：未挂路由的 post_15_tools_exec 死代码也删了，防止以后误挂回路由
        panel = str(ROOT / "panel")
        if panel not in sys.path:
            sys.path.insert(0, panel)
        from api import post_sys  # noqa: E402
        self.assertNotIn("/api/tools/exec", post_sys.ROUTES)
        self.assertFalse(hasattr(post_sys, "post_15_tools_exec"))

    def test_tools_approval_flow(self):
        """审批：判定/签票只在服务端执行面（ctl/executor）；HTTP 只留 decide/grant/revoke。

        B-22：旧的 `/api/tools/check` 与 `/api/tools/confirm/request` 生产零调用已删除；
        审批票据由 agent loop 在进程内调用 approval.request() 签发。
        """
        conv = "conv-smoke"
        status, info = self._json(f"/api/tools/approval?conv={conv}")
        self.assertEqual(status, 200)
        self.assertIn("grants", info)

        # decide 仍可用；无效/过期票据返回 ok=false，而不是 500。
        status, dec = self._json("/api/tools/confirm/decide", "POST",
                                 {"ticket": "not-a-real-ticket", "allow": False})
        self.assertEqual(status, 200)
        self.assertFalse(dec.get("ok"), dec)

        # grant / revoke 仍在用（聊天页「始终允许」/权限变化清理）。
        status, granted = self._json("/api/tools/confirm/grant", "POST",
                                     {"conv": conv, "name": "write_file"})
        self.assertEqual(status, 200)
        self.assertTrue(granted.get("ok"), granted)
        self.assertIn("write_file", granted.get("grants", []))
        status, revoked = self._json("/api/tools/confirm/revoke", "POST",
                                     {"conv": conv, "name": "write_file"})
        self.assertEqual(status, 200)
        self.assertTrue(revoked.get("ok"), revoked)
        self.assertNotIn("write_file", revoked.get("grants", []))

    def test_dead_routes_are_gone(self):
        """B-22/DC-05/DC-15：三个死端点应 404，handler 不再存在、路由表不得挂回。"""
        dead = {
            "/api/tools/check": "post_15_tools_check",
            "/api/tools/confirm/request": "post_15b_tools_confirm_request",
            "/api/open-app": "post_0_open_app",
        }
        for route in dead:
            status, body = self._json(route, "POST", {})
            self.assertEqual(status, 404, f"{route} 应已删除：{body}")
        panel = str(ROOT / "panel")
        if panel not in sys.path:
            sys.path.insert(0, panel)
        from api import post_routes, post_sys  # noqa: E402
        for route, name in dead.items():
            self.assertNotIn(route, post_routes.ROUTES, route)
            self.assertNotIn(route, post_sys.ROUTES, route)
            self.assertFalse(hasattr(post_sys, name), name)
        # 仍在用的审批端点保持注册（approval 快照是 GET，其余是 POST）
        for route in ("/api/tools/confirm/decide", "/api/tools/confirm/grant",
                      "/api/tools/confirm/revoke"):
            self.assertIn(route, post_routes.ROUTES, route)
        from api import get_routes  # noqa: E402
        self.assertIn("/api/tools/approval", get_routes.ROUTES)

    def test_unknown_route(self):
        status, _ = self._request("/api/nope")
        self.assertEqual(status, 404)

    def test_llama_probe_route_and_exe_validation(self):
        """S-03 HTTP 契约：GET 只读状态（无版本）；POST probe 显式探测；非法路径 400。"""
        status, info = self._json("/api/llama")
        self.assertEqual(status, 200, info)
        self.assertIn("version", info)
        self.assertEqual(info.get("version"), "", "GET /api/llama 不再执行 --version")
        self.assertIn("matches_running", info)

        status, probed = self._json("/api/llama/probe", "POST", {})
        self.assertEqual(status, 200, probed)
        self.assertIn("version", probed)
        self.assertIn("version_error", probed)

        # 目录 / 任意可执行文件名 / 不存在文件都不允许写入配置
        evil = self.tmp / "evil.exe"
        evil.write_bytes(b"")
        missing = self.tmp / "llama-server-missing.exe"
        for bad in (str(self.workspace), str(evil), str(missing)):
            status, out = self._json("/api/llama/server-exe", "POST", {"path": bad})
            self.assertEqual(status, 400, f"{bad} 应被拒绝：{out}")
            self.assertIn("error", out)
        # 配置没被写坏：仍是未指定
        status, again = self._json("/api/llama")
        self.assertEqual(again.get("configured"), "")



if __name__ == "__main__":
    unittest.main()
