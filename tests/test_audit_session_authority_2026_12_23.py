# -*- coding: utf-8 -*-
"""会话权限 / 工作区权威收口的进程内回归测试。

覆盖：uiOnly 整包保存不能改 perm/folder/root；专用接口受校验写入；SessionView 独立
工作区白名单与卡上限 helper；真 HTTP 端到端（完整保存夹取与迁移路径见 http 测试模块）。
"""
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

from agent import view as view_mod  # noqa: E402
from api import post_session_authority  # noqa: E402
from core import panelsess  # noqa: E402


def p(path):
    """Windows 盘符路径统一成索引里保存的正斜杠形式。"""
    return str(path).replace("\\", "/")


class _H:
    def __init__(self):
        self.out = None

    def _json(self, payload, status=200):
        self.out = (payload, status)
        return self.out

    def _error(self, message, status=400):
        self.out = ({"error": message}, status)
        return self.out


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sess-auth-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._old = (panelsess.SESS_FILE, panelsess.MSG_DIR,
                     panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR)
        panelsess.SESS_FILE = self.tmp / "sess" / "chat-sessions.json"
        panelsess.MSG_DIR = self.tmp / "sess" / "session-messages"
        panelsess.SESS_BACKUP_DIR = self.tmp / "sess" / "backups"
        panelsess.DELETED_DIR = self.tmp / "sess" / "backups" / "deleted"
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""

    def tearDown(self):
        (panelsess.SESS_FILE, panelsess.MSG_DIR,
         panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR) = self._old
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""

    def index(self):
        return json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))

    def conv(self, cid):
        for workspace in self.index().get("workspaces") or []:
            for conv in workspace.get("convs") or []:
                if conv.get("id") == cid:
                    return conv
        return None

    def ws(self, wid):
        for workspace in self.index().get("workspaces") or []:
            if workspace.get("id") == wid:
                return workspace
        return None


def _seed_disk(root="D:/root", folder="D:/root/ws1", legacy_folder="E:/legacy-ws"):
    data = {
        "v": 1,
        "settings": {"rootWorkspace": root, "language": "zh", "userName": "u"},
        "activeWs": "w1", "activeConv": "c1", "updatedAt": 7,
        "workspaces": [
            {"id": "w1", "name": "原工作区", "folder": folder, "legacy": False,
             "convs": [
                 {"id": "c1", "title": "会话一", "perm": "off", "model": "qwen",
                  "messages": [{"role": "user", "content": "旧问"}],
                  "summary": "旧摘要", "summaryUpTo": 1, "toolsSig": "SIG", "toolsNotice": "NOTE",
                  "summaryMeta": {"id": "sum_disk", "summary": "旧摘要", "upto": 1},
                  "summaryHistory": [{"id": "sum_old", "summary": "更旧摘要", "upto": 0}]},
                 {"id": "c2", "title": "会话二", "model": "qwen"},
             ]},
            {"id": "w2", "name": "旧路径工作区", "folder": legacy_folder, "legacy": True,
             "convs": [{"id": "c3", "title": "旧会话", "perm": "read", "model": "qwen"}]},
        ],
    }
    panelsess.save_sessions(data)
    return data


class UiOnlyAuthorityTest(_StoreCase):
    """uiOnly 保存必须保留磁盘权限 / 工作区目录 / 总工作区，并把新会话权限丢掉。"""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(panelsess, "tools_state",
                                  lambda: {"workspace": "D:/fallback"})
        patch.start()
        self.addCleanup(patch.stop)

    def _evil_payload(self):
        return {
            "baseUpdatedAt": 7, "updatedAt": 100, "uiOnly": True,
            "settings": {"rootWorkspace": "D:/evil-root", "language": "en"},
            "workspaces": [
                {"id": "w1", "name": "改名后的工作区", "folder": "/tmp/evil", "legacy": True,
                 "convs": [
                     {"id": "c1", "title": "会话一", "perm": "full", "model": "qwen",
                      "draft": "正在输入", "autoApprove": ["run_command"],
                      "messages": [{"role": "user", "content": "浏览器旧消息"}],
                      "summary": "浏览器摘要", "summaryUpTo": 9,
                      "summaryMeta": {"id": "FAKE"}, "summaryHistory": [{"id": "FAKE"}],
                      "toolsSig": "FAKE", "toolsNotice": "FAKE-NOTE"},
                     {"id": "c2", "title": "我自己改的名字", "perm": "full", "model": "qwen",
                      "summaryMeta": {"id": "FAKE2"}, "summaryHistory": []},
                     {"id": "c-new", "title": "新会话", "perm": "full", "model": "qwen",
                      "summaryMeta": {"id": "FAKE3"}, "summaryHistory": [],
                      "toolsSig": "FAKE", "toolsNotice": "FAKE-NOTE"},
                 ]},
                {"id": "w2", "name": "旧路径工作区", "folder": "D:/root/hijack", "legacy": False,
                 "convs": [{"id": "c3", "title": "旧会话", "perm": "full", "model": "qwen"}]},
                {"id": "w-evil", "name": "恶意新工作区", "folder": "/tmp/evil",
                 "convs": [{"id": "c-evil", "title": "恶意会话", "perm": "full", "model": "qwen"}]},
                {"id": "w-root-new", "name": "根下新工作区", "folder": "D:/root/new-ws",
                 "convs": [{"id": "c-root-new", "title": "新会话", "perm": "full", "model": "qwen",
                            "toolsSig": "FAKE", "toolsNotice": "FAKE-NOTE"}]},
                {"id": "w-default-new", "name": "默认区新工作区", "folder": "D:/fallback/sub",
                 "convs": []},
            ],
        }

    def test_ui_only_cannot_change_perm_folder_root_or_tool_sig(self):
        _seed_disk()
        merged = panelsess.merge_ui_state(self._evil_payload())
        panelsess.save_sessions(merged)
        index = self.index()

        self.assertEqual(index["settings"]["rootWorkspace"], "D:/root", "uiOnly 不能改总工作区")
        self.assertEqual(index["settings"]["language"], "en", "其它 settings 仍按客户端合并")
        self.assertEqual([w["id"] for w in index["workspaces"]],
                         ["w1", "w2", "w-root-new", "w-default-new"],
                         "根外新工作区连同会话被丢弃；根内/默认工作区内保留")
        w1 = self.ws("w1")
        self.assertEqual(w1["name"], "改名后的工作区", "uiOnly 允许改名")
        self.assertEqual(w1["folder"], "D:/root/ws1", "已有工作区 folder 必须保持磁盘值")
        self.assertFalse(w1.get("legacy"), "已有工作区 legacy 不可被客户端改")
        c1 = self.conv("c1")
        self.assertEqual(c1["perm"], "off", "已有会话 perm 必须是磁盘值")
        self.assertEqual(c1["draft"], "正在输入")
        self.assertEqual(c1["toolsSig"], "SIG")
        self.assertEqual(c1["toolsNotice"], "NOTE")
        loaded = panelsess.load_sessions()
        c1_body = [c for w in loaded["workspaces"] for c in w["convs"] if c["id"] == "c1"][0]
        self.assertEqual(c1_body["messages"], [{"role": "user", "content": "旧问"}])
        self.assertEqual(c1_body["summary"], "旧摘要")
        self.assertEqual(c1_body["summaryUpTo"], 1)
        c2 = self.conv("c2")
        self.assertNotIn("perm", c2, "磁盘没有 perm 的已有会话不带客户端 perm")
        self.assertEqual(c2["title"], "我自己改的名字")
        self.assertIsNone(self.conv("c-evil"), "被丢弃的工作区不能进盘")
        self.assertEqual(c1["summaryMeta"]["id"], "sum_disk", "摘要记录只认磁盘值")
        self.assertEqual([m["id"] for m in c1["summaryHistory"]], ["sum_old"])
        self.assertNotIn("summaryMeta", c2, "磁盘没有摘要记录的已有会话不带伪造值")
        self.assertNotIn("summaryHistory", c2)
        c_new = self.conv("c-new")
        self.assertNotIn("perm", c_new, "新会话忽略客户端 perm")
        self.assertNotIn("toolsSig", c_new)
        self.assertNotIn("toolsNotice", c_new)
        self.assertNotIn("summaryMeta", c_new)
        self.assertNotIn("summaryHistory", c_new)
        c_root_new = self.conv("c-root-new")
        self.assertNotIn("perm", c_root_new)
        w2 = self.ws("w2")
        self.assertEqual(w2["folder"], "E:/legacy-ws", "legacy 工作区 folder 不可改")
        self.assertTrue(w2["legacy"])
        self.assertEqual(self.conv("c3")["perm"], "read", "legacy 工作区已有会话 perm 也不可改")
        self.assertTrue((panelsess.MSG_DIR / "c-evil.json").exists() is False)

        # 独立白名单视图：仍指向原工作区、权限为磁盘的 off
        view = view_mod.resolve(
            "c1", index=index,
            tools={"level": "read", "workspace": "D:/fallback", "tools": []},
            models={"base": {"alias": "qwen", "tools_level": "write"}}, active="base")
        self.assertEqual(view.workspace, "D:/root/ws1", "SessionView.workspace 仍为原工作区")
        self.assertEqual(view.workspace_folder, "D:/root/ws1")
        self.assertEqual(view.effective_perm, "off")
        c_new_view = view_mod.resolve(
            "c-new", index=index,
            tools={"level": "read", "workspace": "D:/fallback", "tools": []},
            models={"base": {"alias": "qwen", "tools_level": "write"}}, active="base")
        self.assertEqual(c_new_view.effective_perm, "read", "新会话回落到全局默认/卡上限，不是 full")

    def test_ui_only_accepts_fake_windows_paths_case_insensitive(self):
        _seed_disk(root="D:/ws", folder="D:/ws")
        payload = self._evil_payload()
        payload["settings"]["rootWorkspace"] = "E:/evil"
        payload["workspaces"] = [
            {"id": "w1", "name": "原工作区", "folder": "d:\\WS\\other", "legacy": True,
             "convs": [{"id": "c1", "perm": "full"}]},
            {"id": "w-new", "name": "新", "folder": "d:\\WS\\SUB", "convs": []},
        ]
        merged = panelsess.merge_ui_state(payload)
        panelsess.save_sessions(merged)
        self.assertEqual(self.ws("w1")["folder"], "D:/ws", "Windows 盘符路径按大小写不敏感匹配磁盘值")
        self.assertEqual(self.ws("w1")["folder"], "D:/ws")
        self.assertIsNotNone(self.ws("w-new"), "D:/ws 大小写/反斜杠写法的新工作区应被接受")
        self.assertEqual(self.index()["settings"]["rootWorkspace"], "D:/ws")

    def test_ui_only_posix_paths_are_case_sensitive(self):
        _seed_disk(root="/tmp/root", folder="/tmp/root/ws1", legacy_folder="/tmp/legacy")
        payload = self._evil_payload()
        payload["settings"]["rootWorkspace"] = "/tmp/evil"
        payload["workspaces"] = [
            {"id": "w1", "folder": "/tmp/evil", "convs": []},
            {"id": "w-ok", "name": "ok", "folder": "/tmp/root/sub/../ok", "convs": []},
            {"id": "w-case", "name": "case", "folder": "/tmp/ROOT/ok", "convs": []},
        ]
        merged = panelsess.merge_ui_state(payload)
        panelsess.save_sessions(merged)
        self.assertEqual(self.ws("w1")["folder"], "/tmp/root/ws1")
        self.assertIsNotNone(self.ws("w-ok"), "POSIX 路径按 .. 折叠后在根内")
        self.assertIsNone(self.ws("w-case"), "POSIX 路径大小写敏感，/tmp/ROOT 不在 /tmp/root 内")

    def test_ui_only_without_disk_root_drops_client_root_and_outside_ws(self):
        _seed_disk(root="", folder="D:/old/ws1", legacy_folder="E:/legacy-ws")
        payload = self._evil_payload()
        payload["settings"]["rootWorkspace"] = "D:/evil"
        payload["workspaces"] = [
            {"id": "w1", "folder": "D:/evil/ws", "convs": [{"id": "c1", "perm": "full"}]},
            {"id": "w-evil", "folder": "D:/evil/new", "convs": []},
            {"id": "w-default", "folder": "D:/fallback/new", "convs": []},
        ]
        merged = panelsess.merge_ui_state(payload)
        panelsess.save_sessions(merged)
        index = self.index()
        self.assertEqual(index["settings"]["rootWorkspace"], "",
                         "磁盘没有总工作区时客户端也不能通过整包写设置")
        self.assertEqual(self.ws("w1")["folder"], "D:/old/ws1", "无总工作区时已有 folder 仍保留磁盘值")
        self.assertEqual(self.conv("c1")["perm"], "off")
        self.assertIsNone(self.ws("w-evil"), "无总工作区时根外新工作区仍被丢弃")
        self.assertIsNotNone(self.ws("w-default"), "位于默认工作区下的新工作区允许")

    def test_ui_only_delete_and_rename_preserve_disk_metadata(self):
        _seed_disk()
        payload = self._evil_payload()
        payload["workspaces"] = [
            {"id": "w1", "name": "只改名", "folder": "/tmp/evil", "legacy": True,
             "convs": [{"id": "c1", "perm": "full"}]},
        ]
        merged = panelsess.merge_ui_state(payload)
        panelsess.save_sessions(merged)
        self.assertEqual([w["id"] for w in self.index()["workspaces"]], ["w1"], "缺省即删除工作区")
        self.assertEqual(self.ws("w1")["name"], "只改名")
        self.assertEqual(self.ws("w1")["folder"], "D:/root/ws1")
        self.assertEqual(self.conv("c1")["perm"], "off")


class ViewWhitelistTest(unittest.TestCase):
    MODELS = {"base": {"alias": "qwen", "tools_level": "read", "exists": True}}

    def _index(self, folder, *, root="", legacy=False, perm=None, model="qwen"):
        ws = {"id": "w1", "folder": folder,
              "convs": [{"id": "c1", "perm": perm, "model": model}]}
        if legacy:
            ws["legacy"] = True
        settings = {"rootWorkspace": root} if root else {}
        return {"settings": settings, "workspaces": [ws]}

    def _resolve(self, index, workspace="/default/ws", **kw):
        tools = {"level": "read", "workspace": workspace, "tools": []}
        models = kw.pop("models", self.MODELS)
        return view_mod.resolve("c1", index=index, tools=tools, models=models,
                                active=kw.pop("active", "base"))

    def test_root_outside_non_legacy_folder_is_rejected(self):
        index = self._index("/tmp/evil", root="/tmp/root")
        with self.assertRaises(view_mod.ViewError) as ctx:
            self._resolve(index)
        self.assertIn("工作区", str(ctx.exception))

    def test_legacy_and_no_root_workspace_remain_compatible(self):
        self.assertEqual(self._resolve(self._index("/tmp/evil", root="/tmp/root", legacy=True)).workspace,
                         "/tmp/evil")
        self.assertEqual(self._resolve(self._index("D:/ws")).workspace, "D:/ws")
        self.assertEqual(self._resolve(self._index("/tmp/root/sub", root="/tmp/root")).workspace,
                         "/tmp/root/sub")
        self.assertEqual(self._resolve(self._index("/default/ws/sub", root="/tmp/root")).workspace,
                         "/default/ws/sub")
        self.assertEqual(self._resolve(self._index("d:\\ROOT\\sub", root="D:/Root")).workspace,
                         "d:\\ROOT\\sub", "Windows 盘符路径在非 Windows 上按字符串语义判断")

    def test_empty_folder_falls_back_to_default_workspace(self):
        view = self._resolve(self._index("", root="/tmp/root"))
        self.assertEqual(view.workspace, "/default/ws")

    def test_perm_ceiling_matches_resolve_card_rules(self):
        index = {"settings": {}, "workspaces": [{"id": "w1", "folder": "", "convs": [
            {"id": "c1", "model": "qwen", "perm": "full"}]}]}
        tools = {"level": "read", "workspace": "/default/ws", "tools": []}
        models = {"base": {"alias": "qwen", "tools_level": "write", "exists": True}}
        self.assertEqual(view_mod.perm_ceiling("c1", index=index, tools=tools,
                                              models=models, active="base"), "write")
        view = view_mod.resolve("c1", index=index, tools=tools, models=models, active="base")
        self.assertEqual(view.perm_ceiling, "write")
        self.assertEqual(view.effective_perm, "write")
        # 卡没有 tools_level → 回落全局 level；没记 model → 回落活动卡
        models_no_level = {"base": {"alias": "qwen", "exists": True}}
        self.assertEqual(view_mod.perm_ceiling("c1", index=index, tools=tools,
                                              models=models_no_level, active="base"), "read")
        index_nomodel = {"workspaces": [{"id": "w1", "folder": "", "convs": [{"id": "c1"}]}]}
        self.assertEqual(view_mod.perm_ceiling("c1", index=index_nomodel, tools=tools,
                                              models=models_no_level, active="base"), "read")
        self.assertEqual(view_mod.ceiling_for_model("qwen", tools=tools, models=models,
                                                    active="base"), "write")
        with self.assertRaises(view_mod.ViewError):
            view_mod.perm_ceiling("nope", index=index, tools=tools, models=models, active="base")
        with self.assertRaises(view_mod.ViewError):
            view_mod.ceiling_for_model("ghost", tools=tools, models=models, active="base")


class PermEndpointTest(_StoreCase):
    def setUp(self):
        super().setUp()
        data = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1", "updatedAt": 7,
            "workspaces": [{"id": "w1", "name": "w", "folder": "D:/ws", "convs": [
                {"id": "c1", "title": "会话一", "perm": "off", "model": "qwen",
                 "messages": [{"role": "user", "content": "旧问"}]},
                {"id": "c2", "title": "会话二", "perm": "read", "model": "qwen"},
            ]}],
        }
        panelsess.save_sessions(data)

    def _call(self, payload, *, ceiling=None):
        h = _H()

        def fake_ceiling(cid):
            if cid in ("c1", "c2"):
                return ceiling or "write"
            raise view_mod.ViewError(f"会话不存在：{cid}")

        with mock.patch.object(post_session_authority.agent_view, "perm_ceiling",
                               side_effect=fake_ceiling):
            post_session_authority.post_session_perm(h, "", payload, None)
        return h.out

    def test_upgrade_and_downgrade_write_disk_without_bumping_updated_at(self):
        msg = panelsess.MSG_DIR / "c1.json"
        before = (msg.read_bytes(), msg.stat().st_mtime_ns)
        payload, status = self._call({"conv": "c1", "perm": "write"})
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True, "conv": "c1", "perm": "write"})
        self.assertEqual(self.conv("c1")["perm"], "write")
        self.assertEqual(self.index()["updatedAt"], 7, "改权限不 bump updatedAt，避免浏览器 409")
        self.assertEqual((msg.read_bytes(), msg.stat().st_mtime_ns), before, "不写消息文件")
        self.assertEqual(self.conv("c2")["perm"], "read", "其它会话不受影响")

        payload, status = self._call({"conv": "c1", "perm": "off"})
        self.assertEqual(status, 200)
        self.assertEqual(self.conv("c1")["perm"], "off")
        self.assertEqual(self.index()["updatedAt"], 7)

    def test_perm_above_card_ceiling_is_rejected_and_unchanged(self):
        payload, status = self._call({"conv": "c1", "perm": "full"}, ceiling="read")
        self.assertEqual(status, 400)
        self.assertIn("上限", payload["error"])
        self.assertEqual(self.conv("c1")["perm"], "off")
        self.assertEqual(self.index()["updatedAt"], 7)

    def test_invalid_perm_and_unknown_conv_are_rejected(self):
        for bad in ("admin", "", None, 3):
            payload, status = self._call({"conv": "c1", "perm": bad})
            self.assertEqual(status, 400, bad)
            self.assertIn("error", payload)
        self.assertEqual(self.conv("c1")["perm"], "off")
        payload, status = self._call({"conv": "nope", "perm": "read"})
        self.assertEqual(status, 400)
        self.assertIn("会话不存在", payload["error"])
        payload, status = self._call({"perm": "read"})
        self.assertEqual(status, 400)

    def test_set_conv_perm_helper_edges(self):
        self.assertTrue(panelsess.set_conv_perm("c1", "read"))
        self.assertEqual(self.conv("c1")["perm"], "read")
        self.assertFalse(panelsess.set_conv_perm("nope", "read"))
        self.assertFalse(panelsess.set_conv_perm("c1", "admin"))
        self.assertFalse(panelsess.set_conv_perm("../escape", "read"))
        self.assertEqual(self.conv("c1")["perm"], "read")


class WorkspacesEndpointTest(_StoreCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "root"
        self.root_ws1 = self.root / "ws1"
        self.root_ws2 = self.root / "ws2"
        self.default = self.tmp / "default"
        self.default_sub = self.default / "sub"
        self.legacy = self.tmp / "legacy"
        self.outside = self.tmp / "outside"
        self.newroot = self.tmp / "newroot"
        self.newroot_ws = self.newroot / "ws1"
        for folder in (self.root_ws1, self.root_ws2, self.default_sub, self.legacy,
                       self.outside, self.newroot_ws):
            folder.mkdir(parents=True)
        self._patch = mock.patch.object(panelsess, "tools_state",
                                        lambda: {"workspace": p(self.default)})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        panelsess.save_sessions({
            "v": 1, "settings": {"rootWorkspace": p(self.root), "language": "zh"},
            "activeWs": "w1", "activeConv": "c1", "updatedAt": 11,
            "workspaces": [
                {"id": "w1", "name": "工作区", "folder": p(self.root_ws1), "legacy": False,
                 "convs": [{"id": "c1", "title": "会话", "perm": "read", "model": "qwen"}]},
                {"id": "w2", "name": "旧", "folder": p(self.legacy), "legacy": True,
                 "convs": [{"id": "c2", "title": "旧会话", "perm": "read", "model": "qwen"}]},
            ],
        })

    def _route(self, payload):
        h = _H()
        post_session_authority.post_workspaces(h, "", payload, None)
        return h.out

    def test_root_change_and_new_workspace_upsert_keep_updated_at(self):
        payload, status = self._route({"rootWorkspace": p(self.newroot)})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["rootWorkspace"], p(self.newroot))
        self.assertEqual(self.index()["settings"]["rootWorkspace"], p(self.newroot))
        self.assertEqual(self.index()["updatedAt"], 11)
        self.assertEqual(self.ws("w1")["folder"], p(self.root_ws1))
        self.assertTrue(self.ws("w1")["legacy"],
                        "root 单独变更后，未迁移的既有工作区立即标 legacy，避免白名单窗口")

        payload, status = self._route({"workspaces": [
            {"id": "w3", "name": "新工作区", "folder": p(self.newroot_ws), "legacy": False}]})
        self.assertEqual(status, 200, payload)
        w3 = self.ws("w3")
        self.assertEqual(w3["folder"], p(self.newroot_ws))
        self.assertEqual(w3["name"], "新工作区")
        self.assertEqual(w3["convs"], [])
        self.assertFalse(w3["legacy"])
        self.assertEqual(self.index()["updatedAt"], 11)

        # 迁移既有工作区：目录已搬到新根下 → 接受并保留 convs
        payload, status = self._route({"workspaces": [
            {"id": "w1", "name": "迁入", "folder": p(self.newroot_ws), "legacy": False}]})
        self.assertEqual(status, 200, payload)
        w1 = self.ws("w1")
        self.assertEqual(w1["folder"], p(self.newroot_ws))
        self.assertEqual(w1["name"], "迁入")
        self.assertFalse(w1["legacy"])
        self.assertEqual([c["id"] for c in w1["convs"]], ["c1"])

    def test_new_workspace_outside_roots_rejected_inside_default_allowed(self):
        before = self.index()["workspaces"]
        payload, status = self._route({"workspaces": [
            {"id": "bad", "name": "根外", "folder": p(self.outside)}]})
        self.assertEqual(status, 400)
        self.assertIn("工作区", payload["error"])
        self.assertEqual([w["id"] for w in self.index()["workspaces"]], [w["id"] for w in before])
        payload, status = self._route({"workspaces": [
            {"id": "ok", "name": "默认区", "folder": p(self.default_sub)}]})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.ws("ok")["folder"], p(self.default_sub))

    def test_bad_folders_rejected(self):
        a_file = self.tmp / "afile.txt"
        a_file.write_text("x", encoding="utf-8")
        for folder in ("relative/ws", p(self.tmp / "missing"), p(a_file), ""):
            payload, status = self._route({"workspaces": [
                {"id": "bad", "name": "bad", "folder": folder}]})
            self.assertEqual(status, 400, folder)
            self.assertIsNone(self.ws("bad"))

    def test_bad_roots_rejected(self):
        a_file = self.tmp / "afile.txt"
        a_file.write_text("x", encoding="utf-8")
        root_before = self.index()["settings"]["rootWorkspace"]
        for root in ("", "relative/root", p(self.tmp / "missing"), p(a_file),
                     Path(self.tmp).anchor, "//server/share"):
            payload, status = self._route({"rootWorkspace": root})
            self.assertEqual(status, 400, root)
            self.assertIn("error", payload)
            self.assertEqual(self.index()["settings"]["rootWorkspace"], root_before)

    def test_existing_folder_cannot_leave_roots(self):
        payload, status = self._route({"workspaces": [
            {"id": "w1", "name": "w", "folder": p(self.outside), "legacy": True}]})
        self.assertEqual(status, 400)
        self.assertIn("工作区", payload["error"])
        self.assertEqual(self.ws("w1")["folder"], p(self.root_ws1))
        self.assertFalse(self.ws("w1")["legacy"])

    def test_root_change_restricts_new_folders_to_new_root(self):
        payload, status = self._route({"rootWorkspace": p(self.newroot)})
        self.assertEqual(status, 200, payload)
        payload, status = self._route({"workspaces": [
            {"id": "w-old", "name": "旧根", "folder": p(self.root_ws1)}]})
        self.assertEqual(status, 400, "root 变更后只允许新根（或默认工作区）内的新目录")
        payload, status = self._route({"workspaces": [
            {"id": "w-new", "name": "新根", "folder": p(self.newroot_ws)}]})
        self.assertEqual(status, 200, payload)
        self.assertIsNotNone(self.ws("w-new"))

    def test_unchanged_legacy_folder_allowed_and_marked_legacy(self):
        payload, status = self._route({"rootWorkspace": p(self.newroot)})
        self.assertEqual(status, 200, payload)
        # w1 仍指向旧根（未迁移）：按磁盘原值允许，并标记成旧路径（legacy）
        payload, status = self._route({"workspaces": [
            {"id": "w1", "name": "保留旧路径", "folder": p(self.root_ws1), "legacy": False},
            {"id": "w2", "name": "旧", "folder": p(self.legacy), "legacy": True}]})
        self.assertEqual(status, 200, payload)
        w1 = self.ws("w1")
        self.assertEqual(w1["folder"], p(self.root_ws1))
        self.assertTrue(w1["legacy"], "根变更后未迁移的既有工作区必须保持可用（legacy）")
        self.assertEqual([c["id"] for c in w1["convs"]], ["c1"])
        self.assertTrue(self.ws("w2")["legacy"])

    def test_root_only_save_creates_index_when_missing(self):
        panelsess.SESS_FILE.unlink()
        shutil.rmtree(panelsess.MSG_DIR, ignore_errors=True)
        payload, status = self._route({"rootWorkspace": p(self.root)})
        self.assertEqual(status, 200, payload)
        index = self.index()
        self.assertEqual(index["settings"]["rootWorkspace"], p(self.root))
        self.assertEqual(index["workspaces"], [])
        payload, status = self._route({"workspaces": [
            {"id": "w1", "name": "新", "folder": p(self.root_ws1)}]})
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.ws("w1")["convs"], [])

    def test_missing_body_or_bad_items_rejected(self):
        for bad in ({}, {"workspaces": "x"}, {"workspaces": ["x"]},
                    {"workspaces": [{"id": "", "folder": p(self.root_ws1)}]},
                    {"workspaces": [{"id": "w9"}]}):
            payload, status = self._route(bad)
            self.assertEqual(status, 400, bad)


class ImportOrderTest(unittest.TestCase):
    """独立解释器里先导入 authority：不能撞上 panelsess 末尾 re-export 的循环导入。"""

    def _run(self, code):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-c", "import sys; sys.path.insert(0, 'panel'); " + code],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60)
        self.assertEqual(proc.returncode, 0, (proc.stdout or "") + (proc.stderr or ""))
        self.assertIn("import-ok", proc.stdout or "")

    def test_authority_can_be_imported_first(self):
        # 复核复现的最小命令：只导入 authority（此前会 ImportError partially initialized）
        self._run("import core.panelsess_authority; print('import-ok')")
        self._run(
            "import core.panelsess_authority as a; import core.panelsess as p; "
            "assert p.merge_ui_state is a.merge_ui_state; "
            "assert p.set_conv_perm is a.set_conv_perm; "
            "assert p.apply_workspaces is a.apply_workspaces; "
            "assert p.sanitize_sessions_payload is a.sanitize_sessions_payload; "
            "assert a._ps() is p; print('import-ok')")
        # 先 panelsess 后 authority 的既有顺序也要正常
        self._run(
            "import core.panelsess as p; import core.panelsess_authority as a; "
            "assert a._ps() is p; print('import-ok')")


if __name__ == "__main__":
    unittest.main()
