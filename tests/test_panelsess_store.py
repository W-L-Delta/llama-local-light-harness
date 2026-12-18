# -*- coding: utf-8 -*-
"""会话分文件存储的单元测试（v0.2.5）。

钉住的约定：
- 索引不含消息；消息按会话分文件；读端拼回旧形状
- 只重写内容变化的会话文件
- 索引先备份再写，且只有元数据变化才留新备份
- 删除会话 → 消息文件先进 backups/deleted 再清走
- 会话文件缺失/索引损坏/旧单文件迁移 都能容错
- 会话 id 必须安全（不能借 ../ 写到目录外）
"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core import panelsess  # noqa: E402


def make_conv(cid, messages=None, **extra):
    conv = {
        "id": cid,
        "title": "会话 " + cid,
        "createdAt": 1700000000000,
        "perm": "read",
        "autoApprove": [],
        "trustAsked": [],
        "draft": "",
        "model": "base",
        "userPick": False,
        "ctxUsed": 12,
        "messages": messages if messages is not None else [
            {"role": "user", "content": "你好 " + cid},
            {"role": "assistant", "content": "收到 " + cid},
        ],
    }
    conv.update(extra)
    return conv


def make_payload(convs, updated_at=1):
    return {
        "v": 3,
        "settings": {"rootWorkspace": "D:/ws", "language": "en", "userName": "u"},
        "activeWs": "w1",
        "activeConv": convs[0]["id"] if convs else "",
        "updatedAt": updated_at,
        "workspaces": [{"id": "w1", "name": "工作区", "folder": "D:/ws", "convs": convs}],
    }


class SessionStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-sess-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self._old = (
            panelsess.SESS_FILE, panelsess.MSG_DIR,
            panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR,
        )
        panelsess.SESS_FILE = self.tmp / "chat-sessions.json"
        panelsess.MSG_DIR = self.tmp / "session-messages"
        panelsess.SESS_BACKUP_DIR = self.tmp / "backups"
        panelsess.DELETED_DIR = panelsess.SESS_BACKUP_DIR / "deleted"
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""

    def tearDown(self):
        (panelsess.SESS_FILE, panelsess.MSG_DIR,
         panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR) = self._old
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""

    # ---------------- 基本形状 ----------------
    def test_split_layout_roundtrip(self):
        convs = [make_conv("c1"), make_conv("c2", [{"role": "user", "content": "hi"}])]
        panelsess.save_sessions(make_payload(convs))

        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(index["settings"]["language"], "en")
        self.assertTrue(all("messages" not in c for w in index["workspaces"] for c in w["convs"]))
        self.assertEqual(index["workspaces"][0]["convs"][0]["draft"], "")
        self.assertTrue((panelsess.MSG_DIR / "c1.json").exists())
        self.assertTrue((panelsess.MSG_DIR / "c2.json").exists())

        loaded = panelsess.load_sessions()
        self.assertEqual(len(loaded["workspaces"][0]["convs"]), 2)
        got = loaded["workspaces"][0]["convs"][0]
        self.assertEqual(got["messages"], convs[0]["messages"])
        self.assertEqual(got["title"], convs[0]["title"])

    def test_queue_metadata_survives_roundtrip(self):
        conv = make_conv("c1")
        conv["queue"] = [{"id": "q1", "text": "下一个任务", "at": 123}]
        panelsess.save_sessions(make_payload([conv]))
        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(index["workspaces"][0]["convs"][0]["queue"][0]["text"], "下一个任务")
        loaded = panelsess.load_sessions()
        self.assertEqual(loaded["workspaces"][0]["convs"][0]["queue"][0]["text"], "下一个任务")

    def test_load_index_has_no_messages(self):
        panelsess.save_sessions(make_payload([make_conv("c1")]))
        index = panelsess.load_index()
        self.assertNotIn("messages", index["workspaces"][0]["convs"][0])

    def test_tools_sig_is_server_owned_and_survives_ui_save(self):
        """W8：服务端写 toolsSig 不进 CAS，也不被浏览器的 uiOnly 整包保存抹掉。"""
        panelsess.save_sessions(make_payload([make_conv("c1")], updated_at=7))
        sig = '{"perm":"read","tools":["read"]}'
        self.assertTrue(panelsess.set_conv_tools_sig("c1", sig))
        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(index["updatedAt"], 7, "服务端内部签名不该触发浏览器 409 重载")
        self.assertEqual(index["workspaces"][0]["convs"][0]["toolsSig"], sig)

        # 浏览器快照里没有 toolsSig（旧缓存/其它窗口）：合并时必须保留磁盘值
        merged = panelsess.merge_ui_state(make_payload([make_conv("c1")], updated_at=8))
        self.assertEqual(merged["workspaces"][0]["convs"][0]["toolsSig"], sig)
        panelsess.save_sessions(merged)
        self.assertEqual(
            panelsess.load_sessions()["workspaces"][0]["convs"][0]["toolsSig"], sig)
        self.assertFalse(panelsess.set_conv_tools_sig("no-such-conv", sig))

    def test_tools_notice_is_server_owned_and_survives_ui_save(self):
        """W8 持久说明：toolsNotice 不进 CAS、不被浏览器整包保存抹掉；None 保留 / 空串清除。"""
        panelsess.save_sessions(make_payload([make_conv("c1")], updated_at=7))
        sig = '{"perm":"read","tools":["read"]}'
        notice = "（系统提示：本会话工具权限已更新为「只读」。）"
        self.assertTrue(panelsess.set_conv_tools_state("c1", sig, notice))
        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(index["updatedAt"], 7, "服务端内部说明不该触发浏览器 409 重载")
        conv_meta = index["workspaces"][0]["convs"][0]
        self.assertEqual(conv_meta["toolsSig"], sig)
        self.assertEqual(conv_meta["toolsNotice"], notice)
        loaded_conv = panelsess.load_sessions()["workspaces"][0]["convs"][0]
        self.assertEqual(loaded_conv.get("toolsNotice"), notice,
                         "load_sessions 必须把 toolsNotice 带回会话，view.resolve 才能沿用它")

        # 浏览器快照里没有 toolsNotice：合并时必须保留磁盘值
        merged = panelsess.merge_ui_state(make_payload([make_conv("c1")], updated_at=8))
        merged_meta = merged["workspaces"][0]["convs"][0]
        self.assertEqual(merged_meta["toolsNotice"], notice)
        merged2 = panelsess.merge_ui_state(make_payload(
            [make_conv("c1", toolsNotice="浏览器伪造的旧值")], updated_at=8))
        self.assertEqual(merged2["workspaces"][0]["convs"][0]["toolsNotice"], notice)

        # 只更新签名（None）保留说明；显式空串清除说明
        sig2 = '{"perm":"write","tools":["read","write"]}'
        self.assertTrue(panelsess.set_conv_tools_sig("c1", sig2))
        self.assertEqual(panelsess.load_index()["workspaces"][0]["convs"][0]["toolsNotice"], notice)
        self.assertTrue(panelsess.set_conv_tools_state("c1", sig2, ""))
        self.assertNotIn("toolsNotice",
                         panelsess.load_index()["workspaces"][0]["convs"][0])

    def test_summary_roundtrip(self):
        conv = make_conv("c1", summary="要点", summaryUpTo=2)
        panelsess.save_sessions(make_payload([conv]))
        got = panelsess.load_sessions()["workspaces"][0]["convs"][0]
        self.assertEqual(got["summary"], "要点")
        self.assertEqual(got["summaryUpTo"], 2)

    # ---------------- 只写变化的会话 ----------------
    def test_only_changed_conv_rewritten(self):
        a, b = make_conv("a"), make_conv("b")
        panelsess.save_sessions(make_payload([a, b]))
        path_a = panelsess.MSG_DIR / "a.json"
        path_b = panelsess.MSG_DIR / "b.json"
        bytes_a, mtime_a = path_a.read_bytes(), path_a.stat().st_mtime_ns
        bytes_b, mtime_b = path_b.read_bytes(), path_b.stat().st_mtime_ns

        b["messages"].append({"role": "assistant", "content": "新的一句话"})
        panelsess.save_sessions(make_payload([a, b], updated_at=2))

        self.assertEqual(path_a.read_bytes(), bytes_a, "没变的会话不该被重写")
        self.assertEqual(path_a.stat().st_mtime_ns, mtime_a)
        self.assertNotEqual(path_b.read_bytes(), bytes_b)
        self.assertGreaterEqual(path_b.stat().st_mtime_ns, mtime_b)

    def test_draft_only_change_does_not_touch_messages_file(self):
        conv = make_conv("c1")
        panelsess.save_sessions(make_payload([conv]))
        path = panelsess.MSG_DIR / "c1.json"
        before = (path.read_bytes(), path.stat().st_mtime_ns)

        conv["draft"] = "正在输入…"
        panelsess.save_sessions(make_payload([conv], updated_at=3))

        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        self.assertEqual(panelsess.load_sessions()["workspaces"][0]["convs"][0]["draft"], "正在输入…")

    # ---------------- 备份 ----------------
    def test_index_backup_only_when_metadata_changes(self):
        conv = make_conv("c1")
        panelsess.save_sessions(make_payload([conv], updated_at=1))
        self.assertEqual(list(panelsess.SESS_BACKUP_DIR.glob("chat-sessions-*.json")), [])

        # 只改 updatedAt：索引内容没变，不留新备份
        panelsess.save_sessions(make_payload([conv], updated_at=2))
        self.assertEqual(list(panelsess.SESS_BACKUP_DIR.glob("chat-sessions-*.json")), [])

        conv["title"] = "改个名"
        panelsess.save_sessions(make_payload([conv], updated_at=3))
        self.assertEqual(len(list(panelsess.SESS_BACKUP_DIR.glob("chat-sessions-*.json"))), 1)

    # ---------------- 删除收敛 ----------------
    def test_deleted_conv_is_archived_and_removed(self):
        a, b = make_conv("a"), make_conv("b")
        panelsess.save_sessions(make_payload([a, b]))
        self.assertTrue((panelsess.MSG_DIR / "b.json").exists())

        panelsess.save_sessions(make_payload([a], updated_at=2))

        self.assertFalse((panelsess.MSG_DIR / "b.json").exists())
        archived = list(panelsess.DELETED_DIR.glob("*-b.json"))
        self.assertEqual(len(archived), 1, "被删会话应先留档")
        self.assertEqual(json.loads(archived[0].read_text(encoding="utf-8"))["id"], "b")

    def test_orphan_cleanup_waits_for_index(self):
        panelsess.save_sessions(make_payload([make_conv("a")]))
        (panelsess.MSG_DIR / "ghost.json").write_text('{"id":"ghost","messages":[]}', encoding="utf-8")
        panelsess.save_sessions(make_payload([make_conv("a")], updated_at=2))
        self.assertFalse((panelsess.MSG_DIR / "ghost.json").exists())

    # ---------------- 容错 ----------------
    def test_missing_conv_file_returns_empty_messages(self):
        panelsess.save_sessions(make_payload([make_conv("a"), make_conv("b")]))
        (panelsess.MSG_DIR / "b.json").unlink()

        data = panelsess.load_sessions()
        self.assertEqual(len(data["workspaces"][0]["convs"]), 2)
        conv_b = [c for c in data["workspaces"][0]["convs"] if c["id"] == "b"][0]
        self.assertEqual(conv_b["messages"], [])

    def test_corrupt_conv_file_is_tolerated(self):
        panelsess.save_sessions(make_payload([make_conv("a")]))
        (panelsess.MSG_DIR / "a.json").write_text("{坏掉的", encoding="utf-8")
        data = panelsess.load_sessions()
        self.assertEqual(data["workspaces"][0]["convs"][0]["messages"], [])

    def test_legacy_file_is_migrated_in_place(self):
        old = {
            "settings": {"language": "zh"},
            "activeWs": "w1",
            "activeConv": "c1",
            "updatedAt": 99,
            "workspaces": [{"id": "w1", "name": "旧工作区", "convs": [
                make_conv("c1", [{"role": "user", "content": "旧消息"}]),
            ]}],
        }
        panelsess.SESS_FILE.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        raw_old = panelsess.SESS_FILE.read_bytes()

        data = panelsess.load_sessions()
        self.assertEqual(data["workspaces"][0]["convs"][0]["messages"][0]["content"], "旧消息")
        self.assertEqual(data["settings"]["language"], "zh")

        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        self.assertNotIn("messages", index["workspaces"][0]["convs"][0])
        legacy = list(self.tmp.glob("chat-sessions.legacy-*.json"))
        self.assertEqual(len(legacy), 1)
        self.assertEqual(legacy[0].read_bytes(), raw_old, "旧文件要原样留一份")

    def test_corrupt_index_rebuilds_from_messages(self):
        panelsess.save_sessions(make_payload([make_conv("a"), make_conv("b")]))
        panelsess.SESS_FILE.write_text("not json at all", encoding="utf-8")

        data = panelsess.load_sessions()
        ids = [c["id"] for c in data["workspaces"][0]["convs"]]
        self.assertEqual(sorted(ids), ["a", "b"])
        self.assertTrue(any(c["messages"] for c in data["workspaces"][0]["convs"]))
        self.assertEqual(len(list(self.tmp.glob("chat-sessions.corrupt-*.json"))), 1)
        # 重建后的索引可被后续保存正常覆盖
        panelsess.save_sessions(make_payload([make_conv("a")], updated_at=5))

    # ---------------- 安全与并发 ----------------
    def test_unsafe_conv_id_is_rejected(self):
        evil = make_conv("../../escape")
        panelsess.save_sessions(make_payload([evil]))

        self.assertFalse((self.tmp / "escape.json").exists())
        self.assertFalse((self.tmp.parent / "escape.json").exists())
        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(index["workspaces"][0]["convs"], [])

    def test_duplicate_ids_kept_once(self):
        panelsess.save_sessions(make_payload([make_conv("dup"), make_conv("dup", [{"role": "user", "content": "x"}])]))
        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(index["workspaces"][0]["convs"]), 1)

    def test_concurrent_saves_leave_valid_files(self):
        conv = make_conv("c1")
        errors = []

        def worker(n):
            try:
                panelsess.save_sessions(make_payload([make_conv("c1")], updated_at=100 + n))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        json.loads((panelsess.MSG_DIR / "c1.json").read_text(encoding="utf-8"))
        self.assertEqual(list(panelsess.MSG_DIR.glob("*.tmp")), [])

    def test_stale_snapshot_rejected_without_archiving(self):
        # 多窗口：B 基于旧 updatedAt 的整包写必须被拒，不能把 A 的新会话挤掉
        panelsess.save_sessions(make_payload([make_conv("a")], updated_at=100))
        p2 = make_payload([make_conv("a"), make_conv("b")], updated_at=200)
        p2["baseUpdatedAt"] = 100
        panelsess.save_sessions(p2)

        stale = make_payload([make_conv("a")], updated_at=300)
        stale["baseUpdatedAt"] = 100
        with self.assertRaises(panelsess.SessionConflict):
            panelsess.save_sessions(stale)
        index = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        ids = [c["id"] for c in index["workspaces"][0]["convs"]]
        self.assertEqual(ids, ["a", "b"])   # B 的旧快照没把 A 的 b 挤掉

    def test_bad_payload_rejected(self):
        with self.assertRaises(ValueError):
            panelsess.save_sessions({"nope": 1})


class UiStateTitleMergeTest(unittest.TestCase):
    """浏览器整包保存不能把服务端标题覆盖回「新会话」（2026-12-13 标题回归）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-title-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self._old = (
            panelsess.SESS_FILE, panelsess.MSG_DIR,
            panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR,
        )
        panelsess.SESS_FILE = self.tmp / "chat-sessions.json"
        panelsess.MSG_DIR = self.tmp / "session-messages"
        panelsess.SESS_BACKUP_DIR = self.tmp / "backups"
        panelsess.DELETED_DIR = panelsess.SESS_BACKUP_DIR / "deleted"
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""

    def tearDown(self):
        (panelsess.SESS_FILE, panelsess.MSG_DIR,
         panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR) = self._old
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""

    def _seed(self, title: str) -> None:
        payload = make_payload([make_conv("c1", title=title)])
        panelsess.save_sessions(payload)

    def _ui_payload(self, title: str):
        p = make_payload([make_conv("c1", title=title)])
        p["uiOnly"] = True
        p.pop("updatedAt", None)
        return p

    def test_stale_default_title_does_not_clobber(self):
        self._seed("第一轮的问题")
        merged = panelsess.merge_ui_state(self._ui_payload("新会话"))
        conv = merged["workspaces"][0]["convs"][0]
        self.assertEqual(conv["title"], "第一轮的问题")

    def test_explicit_rename_wins(self):
        self._seed("第一轮的问题")
        merged = panelsess.merge_ui_state(self._ui_payload("我自己改的名字"))
        conv = merged["workspaces"][0]["convs"][0]
        self.assertEqual(conv["title"], "我自己改的名字")

    def test_new_conversation_keeps_client_title(self):
        self._seed("第一轮的问题")
        p = make_payload([make_conv("c1", title="第一轮的问题"), make_conv("c2", title="新会话")])
        p["uiOnly"] = True
        merged = panelsess.merge_ui_state(p)
        convs = merged["workspaces"][0]["convs"]
        self.assertEqual([c["title"] for c in convs], ["第一轮的问题", "新会话"])

    def test_ui_save_without_settings_keeps_disk_settings(self):
        """不带 settings 的 UI 保存不能把总工作区等全局设置清空（2026-12-13 教训）。"""
        self._seed("第一轮的问题")
        p = self._ui_payload("第一轮的问题")
        p.pop("settings", None)
        merged = panelsess.merge_ui_state(p)
        self.assertEqual(merged["settings"]["rootWorkspace"], "D:/ws")

    def test_ui_save_partial_settings_merges_with_disk(self):
        self._seed("第一轮的问题")
        p = self._ui_payload("第一轮的问题")
        p["settings"] = {"language": "zh"}      # 只带一个键
        merged = panelsess.merge_ui_state(p)
        self.assertEqual(merged["settings"]["language"], "zh")
        self.assertEqual(merged["settings"]["rootWorkspace"], "D:/ws")
        self.assertEqual(merged["settings"]["userName"], "u")


class ChatConfigDefaultsTest(unittest.TestCase):
    def test_missing_threshold_defaults_to_75_percent(self):
        self.assertEqual(panelsess.chat_cfg({})["sum_threshold"], 0.75)

    def test_invalid_threshold_falls_back_to_75_percent(self):
        self.assertEqual(panelsess.chat_cfg({"chat": {"sum_threshold": "oops"}})["sum_threshold"], 0.75)

    def test_explicit_threshold_is_honoured(self):
        self.assertEqual(panelsess.chat_cfg({"chat": {"sum_threshold": "0.50"}})["sum_threshold"], 0.5)


class AtomicWriteRetryTest(unittest.TestCase):
    """Windows 并发读时 os.replace 会 WinError 5（CI 六线程用例抓到过）：写盘要短暂重试。"""

    def test_permission_error_is_retried(self):
        tmp = Path(tempfile.mkdtemp(prefix="panel-atomic-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        target = tmp / "x.json"
        calls = {"n": 0}
        real = panelsess.os.replace

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError(13, "file in use")
            return real(src, dst)

        with mock.patch.object(panelsess.os, "replace", flaky):
            panelsess._atomic_write(target, '{"a": 1}')
        self.assertEqual(calls["n"], 3, "前两次 WinError 5 要重试")
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"a": 1})


if __name__ == "__main__":
    unittest.main()
