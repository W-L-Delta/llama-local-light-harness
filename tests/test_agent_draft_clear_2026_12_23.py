# -*- coding: utf-8 -*-
"""提交提问时清理旧草稿（`sessions.append_many(clear_draft_if=...)` + SessionSink）。

背景：发送后前端只清内存里的 `conv.draft`，旧草稿仍留在服务端；回合结束 loadState
读回、重启 applyDraft 会把已发送内容又填进输入框。这里验证服务端在同一笔 CAS 里
“提问落库 + 旧草稿清空”，且不误清发送中重新输入的新草稿。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import http_support, sessions  # noqa: E402
from core import panelsess  # noqa: E402


def seed(draft=""):
    return {
        "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1", "updatedAt": 0,
        "workspaces": [{
            "id": "w1", "name": "草稿测试", "folder": "D:/ws", "includeListing": False,
            "convs": [{"id": "c1", "title": "新会话", "perm": "read", "model": "qwen",
                       "messages": [], "draft": draft}],
        }],
    }


class DraftClearCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-draft-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patches = [
            mock.patch.object(panelsess, "SESS_FILE", self.tmp / "chat-sessions.json"),
            mock.patch.object(panelsess, "MSG_DIR", self.tmp / "session-messages"),
            mock.patch.object(panelsess, "SESS_BACKUP_DIR", self.tmp / "backups"),
            mock.patch.object(panelsess, "DELETED_DIR", self.tmp / "backups" / "deleted"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        (self.tmp / "session-messages").mkdir()

    def _load(self, draft=""):
        panelsess.save_sessions(seed(draft))

    def _conv(self):
        return panelsess.load_sessions()["workspaces"][0]["convs"][0]

    def _user(self, text="你好"):
        return {"role": "user", "content": text, "at": 1}

    def test_matching_draft_is_cleared_with_user_message(self):
        self._load("已发送的内容")
        sessions.append("c1", self._user("已发送的内容"), clear_draft_if="已发送的内容")
        conv = self._conv()
        self.assertEqual(conv["draft"], "")
        self.assertEqual(len(conv["messages"]), 1, "提问照常落库")
        self.assertEqual(conv["messages"][0]["content"], "已发送的内容")

    def test_whitespace_around_draft_still_matches_trimmed_prompt(self):
        self._load("  已发送的内容 \n")
        sessions.append("c1", self._user("已发送的内容"), clear_draft_if="已发送的内容")
        self.assertEqual(self._conv()["draft"], "")

    def test_new_draft_typed_during_send_is_kept(self):
        self._load("下一条正在输入")
        sessions.append("c1", self._user("上一条已发送"), clear_draft_if="上一条已发送")
        conv = self._conv()
        self.assertEqual(conv["draft"], "下一条正在输入", "发送中重新输入的不同内容不能被清")
        self.assertEqual(conv["messages"][0]["content"], "上一条已发送")

    def test_no_clear_when_draft_is_empty(self):
        self._load("")
        sessions.append("c1", self._user("你好"), clear_draft_if="你好")
        self.assertEqual(self._conv()["draft"], "")
        self.assertEqual(len(self._conv()["messages"]), 1)

    def test_assistant_only_append_never_clears_draft(self):
        self._load("保留的草稿")
        sessions.append_many("c1", [{"role": "assistant", "content": "回答"}],
                             clear_draft_if="保留的草稿")
        self.assertEqual(self._conv()["draft"], "保留的草稿")

    def test_no_clear_without_option(self):
        self._load("保留的草稿")
        sessions.append("c1", self._user("x"))     # 旧调用方：不传 clear_draft_if
        self.assertEqual(self._conv()["draft"], "保留的草稿")

    def test_title_and_draft_clear_in_same_write(self):
        self._load("第一句")
        sessions.append("c1", self._user("第一句"), title="第一句", clear_draft_if="第一句")
        conv = self._conv()
        self.assertEqual(conv["title"], "第一句")
        self.assertEqual(conv["draft"], "")
        self.assertEqual(len(conv["messages"]), 1)

    def test_conflict_retry_keeps_messages_and_clears_draft(self):
        self._load("重试内容")
        real_save = panelsess.save_sessions
        calls = {"n": 0}

        def flaky(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                raise panelsess.SessionConflict("别处先写了")
            return real_save(payload)

        with mock.patch.object(panelsess, "save_sessions", side_effect=flaky):
            sessions.append("c1", self._user("重试内容"),
                            clear_draft_if="重试内容", attempts=3)
        conv = self._conv()
        self.assertEqual(calls["n"], 2)
        self.assertEqual(conv["draft"], "")
        self.assertEqual([m["content"] for m in conv["messages"]], ["重试内容"])


class SessionSinkDraftCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-draft-sink-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patches = [
            mock.patch.object(panelsess, "SESS_FILE", self.tmp / "chat-sessions.json"),
            mock.patch.object(panelsess, "MSG_DIR", self.tmp / "session-messages"),
            mock.patch.object(panelsess, "SESS_BACKUP_DIR", self.tmp / "backups"),
            mock.patch.object(panelsess, "DELETED_DIR", self.tmp / "backups" / "deleted"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        (self.tmp / "session-messages").mkdir()

    def _load(self, draft=""):
        panelsess.save_sessions(seed(draft))

    def _conv(self):
        return panelsess.load_sessions()["workspaces"][0]["convs"][0]

    def _user(self, text="你好"):
        return {"role": "user", "content": text, "at": 1}

    def _sink(self, draft_text=None):
        sink = http_support.SessionSink("c1", "标题")
        sink.draft_text = draft_text
        return sink

    def test_sink_clears_matching_draft_on_first_user_append(self):
        self._load("发出去的内容")
        sink = self._sink("发出去的内容")
        sink.append(self._user("发出去的内容"))
        conv = self._conv()
        self.assertEqual(conv["draft"], "")
        self.assertEqual(len(conv["messages"]), 1)

    def test_sink_without_draft_text_keeps_draft(self):
        self._load("保持")
        sink = self._sink(None)
        sink.append(self._user("保持"))
        self.assertEqual(self._conv()["draft"], "保持")

    def test_sink_append_many_does_not_clear_draft(self):
        self._load("别动")
        sink = self._sink("别动")
        sink.append_many([{"role": "assistant", "content": "答"}])
        self.assertEqual(self._conv()["draft"], "别动")

    def test_sink_second_append_does_not_clear_new_draft(self):
        self._load("第一句")
        sink = self._sink("第一句")
        sink.append(self._user("第一句"))
        # 回合中操作者又输入了新内容（内存草稿应留）；模拟服务端此时 draft 已更新
        data = panelsess.load_sessions()
        data["workspaces"][0]["convs"][0]["draft"] = "下一条"
        panelsess.save_sessions(data)
        sink.append({"role": "assistant", "content": "回答"})
        self.assertEqual(self._conv()["draft"], "下一条")


if __name__ == "__main__":
    unittest.main()
