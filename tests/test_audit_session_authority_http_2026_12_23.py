# -*- coding: utf-8 -*-
"""会话权限 / 工作区权威收口：完整保存夹取与真 HTTP 端到端。

从 `test_audit_session_authority_2026_12_23` 拆出（单文件 ≤600 行）：非 uiOnly 完整保存的
权限夹取/目录收口，以及真实面板子进程上的验收场景、专用接口与迁移路径。
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import view as view_mod  # noqa: E402
from core import panelsess  # noqa: E402

try:
    from _api_smoke import PanelSmokeBase, _free_port, _spawn_panel
    from test_audit_session_authority_2026_12_23 import _seed_disk, _StoreCase, p
except ImportError:  # 从 repo 根以 tests.test_x 方式加载
    from tests._api_smoke import PanelSmokeBase, _free_port, _spawn_panel
    from tests.test_audit_session_authority_2026_12_23 import _seed_disk, _StoreCase, p


class FullSaveSanitizeTest(_StoreCase):
    def setUp(self):
        super().setUp()
        _seed_disk()

    def _sanitize(self, payload, ceiling="read"):
        with mock.patch("agent.view.ceiling_for_model", lambda model="", **kw: ceiling):
            return panelsess.sanitize_sessions_payload(payload)

    def test_full_save_clamps_perm_and_ignores_root_and_outside_folder(self):
        payload = {
            "baseUpdatedAt": 7, "updatedAt": 200,
            "settings": {"rootWorkspace": "D:/evil-root", "language": "en"},
            "workspaces": [
                {"id": "w1", "name": "原工作区", "folder": "/tmp/evil", "legacy": True,
                 "convs": [
                     {"id": "c1", "title": "客户端标题", "perm": "full", "model": "qwen",
                      "messages": [{"role": "user", "content": "客户端消息"}],
                      "summary": "客户端摘要", "summaryUpTo": 2},
                     {"id": "c-new", "title": "新会话", "perm": "admin", "model": "qwen"},
                 ]},
                {"id": "w2", "name": "旧路径工作区", "folder": "E:/legacy-ws", "legacy": True,
                 "convs": [{"id": "c3", "perm": "full", "model": "qwen"}]},
                {"id": "w-evil", "name": "evil", "folder": "/tmp/evil",
                 "convs": [{"id": "c-evil", "perm": "full"}]},
                {"id": "w-ok", "name": "ok", "folder": "D:/root/ws2",
                 "convs": [{"id": "c-ok", "perm": "full", "model": "qwen"}]},
            ],
        }
        out = self._sanitize(payload)
        panelsess.save_sessions(out)
        index = self.index()
        self.assertEqual(index["settings"]["rootWorkspace"], "D:/root", "完整保存也不能改总工作区")
        self.assertEqual(index["settings"]["language"], "en")
        self.assertEqual([w["id"] for w in index["workspaces"]], ["w1", "w2", "w-ok"])
        w1 = self.ws("w1")
        self.assertEqual(w1["folder"], "D:/root/ws1", "根外 folder 改动被忽略，保持磁盘值")
        self.assertFalse(w1["legacy"], "未移动的既有工作区保留磁盘 legacy")
        c1 = self.conv("c1")
        self.assertEqual(c1["perm"], "read", "perm 夹到模型卡上限")
        self.assertEqual(c1["title"], "客户端标题", "非 uiOnly 保留客户端标题")
        loaded = panelsess.load_sessions()
        c1_body = [c for w in loaded["workspaces"] for c in w["convs"] if c["id"] == "c1"][0]
        self.assertEqual(c1_body["messages"], [{"role": "user", "content": "客户端消息"}])
        self.assertEqual(c1_body["summary"], "客户端摘要")
        self.assertEqual(c1_body["summaryUpTo"], 2)
        self.assertEqual(self.conv("c-new")["perm"], "off", "非法 perm → off")
        self.assertEqual(self.conv("c3")["perm"], "read", "legacy 工作区会话权限也夹上限")
        self.assertIsNone(self.conv("c-evil"), "根外新工作区及其会话丢弃")
        self.assertEqual(self.conv("c-ok")["perm"], "read")
        self.assertEqual(self.ws("w-ok")["folder"], "D:/root/ws2")
        self.assertEqual(index["updatedAt"], 200)

    def test_full_save_legacy_folder_change_only_within_roots(self):
        payload = {"baseUpdatedAt": 7, "updatedAt": 201, "settings": {},
                   "workspaces": [
                       {"id": "w2", "name": "旧", "folder": "/tmp/evil", "legacy": True,
                        "convs": [{"id": "c3", "perm": "full", "model": "qwen"}]},
                       {"id": "w1", "folder": "D:/root/ws2", "legacy": False,
                        "convs": [{"id": "c1", "perm": "off", "model": "qwen"}]},
                   ]}
        out = self._sanitize(payload, ceiling="write")
        panelsess.save_sessions(out)
        self.assertEqual(self.ws("w2")["folder"], "E:/legacy-ws", "legacy 工作区不能改到根外")
        self.assertTrue(self.ws("w2")["legacy"])
        self.assertEqual(self.conv("c3")["perm"], "write")
        w1 = self.ws("w1")
        self.assertEqual(w1["folder"], "D:/root/ws2", "既有工作区迁到根内允许")
        self.assertFalse(w1["legacy"])
        self.assertEqual(self.conv("c1")["perm"], "off")


class SessionAuthorityHttpTest(PanelSmokeBase):
    """真实面板子进程 + HTTP：验收场景、专用接口、完整保存夹取。"""

    CONF_TEXT = """[models]
active = base

[model]
model = models/none.gguf

[server]
alias = qwen
port = 8080

[gpu]
tools_level = write

[tools]
level = read
workspace = {fallback}
"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="session-authority-http-"))
        cls.data = cls.tmp / "data"
        cls.data.mkdir()
        cls.root = cls.tmp / "root"
        cls.ws = cls.root / "ws1"
        cls.ws_new = cls.root / "ws-new"
        cls.ws2 = cls.root / "ws2"
        cls.fallback = cls.tmp / "fallback"
        cls.fallback_sub = cls.fallback / "sub"
        cls.old = cls.tmp / "old-ws"
        cls.evil = cls.tmp / "evil"
        cls.newroot = cls.tmp / "newroot"
        cls.newroot_ws = cls.newroot / "ws1"
        for folder in (cls.ws, cls.ws_new, cls.ws2, cls.fallback_sub, cls.old,
                       cls.evil, cls.newroot_ws):
            folder.mkdir(parents=True)
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(cls.CONF_TEXT.format(fallback=p(cls.fallback)), encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(cls.conf),
            "LLAMA_PANEL_DATA": str(cls.data),
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
        })
        cls.proc, cls.spawn_fh, cls.spawn_log = _spawn_panel(env, cls.port, cls.tmp)
        cls._wait_ready()

    def setUp(self):
        self._reset_index()

    def _reset_index(self, updated_at=7):
        index = {
            "v": 1, "settings": {"rootWorkspace": p(self.root), "language": "zh"},
            "activeWs": "w1", "activeConv": "c1", "updatedAt": updated_at,
            "workspaces": [
                {"id": "w1", "name": "工作区", "folder": p(self.ws), "legacy": False,
                 "convs": [{"id": "c1", "title": "原会话", "perm": "off", "model": "qwen"}]},
                {"id": "w2", "name": "旧路径", "folder": p(self.old), "legacy": True,
                 "convs": [{"id": "c2", "title": "旧会话", "perm": "read", "model": "qwen"}]},
            ],
        }
        (self.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")
        msgs = self.data / "session-messages"
        msgs.mkdir(exist_ok=True)
        for cid in ("c1", "c2"):
            (msgs / f"{cid}.json").write_text(json.dumps({
                "v": 1, "id": cid, "wsId": "w1", "title": "原会话",
                "messages": [{"role": "user", "content": "旧问-" + cid}],
                "summary": "旧摘要", "summaryUpTo": 0,
            }, ensure_ascii=False), encoding="utf-8")

    def _disk(self):
        return json.loads((self.data / "chat-sessions.json").read_text(encoding="utf-8"))

    def _disk_conv(self, cid):
        for workspace in self._disk().get("workspaces") or []:
            for conv in workspace.get("convs") or []:
                if conv.get("id") == cid:
                    return conv
        return None

    def _disk_ws(self, wid):
        for workspace in self._disk().get("workspaces") or []:
            if workspace.get("id") == wid:
                return workspace
        return None

    def _disk_messages(self, cid):
        path = self.data / "session-messages" / f"{cid}.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def _view_for(self, cid, index):
        return view_mod.resolve(
            cid, index=index,
            tools={"level": "read", "workspace": p(self.fallback), "tools": []},
            models={"base": {"alias": "qwen", "tools_level": "write"}}, active="base")

    def test_ui_only_http_acceptance(self):
        payload = {
            "baseUpdatedAt": 7, "updatedAt": 100, "uiOnly": True,
            "settings": {"rootWorkspace": p(self.evil), "language": "en"},
            "workspaces": [
                {"id": "w1", "name": "改名", "folder": p(self.evil), "legacy": True,
                 "convs": [
                     {"id": "c1", "title": "原会话", "perm": "full", "model": "qwen",
                      "draft": "草稿",
                      "messages": [{"role": "user", "content": "浏览器旧消息"}],
                      "summary": "浏览器摘要", "summaryUpTo": 9,
                      "toolsSig": "FAKE", "toolsNotice": "FAKE"},
                     {"id": "c3", "title": "新会话", "perm": "full", "model": "qwen"},
                 ]},
                {"id": "w2", "name": "旧路径", "folder": p(self.evil), "legacy": False,
                 "convs": [{"id": "c2", "title": "旧会话", "perm": "full", "model": "qwen"}]},
                {"id": "w-evil", "name": "evil", "folder": p(self.evil),
                 "convs": [{"id": "c4", "title": "evil", "perm": "full", "model": "qwen"}]},
                {"id": "w-root-new", "name": "新", "folder": p(self.ws_new),
                 "convs": [{"id": "c5", "title": "新会话", "perm": "full", "model": "qwen"}]},
                {"id": "w-default", "name": "默认区", "folder": p(self.fallback_sub),
                 "convs": []},
            ],
        }
        status, j = self._json("/api/sessions", "POST", payload)
        self.assertEqual(status, 200, j)
        disk = self._disk()
        self.assertEqual(disk["settings"]["rootWorkspace"], p(self.root))
        self.assertEqual(disk["settings"]["language"], "en")
        self.assertEqual([w["id"] for w in disk["workspaces"]],
                         ["w1", "w2", "w-root-new", "w-default"])
        w1 = self._disk_ws("w1")
        self.assertEqual(w1["folder"], p(self.ws), "uiOnly 不能改磁盘 folder")
        self.assertEqual(w1["name"], "改名")
        self.assertFalse(w1.get("legacy", False))
        self.assertEqual(self._disk_conv("c1")["perm"], "off")
        self.assertEqual(self._disk_messages("c1")["messages"],
                         [{"role": "user", "content": "旧问-c1"}])
        self.assertEqual(self._disk_messages("c1")["summary"], "旧摘要")
        self.assertEqual(self._disk_conv("c1")["draft"], "草稿")
        self.assertIsNone(self._disk_conv("c3").get("perm"), "新会话 perm 被丢弃")
        self.assertIsNone(self._disk_conv("c4"), "根外新工作区的会话被丢弃")
        self.assertEqual(self._disk_ws("w2")["folder"], p(self.old))
        self.assertTrue(self._disk_ws("w2")["legacy"])
        self.assertIsNone(self._disk_conv("c5").get("perm"))
        self.assertEqual(disk["updatedAt"], 100)

        view = self._view_for("c1", disk)
        self.assertEqual(view.workspace, p(self.ws), "SessionView.workspace 仍为原工作区")
        self.assertEqual(view.effective_perm, "off")
        self.assertEqual(self._view_for("c3", disk).effective_perm, "read",
                         "新会话从全局默认/卡上限起步，不是 full")

    def test_full_save_http_clamps_and_ignores_authority_fields(self):
        payload = {
            "baseUpdatedAt": 7, "updatedAt": 200,
            "settings": {"rootWorkspace": p(self.evil), "language": "en"},
            "workspaces": [
                {"id": "w1", "name": "工作区", "folder": p(self.evil), "legacy": True,
                 "convs": [
                     {"id": "c1", "title": "客户端标题", "perm": "full", "model": "qwen",
                      "messages": [{"role": "user", "content": "客户端消息"}]},
                     {"id": "c6", "title": "新会话", "perm": "admin", "model": "qwen"},
                 ]},
                {"id": "w-evil", "name": "evil", "folder": p(self.evil),
                 "convs": [{"id": "c-evil", "perm": "full"}]},
                {"id": "w2", "name": "旧路径", "folder": p(self.old), "legacy": True,
                 "convs": [{"id": "c2", "title": "旧会话", "perm": "full", "model": "qwen"}]},
                {"id": "w-ok", "name": "ok", "folder": p(self.ws2),
                 "convs": [{"id": "c-ok", "perm": "full", "model": "qwen"}]},
            ],
        }
        status, j = self._json("/api/sessions", "POST", payload)
        self.assertEqual(status, 200, j)
        disk = self._disk()
        self.assertEqual(disk["settings"]["rootWorkspace"], p(self.root))
        self.assertEqual(disk["settings"]["language"], "en")
        self.assertEqual([w["id"] for w in disk["workspaces"]], ["w1", "w2", "w-ok"])
        self.assertEqual(self._disk_ws("w1")["folder"], p(self.ws))
        self.assertFalse(self._disk_ws("w1")["legacy"])
        c1 = self._disk_conv("c1")
        self.assertEqual(c1["perm"], "write", "完整保存 perm 夹到卡上限 write")
        self.assertEqual(c1["title"], "客户端标题")
        self.assertEqual(self._disk_messages("c1")["messages"],
                         [{"role": "user", "content": "客户端消息"}])
        self.assertEqual(self._disk_conv("c6")["perm"], "off")
        self.assertEqual(self._disk_conv("c2")["perm"], "write")
        self.assertTrue(self._disk_ws("w2")["legacy"])
        self.assertIsNone(self._disk_conv("c-evil"))
        self.assertEqual(self._disk_conv("c-ok")["perm"], "write")

    def test_session_perm_endpoint_http(self):
        status, j = self._json("/api/session/perm", "POST", {"conv": "c1", "perm": "write"})
        self.assertEqual(status, 200, j)
        self.assertEqual(j, {"ok": True, "conv": "c1", "perm": "write"})
        self.assertEqual(self._disk_conv("c1")["perm"], "write")
        self.assertEqual(self._disk()["updatedAt"], 7)
        status, j = self._json("/api/session/perm", "POST", {"conv": "c1", "perm": "full"})
        self.assertEqual(status, 400, j)
        self.assertIn("上限", j["error"])
        self.assertEqual(self._disk_conv("c1")["perm"], "write")
        status, j = self._json("/api/session/perm", "POST", {"conv": "c1", "perm": "admin"})
        self.assertEqual(status, 400, j)
        status, j = self._json("/api/session/perm", "POST", {"conv": "nope", "perm": "read"})
        self.assertEqual(status, 400, j)
        self.assertIn("会话不存在", j["error"])
        status, j = self._json("/api/session/perm", "POST", {"perm": "read"})
        self.assertEqual(status, 400, j)

    def test_workspaces_endpoint_http(self):
        status, j = self._json("/api/workspaces", "POST",
                               {"rootWorkspace": p(self.newroot)})
        self.assertEqual(status, 200, j)
        self.assertEqual(j["rootWorkspace"], p(self.newroot))
        self.assertEqual(self._disk()["settings"]["rootWorkspace"], p(self.newroot))
        self.assertEqual(self._disk()["updatedAt"], 7)
        status, j = self._json("/api/workspaces", "POST", {"workspaces": [
            {"id": "w9", "name": "新", "folder": p(self.newroot_ws), "legacy": False}]})
        self.assertEqual(status, 200, j)
        w9 = self._disk_ws("w9")
        self.assertEqual(w9["folder"], p(self.newroot_ws))
        self.assertEqual(w9["convs"], [])
        status, j = self._json("/api/workspaces", "POST", {"workspaces": [
            {"id": "w-bad", "name": "根外", "folder": p(self.evil)}]})
        self.assertEqual(status, 400, j)
        self.assertIn("工作区", j["error"])
        self.assertIsNone(self._disk_ws("w-bad"))
        status, j = self._json("/api/workspaces", "POST", {"rootWorkspace": p(self.evil)})
        self.assertEqual(status, 200, j)


if __name__ == "__main__":
    unittest.main()
