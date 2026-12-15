# -*- coding: utf-8 -*-
"""`POST /api/reveal` 的 HTTP 级回归（B-03/BE-03）。

真实起一个进程内 `app.Handler` + `ThreadingHTTPServer`（真 Host/Origin 校验、
真路由分发），但把 `subprocess.Popen` 替换成 spy，避免测试真的弹出资源管理器。

覆盖：
- 默认 `[tools] workspace` 内文件 → 200；
- 会话级工作区（`workspaces[].folder`）里的文件 → 200（旧实现只认默认工作区会 403）；
- 其它已配置工作区根 → 200；
- 工作区外 / `workspace` 参数不匹配 / `conv` 指向别的工作区 → 403；
- 未知会话 → 404；缺文件/目录 → 404；缺 path → 400；
- `../` 路径穿越解析后落在工作区外 → 403。
"""

import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402
import config  # noqa: E402
from core import authguard, panelsess  # noqa: E402


class RevealHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="reveal-api-"))
        cls.ws_default = cls.tmp / "default-ws"
        cls.ws_session = cls.tmp / "session-ws"
        cls.ws_extra = cls.tmp / "extra-ws"
        cls.outside = cls.tmp / "outside"
        for d in (cls.ws_default, cls.ws_session, cls.ws_extra, cls.outside):
            d.mkdir()
        cls.f_default = cls.ws_default / "default.txt"
        cls.f_default.write_text("d", encoding="utf-8")
        cls.f_session = cls.ws_session / "in-session.txt"
        cls.f_session.write_text("s", encoding="utf-8")
        cls.f_extra = cls.ws_extra / "in-extra.txt"
        cls.f_extra.write_text("e", encoding="utf-8")
        cls.f_outside = cls.outside / "secret.txt"
        cls.f_outside.write_text("x", encoding="utf-8")

        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(
            "[tools]\nlevel = read\nworkspace = %s\n" % cls.ws_default, encoding="utf-8")

        cls.data = cls.tmp / "data"
        (cls.data / "session-messages").mkdir(parents=True)
        index = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1", "updatedAt": 1,
            "workspaces": [
                {"id": "w1", "name": "会话工作区", "folder": str(cls.ws_session),
                 "includeListing": False, "convs": [{"id": "c1", "title": "t1"}]},
                {"id": "w2", "name": "额外工作区", "folder": str(cls.ws_extra),
                 "includeListing": False, "convs": [{"id": "c2", "title": "t2"}]},
            ],
        }
        (cls.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")

        cls._patches = [
            mock.patch.object(config, "CONF", cls.conf),
            mock.patch.object(panelsess, "SESS_FILE", cls.data / "chat-sessions.json"),
            mock.patch.object(panelsess, "DATA_DIR", cls.data),
            mock.patch.object(panelsess, "MSG_DIR", cls.data / "session-messages"),
            mock.patch.object(panelsess, "SESS_BACKUP_DIR", cls.data / "backups"),
            mock.patch.object(panelsess, "DELETED_DIR", cls.data / "backups" / "deleted"),
            mock.patch.object(authguard, "panel_token", return_value=""),
            mock.patch.object(app, "log", lambda msg: None),
        ]
        for p in cls._patches:
            p.start()

        cls._old_port = app.Handler.panel_port
        cls._old_bind = app.Handler.bind_host
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.srv.daemon_threads = True
        cls.port = cls.srv.server_address[1]
        app.Handler.panel_port = cls.port
        app.Handler.bind_host = "127.0.0.1"
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        app.Handler.panel_port = cls._old_port
        app.Handler.bind_host = cls._old_bind
        for p in reversed(cls._patches):
            p.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _post(self, route, payload):
        req = urllib.request.Request(
            self.base + route, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def _reveal(self, payload, expect_popen=True):
        """发一次 /api/reveal，返回 (status, body, popen_spy)。"""
        with mock.patch.object(app.subprocess, "Popen") as popen:
            status, body = self._post("/api/reveal", payload)
        if expect_popen:
            self.assertEqual(popen.call_count, 1, f"应调用文件管理器一次：{body}")
        else:
            self.assertEqual(popen.call_count, 0, f"越界/失败时不能启动文件管理器：{body}")
        return status, body

    def test_default_workspace_file(self):
        status, body = self._reveal({"path": str(self.f_default)})
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("ok"))
        self.assertEqual(body.get("path"), str(self.f_default))

    def test_session_workspace_file(self):
        """B-03 核心：会话级工作区里的文件不再 403。"""
        status, body = self._reveal({"path": str(self.f_session)})
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get("ok"))

    def test_other_configured_workspace_file(self):
        status, body = self._reveal({"path": str(self.f_extra)})
        self.assertEqual(status, 200, body)

    def test_outside_workspace_is_403(self):
        status, body = self._reveal({"path": str(self.f_outside)}, expect_popen=False)
        self.assertEqual(status, 403, body)
        self.assertIn("工作区", body.get("error", ""))

    def test_path_traversal_is_403(self):
        tricky = self.ws_default / ".." / "outside" / "secret.txt"
        self.assertTrue(tricky.is_file())
        status, body = self._reveal({"path": str(tricky)}, expect_popen=False)
        self.assertEqual(status, 403, body)

    def test_workspace_param_must_match_configured_root(self):
        # 指向另一个已配置工作区：和文件实际所在不符 → 403
        status, body = self._reveal(
            {"path": str(self.f_session), "workspace": str(self.ws_extra)},
            expect_popen=False)
        self.assertEqual(status, 403, body)
        # 指到未配置的任意目录（outside）→ 403
        status, body = self._reveal(
            {"path": str(self.f_outside), "workspace": str(self.outside)},
            expect_popen=False)
        self.assertEqual(status, 403, body)
        # 与文件所在工作区一致 → 200
        status, body = self._reveal(
            {"path": str(self.f_session), "workspace": str(self.ws_session)})
        self.assertEqual(status, 200, body)

    def test_conv_param_scopes_to_that_conversation_workspace(self):
        # c1 在 session 工作区：文件在 session → 200
        status, body = self._reveal({"path": str(self.f_session), "conv": "c1"})
        self.assertEqual(status, 200, body)
        # c2 在 extra 工作区：session 文件 → 403
        status, body = self._reveal({"path": str(self.f_session), "conv": "c2"},
                                    expect_popen=False)
        self.assertEqual(status, 403, body)
        # 未知会话 → 404
        status, body = self._reveal({"path": str(self.f_session), "conv": "nope"},
                                    expect_popen=False)
        self.assertEqual(status, 404, body)
        self.assertIn("会话不存在", body.get("error", ""))

    def test_missing_file_directory_and_missing_path(self):
        status, body = self._reveal({"path": str(self.ws_default / "missing.txt")},
                                    expect_popen=False)
        self.assertEqual(status, 404, body)
        status, body = self._reveal({"path": str(self.ws_default)}, expect_popen=False)
        self.assertEqual(status, 404, body)
        status, body = self._reveal({}, expect_popen=False)
        self.assertEqual(status, 400, body)
        self.assertIn("path", body.get("error", ""))

    def test_query_string_or_non_object_payload_rejected(self):
        req = urllib.request.Request(
            self.base + "/api/reveal", data=b"[]",
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()


if __name__ == "__main__":
    unittest.main()
