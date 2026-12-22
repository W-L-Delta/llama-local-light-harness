# -*- coding: utf-8 -*-
"""API 冒烟：起一个临时面板（临时 conf/data + 随机端口），只打接口，不碰真实会话。

覆盖：
- 静态页 / 聊天页 / 资源
- /api/state、/api/tools、/api/skins、/api/sessions
- /api/sessions 写入回读
- /api/fs/mkdir + /api/fs/move 及越界/覆盖保护
- 未知路由 404
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 1x1 透明 PNG，头像接口用
PNG_DATA_URL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
                "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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


def _spawn_panel(env, port, tmp):
    """起一个面板子进程，stdout/stderr 落到临时文件。

    审计 P2-14：以前用 PIPE 但整场不读，子进程输出超过管道缓冲（Windows 64KB）
    就会把面板阻塞在 write 上，测试 30 秒后报 "panel not ready"。写文件既不会
    阻塞，又保留了失败时的诊断输出。
    """
    log_path = Path(tmp) / "panel-spawn.log"
    handle = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(port)],
        env=env, cwd=str(ROOT), stdout=handle, stderr=subprocess.STDOUT,
    )
    return proc, handle, log_path


class PanelApiSmokeTest(unittest.TestCase):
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

    @classmethod
    def _wait_ready(cls, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                cls.spawn_fh.flush()
                raise RuntimeError("panel exited: " + cls.spawn_log.read_text(
                    encoding="utf-8", errors="replace")[-2000:])
            try:
                with urllib.request.urlopen(cls.base + "/api/state", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.3)
        raise RuntimeError("panel not ready in 30s")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "proc", None) and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        try:
            cls.spawn_fh.close()
        except Exception:
            pass
        shutil.rmtree(getattr(cls, "tmp", ""), ignore_errors=True)

    def _request(self, path, method="GET", body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                return r.status, raw
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            finally:
                exc.close()

    def _json(self, path, method="GET", body=None):
        status, raw = self._request(path, method, body)
        return status, json.loads(raw.decode("utf-8") or "{}")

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


MUTATION_CONF = """[models]
active = base

[model]
model = models/none.gguf
cards

[server]
port = server_port
threads = 4

[gpu]
n_gpu_layers = 0
ctx_size = 4096

[tools]
level = read
workspace = workspace

[web]
enabled = false
"""


class PanelMutationSmokeTest(unittest.TestCase):
    """会改配置的接口（payload 校验 / web 配置 / 池开关 / 头像并发 / 删卡清理）。

    单独一套临时 conf/data，所有写操作都在本测试类的临时目录里。
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-mutation-"))
        cls.data_dir = cls.tmp / "data"
        cls.data_dir.mkdir()
        cls.workspace = cls.tmp / "ws"
        cls.workspace.mkdir()
        cls.server_port = _free_port()
        cards = "\n".join(f"card{i} = models/none.gguf" for i in range(1, 9))
        cls.conf_text = (MUTATION_CONF
                         .replace("cards", cards)
                         .replace("server_port", str(cls.server_port))
                         .replace("workspace", str(cls.workspace)))
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(cls.conf_text, encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"

        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(cls.conf),
            "LLAMA_PANEL_DATA": str(cls.data_dir),
            # 备份目录也注入到临时目录：否则 backup_conf() 会写进仓库真实的
            # panel/backups，清理阶段还可能删掉别人的真实备份（审计 P0-2）。
            "LLAMA_PANEL_BACKUPS": str(cls.tmp / "backups"),
            # B-19：panel.log 也写到临时目录，测试不能污染仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
        })
        cls.proc, cls.spawn_fh, cls.spawn_log = _spawn_panel(env, cls.port, cls.tmp)
        cls._wait_ready()

    @classmethod
    def _wait_ready(cls, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                cls.spawn_fh.flush()
                raise RuntimeError("panel exited: " + cls.spawn_log.read_text(
                    encoding="utf-8", errors="replace")[-2000:])
            try:
                with urllib.request.urlopen(cls.base + "/api/state", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.3)
        raise RuntimeError("panel not ready in 30s")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "proc", None) and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        try:
            cls.spawn_fh.close()
        except Exception:
            pass
        shutil.rmtree(getattr(cls, "tmp", ""), ignore_errors=True)

    def _request(self, path, method="GET", body=None, raw_body=None):
        headers = {}
        data = None
        if raw_body is not None:
            data = raw_body.encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            finally:
                exc.close()

    def _json(self, path, method="GET", body=None, raw_body=None):
        status, raw = self._request(path, method, body, raw_body)
        return status, json.loads(raw.decode("utf-8") or "{}")

    def test_non_dict_json_body_returns_400(self):
        # [] / 字符串 / null / 数字都不能让路由 .get 抛 AttributeError→500
        for raw_body in ("[]", '"text"', "null", "42"):
            status, raw = self._request("/api/fs/mkdir", "POST", raw_body=raw_body)
            self.assertEqual(status, 400, raw_body)
            payload = json.loads(raw.decode("utf-8"))
            self.assertIn("JSON body must be object", payload.get("error", ""), raw_body)

    def test_web_config_value_with_newline_is_400(self):
        conf_before = self.conf.read_bytes()
        status, payload = self._json("/api/web/config", "POST",
                                     {"engine": "bing\nevil"})
        self.assertEqual(status, 400)
        self.assertIn("换行", payload.get("error", ""))
        # 失败不能写坏/改动配置文件
        self.assertEqual(self.conf.read_bytes(), conf_before)


    def test_thinking_api_roundtrip(self):
        """W2-04/W2-09：真面板上思考档位的合法/非法保存（不重启、不读真模型头）。"""
        # 非法值：400 且不落盘
        status, payload = self._json("/api/model/thinking", "POST",
                                     {"model": "base", "thinking": "xhigh"})
        self.assertEqual(status, 400, payload)
        # auto 永远合法（即使模板不支持思考）
        status, payload = self._json("/api/model/thinking", "POST",
                                     {"model": "base", "thinking": "auto"})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload.get("thinking"), "auto")
        # 直接传 kwarg 必须被拒（W2-06）
        status, payload = self._json("/api/model/thinking", "POST",
                                     {"model": "base", "thinking": "auto",
                                      "chat_template_kwargs": {"enable_thinking": True}})
        self.assertEqual(status, 400, payload)
        # state 里带能力字段（W2-03）
        status, state = self._json("/api/state")
        self.assertEqual(status, 200)
        card = (state.get("models") or {}).get("base") or {}
        self.assertIn("thinking_levels", card)
        self.assertIn("thinking_ok", card)

    def test_web_search_budget_roundtrip(self):
        """审计 P1-13：search_budget 必须能被写入、下发，并真的进 WEB 字典。"""
        status, payload = self._json("/api/web/config", "POST", {"search_budget": 120})
        self.assertEqual(status, 200)
        self.assertEqual(payload.get("search_budget"), 120)
        status, state = self._json("/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["web"]["search_budget"], 120)

    def test_state_reports_no_audit_warning_normally(self):
        """S4：审计正常时 audit_warning 为空串；失效时才非空（字段必须存在）。"""
        status, payload = self._json("/api/state")
        self.assertEqual(status, 200)
        self.assertIn("audit_warning", payload)
        self.assertEqual(payload["audit_warning"], "")

    def test_pool_enabled_string_false_stays_false(self):
        conf_before = self.conf.read_text(encoding="utf-8")
        real_backups = ROOT / "panel" / "backups"
        real_before = {p.name for p in real_backups.glob("llama.conf.*.ini")} \
            if real_backups.is_dir() else set()
        test_backups = self.tmp / "backups"
        try:
            status, payload = self._json("/api/pool", "POST", {"enabled": "false"})
            self.assertEqual(status, 200)
            self.assertFalse(payload.get("enabled"), payload)
        finally:
            self.conf.write_text(conf_before, encoding="utf-8")
        # 备份必须落在注入的临时目录里（说明注入生效、且没写仓库）
        self.assertTrue(list(test_backups.glob("llama.conf.*.ini")), "备份没有写到注入目录")
        # 仓库里真实备份一份都不能少、也不能多（旧实现会在这里删掉别人的备份）
        real_after = {p.name for p in real_backups.glob("llama.conf.*.ini")} \
            if real_backups.is_dir() else set()
        self.assertEqual(real_after, real_before, "测试动了仓库真实的 panel/backups")

    def test_concurrent_model_avatars(self):
        """8 个并发 POST /api/model-avatar：固定 .tmp 名 + 无锁会 500/写坏 JSON。"""
        results = []
        errors = []

        def worker(index):
            role = f"card{index + 1}"
            try:
                status, raw = self._request("/api/model-avatar", "POST",
                                            {"role": role, "avatar": PNG_DATA_URL})
                results.append((role, status, raw))
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        for role, status, raw in results:
            self.assertEqual(status, 200, (role, raw))
        avatar_file = self.data_dir / "model-avatars.json"
        data = json.loads(avatar_file.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 8, data.keys())
        for i in range(1, 9):
            self.assertEqual(data.get(f"card{i}"), PNG_DATA_URL)
        leftovers = [p.name for p in self.data_dir.iterdir() if "tmp" in p.name]
        self.assertEqual(leftovers, [])

    def test_model_card_remove_cleans_pool_and_sidecars(self):
        conf_original = self.conf.read_text(encoding="utf-8")
        try:
            # 造一张自建卡，并让 [pool] 引用它（等价于操作者在 UI 里建卡 + 加常驻）
            extra = ("\n[model]\ncardx = models/none.gguf\n\n"
                     "[server]\nalias_cardx = My Card\n\n"
                     "[cardx]\nctx_size = 2048\n\n"
                     "[pool]\nmodels = base,cardx\nports = base:8081,cardx:8082\n")
            self.conf.write_text(conf_original + extra, encoding="utf-8")
            files = {
                "names": self.data_dir / "model-names.json",
                "prompts": self.data_dir / "model-prompts.json",
                "vision": self.data_dir / "model-vision.json",
                "avatars": self.data_dir / "model-avatars.json",
            }
            files["vision"].write_text(json.dumps({"cardx": True}), encoding="utf-8")
            status, _ = self._json("/api/model-avatar", "POST",
                                   {"role": "cardx", "avatar": PNG_DATA_URL})
            self.assertEqual(status, 200)
            status, _ = self._json("/api/model-name", "POST",
                                   {"role": "cardx", "name": "我的卡"})
            self.assertEqual(status, 200)
            status, _ = self._json("/api/model-prompt", "POST",
                                   {"role": "cardx", "text": "你好"})
            self.assertEqual(status, 200)

            status, payload = self._json("/api/models/remove", "POST", {"key": "cardx"})
            self.assertEqual(status, 200, payload)
            self.assertEqual(payload.get("removed"), "cardx")
            self.assertEqual(set(payload.get("cleaned") or {}),
                             {"prompts", "names", "vision", "avatars"})

            # 状态里不再有这张卡；池配置没有脏项
            status, state = self._json("/api/state")
            self.assertEqual(status, 200)
            self.assertNotIn("cardx", state["models"])
            self.assertNotIn("cardx", state["pool"]["models"])
            self.assertNotIn("cardx", state["pool"]["ports"])

            # 配置文件里不能残留卡段/别名/池引用
            conf_text = self.conf.read_text(encoding="utf-8")
            self.assertNotIn("cardx", conf_text)

            # 四类 sidecar 条目都要清掉（内置卡不受影响）
            for name, path in files.items():
                data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                self.assertNotIn("cardx", data, name)

            # 内置卡不能删
            status, payload = self._json("/api/models/remove", "POST", {"key": "base"})
            self.assertEqual(status, 400)
            self.assertIn("内置", payload.get("error", ""))
        finally:
            self.conf.write_text(conf_original, encoding="utf-8")
            for leftover in ("model-names.json", "model-prompts.json", "model-vision.json"):
                try:
                    (self.data_dir / leftover).unlink(missing_ok=True)
                except OSError:
                    pass

    def test_promote_base_turns_it_into_an_empty_slot(self):
        """base → 普通卡：模型/参数/别名搬走，base 变成不参与启动的空槽（2026-12-13）。"""
        conf_original = self.conf.read_text(encoding="utf-8")
        model_file = self.tmp / "base-promote-test.gguf"
        model_file.write_bytes(b"GGUF")
        try:
            conf_text = conf_original.replace(
                "model = models/none.gguf",
                "model = " + str(model_file),
            ).replace(
                "port = " + str(self.server_port),
                "port = " + str(self.server_port) + "\nalias    = base-alias",
            )
            self.conf.write_text(conf_text, encoding="utf-8")

            status, payload = self._json("/api/models/promote-base", "POST", {})
            self.assertEqual(status, 200, payload)
            role = payload.get("role")
            self.assertTrue(role and role != "base")
            self.assertEqual(payload.get("alias"), "base-alias")

            status, state = self._json("/api/state")
            self.assertEqual(status, 200)
            self.assertTrue(state["models"]["base"]["empty"], "base 应该变成空槽")
            self.assertTrue(state["models"][role]["exists"])
            self.assertEqual(state["active"], role, "激活卡要跟着搬到新卡")

            conf_after = self.conf.read_text(encoding="utf-8")
            self.assertIn(role + " = ", conf_after)
            self.assertNotIn("model = models/none.gguf", conf_after)
            self.assertNotIn("alias    = base-alias", conf_after)   # 搬成 alias_<role>

            # 已经是空槽了：再转换一次给 400，不重复建卡
            status, payload = self._json("/api/models/promote-base", "POST", {})
            self.assertEqual(status, 400)
        finally:
            self.conf.write_text(conf_original, encoding="utf-8")
            try:
                model_file.unlink(missing_ok=True)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main()
