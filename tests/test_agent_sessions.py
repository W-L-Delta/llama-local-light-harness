# -*- coding: utf-8 -*-
"""阶段 3：agent 侧写会话（`panel/agent/sessions.py`）。

要点：
- 落库走既有 CAS：读整包 → 追加 → `baseUpdatedAt` 用读到的、`updatedAt` 换新值 → 保存；
- 撞上 SessionConflict 就重读重试，最多三次；失败要明确报错，不能假装写成功；
- `updatedAt` 必须换新值：沿用它原来的值会让浏览器的 `syncedAt` 继续匹配，
  多窗口冲突检测形同虚设（这是本模块最容易写错的一行）。
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import sessions  # noqa: E402
from core import panelsess  # noqa: E402


def seed():
    """一个最小会话库：一个工作区、一个会话、没有消息。"""
    return {
        "v": 1,
        "settings": {},
        "workspaces": [{
            "id": "w1", "name": "测试", "folder": "D:/ws", "includeListing": False,
            "convs": [{"id": "c1", "title": "新会话", "perm": "read", "model": "qwen",
                       "messages": []}],
        }],
        "activeWs": "w1",
        "activeConv": "c1",
        "updatedAt": 0,
    }


class SessionsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-sessions-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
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
        panelsess.save_sessions(seed())

    def _messages(self):
        return sessions.load_messages("c1")

    def _conv(self):
        return panelsess.load_sessions()["workspaces"][0]["convs"][0]

    def test_title_is_only_set_while_default(self):
        """迁移前 `autoTitle()` 只在标题还是「新会话」时改名。"""
        sessions.append("c1", {"role": "user", "content": "一"}, title="一")
        self.assertEqual(self._conv()["title"], "一")
        sessions.append("c1", {"role": "user", "content": "二"}, title="二")
        self.assertEqual(self._conv()["title"], "一", "操作者改过的标题不能被下一条消息冲掉")

    def test_ctx_used_follows_the_last_real_usage(self):
        """上下文占用要写回真实 usage（旧路径 tools.js:406），否则占用环退回字符估算。"""
        sessions.append("c1", {"role": "assistant", "content": "答",
                               "meta": {"p": 100, "c": 20, "t": 120}})
        self.assertEqual(self._conv()["ctxUsed"], 120)
        sessions.append("c1", {"role": "assistant", "content": "", "interrupted": True,
                               "meta": {"p": 0, "c": 0, "t": 0}})
        sessions.append("c1", {"role": "assistant", "content": "", "failed": True,
                               "meta": {"p": 0, "c": 0, "t": 0}})
        self.assertEqual(self._conv()["ctxUsed"], 120, "中断/失败轮不能用 0 覆盖")

    def test_append_writes_message(self):
        out = sessions.append("c1", {"role": "user", "content": "你好"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["attempts"], 1)
        self.assertEqual(self._messages(), [{"role": "user", "content": "你好"}])

    def test_append_many_is_one_write(self):
        sessions.append_many("c1", [
            {"role": "assistant", "content": "读一下"},
            {"role": "tool", "tool_call_id": "c1", "content": "内容"},
        ])
        self.assertEqual([m["role"] for m in self._messages()], ["assistant", "tool"])

    def test_updated_at_is_bumped(self):
        before = panelsess.load_index()["updatedAt"]
        sessions.append("c1", {"role": "user", "content": "x"})
        after = panelsess.load_index()["updatedAt"]
        self.assertGreater(after, before, "updatedAt 必须换新值，否则多窗口冲突检测失效")

    def test_conflict_retries_then_succeeds(self):
        real = panelsess.save_sessions
        calls = {"n": 0}

        def flaky(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                raise panelsess.SessionConflict("另一个窗口刚写过")
            return real(payload)

        with mock.patch.object(panelsess, "save_sessions", flaky):
            out = sessions.append("c1", {"role": "user", "content": "x"})
        self.assertEqual(out["attempts"], 2)
        self.assertEqual(len(self._messages()), 1)

    def test_conflict_gives_up_after_attempts(self):
        with mock.patch.object(panelsess, "save_sessions",
                               side_effect=panelsess.SessionConflict("no")):
            with self.assertRaises(sessions.SessionWriteError) as ctx:
                sessions.append("c1", {"role": "user", "content": "x"}, attempts=2)
        self.assertIn("反复修改", str(ctx.exception))
        self.assertNotIn("Traceback", str(ctx.exception))

    def test_unknown_conv_is_a_write_error(self):
        with self.assertRaises(sessions.SessionWriteError):
            sessions.append("nope", {"role": "user", "content": "x"})

    def test_empty_store_is_a_write_error(self):
        (self.tmp / "chat-sessions.json").unlink()
        with self.assertRaises(sessions.SessionWriteError):
            sessions.append("c1", {"role": "user", "content": "x"})

    def test_empty_message_list_is_a_noop(self):
        out = sessions.append_many("c1", [])
        self.assertTrue(out["ok"])
        self.assertEqual(out["attempts"], 0)
        self.assertEqual(self._messages(), [])

    def test_read_messages_returns_copies(self):
        sessions.append("c1", {"role": "user", "content": "x"})
        first = sessions.load_messages("c1")
        first[0]["content"] = "改坏了"
        self.assertEqual(sessions.load_messages("c1")[0]["content"], "x")

    def test_title_written_with_messages(self):
        sessions.append_many("c1", [{"role": "user", "content": "x"}], title="第一句 问题")
        index = panelsess.load_index()
        conv = index["workspaces"][0]["convs"][0]
        self.assertEqual(conv["title"], "第一句 问题")

    def test_title_is_optional(self):
        before = panelsess.load_index()["workspaces"][0]["convs"][0]["title"]
        sessions.append("c1", {"role": "assistant", "content": "y"})
        after = panelsess.load_index()["workspaces"][0]["convs"][0]["title"]
        self.assertEqual(after, before, "不传 title 时不能覆盖操作者改过的标题")

    def test_delete_last_turn_and_adjust_summary_cut(self):
        sessions.append_many("c1", [
            {"role": "user", "content": "旧问"},
            {"role": "assistant", "content": "旧答"},
            {"role": "user", "content": "新问"},
            {"role": "assistant", "content": "新答"},
        ])
        sessions.set_summary("c1", "摘要", 3)
        out = sessions.delete_turn("c1")
        self.assertEqual(out["removed"], 2)
        self.assertEqual([m["content"] for m in self._messages()], ["旧问", "旧答"])
        self.assertEqual(sessions.read_meta("c1")["summary_up_to"], 2)

    def test_delete_interrupted_turn_by_index_keeps_later_turns(self):
        sessions.append_many("c1", [
            {"role": "user", "content": "中断问", "interrupted": True},
            {"role": "assistant", "content": "半截", "interrupted": True},
            {"role": "user", "content": "正常问"},
            {"role": "assistant", "content": "正常答"},
        ])
        out = sessions.delete_turn("c1", 0)
        self.assertEqual(out["removed"], 2)
        self.assertEqual([m["content"] for m in self._messages()], ["正常问", "正常答"])

    def test_delete_normal_turn_does_not_cross_next_user(self):
        """B-04 跨轮回归：`[u1,a1,u2,a2,u3!,a3!]` 删 index=0 只能删前 2 条。

        旧实现一直向后扫到 u3 的中断 assistant，会把 6 条全删掉。
        """
        sessions.append_many("c1", [
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "u3", "interrupted": True},
            {"role": "assistant", "content": "a3", "interrupted": True},
        ])
        out = sessions.delete_turn("c1", 0)
        self.assertEqual(out["removed"], 2)
        self.assertEqual([m["content"] for m in self._messages()],
                         ["u2", "a2", "u3", "a3"])

    def test_delete_interrupted_turn_with_tool_messages(self):
        """轮内工具往返与中断占位一起删；仍不越过下一条 user。"""
        sessions.append_many("c1", [
            {"role": "user", "content": "问1"},
            {"role": "assistant", "content": "想调工具", "tool_calls": [{"id": "t1"}]},
            {"role": "tool", "tool_call_id": "t1", "content": "结果"},
            {"role": "assistant", "content": "半截", "interrupted": True},
            {"role": "user", "content": "问2"},
            {"role": "assistant", "content": "答2"},
        ])
        out = sessions.delete_turn("c1", 0)
        self.assertEqual(out["removed"], 4)
        self.assertEqual([m["content"] for m in self._messages()], ["问2", "答2"])

    def test_delete_turn_index_covers_whole_turn_including_failed_placeholder(self):
        """失败占位也在当前轮内；整轮删除到下一轮 user 之前。"""
        sessions.append_many("c1", [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "半截", "failed": True},
            {"role": "assistant", "content": "同轮残余"},
            {"role": "user", "content": "下一问"},
            {"role": "assistant", "content": "下一答"},
        ])
        out = sessions.delete_turn("c1", 0)
        self.assertEqual(out["removed"], 3)
        self.assertEqual([m["content"] for m in self._messages()],
                         ["下一问", "下一答"])

    def test_mark_last_user_interrupted(self):
        sessions.append("c1", {"role": "user", "content": "问"})
        sessions.append("c1", {"role": "assistant", "content": "半截", "interrupted": True})
        self.assertTrue(sessions.mark_last_user_interrupted("c1"))
        messages = self._messages()
        self.assertTrue(messages[0]["interrupted"], "提问上要带标记（前端据此给删除入口）")
        # 已经标过的不重复写
        self.assertTrue(sessions.mark_last_user_interrupted("c1"))

    def test_mark_without_user_message(self):
        sessions.append("c1", {"role": "assistant", "content": "x"})
        self.assertFalse(sessions.mark_last_user_interrupted("c1"))

    def test_mark_last_user_perm_changed(self):
        sessions.append("c1", {"role": "user", "content": "问"})
        self.assertTrue(sessions.mark_last_user_perm_changed("c1"))
        messages = self._messages()
        self.assertTrue(messages[0]["perm_changed"], "W8-03 分隔标记要落在提问上")
        self.assertNotIn("interrupted", messages[0], "权限标记与中断标记互不影响")

    def test_concurrent_appends_do_not_lose_messages(self):
        """多线程同时写（服务端控制面的真实形态：每个连接一个线程）。

        CAS 的重试成本很高，进程内先串行化：所有消息都要在，顺序不限。
        """
        import threading

        errors = []

        def worker(index):
            try:
                sessions.append("c1", {"role": "user", "content": f"m{index}"})
            except Exception as exc:  # noqa: BLE001 - 收集起来一起断言
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [], f"并发写不应失败：{errors}")
        contents = sorted(m["content"] for m in self._messages())
        self.assertEqual(contents, [f"m{i}" for i in range(8)], "不能丢消息")

    def test_drop_after_last_user_for_regen(self):
        sessions.append_many("c1", [
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答"},
            {"role": "user", "content": "第二问"},
            {"role": "assistant", "content": "第二答"},
            {"role": "tool", "tool_call_id": "c", "content": "工具"},
            {"role": "assistant", "content": "第二答续"},
        ])
        kept = sessions.drop_after_last_user("c1")
        self.assertEqual(kept["content"], "第二问")
        self.assertEqual([m["content"] for m in self._messages()],
                         ["第一问", "第一答", "第二问"])

    def test_drop_without_trailing_answer_is_none(self):
        sessions.append("c1", {"role": "user", "content": "刚提问"})
        self.assertIsNone(sessions.drop_after_last_user("c1"))
        self.assertEqual(len(self._messages()), 1, "不该把提问本身删掉")

    def test_drop_without_user_is_none(self):
        sessions.append("c1", {"role": "assistant", "content": "孤儿回答"})
        self.assertIsNone(sessions.drop_after_last_user("c1"))

    def test_find_conv_across_workspaces(self):
        data = seed()
        data["workspaces"].append({"id": "w2", "folder": "", "convs": [{"id": "c2"}]})
        self.assertEqual(sessions.find_conv(data, "c2")["id"], "c2")
        self.assertIsNone(sessions.find_conv(data, "c3"))


def meta(sid: str = "sum_1", *, frm: int = 0, upto: int = 2, text: str = "摘要",
         reason: str = "threshold", **extra) -> dict:
    """一条与 `summarize.build_meta` 同形的摘要记录。"""
    data = {"id": sid, "from": frm, "upto": upto, "summary": text,
            "createdAt": 1700000000000, "model": "qwen", "lang": "zh",
            "reason": reason, "chars": len(text), "estBefore": 100,
            "estAfter": 50, "used": 80, "limit": 1000}
    data.update(extra)
    return data


class SummaryMetaCase(SessionsCase):
    """`set_summary(meta=...)`：summaryMeta / summaryHistory 服务端记录。"""

    def _seed_versions(self, count: int = 3):
        for i in range(1, count + 1):
            sessions.set_summary("c1", f"摘要{i}", i * 2,
                                 meta=meta(f"sum_{i}", upto=i * 2, text=f"摘要{i}"))

    def test_set_summary_with_meta_persists_record_and_resets_ctx_used(self):
        sessions.append("c1", {"role": "assistant", "content": "答",
                               "meta": {"t": 500}})
        self.assertEqual(self._conv()["ctxUsed"], 500)
        record = meta("sum_1", upto=2, text="第一版")
        out = sessions.set_summary("c1", "第一版", 2, meta=record)
        self.assertTrue(out["ok"])
        self.assertEqual(out["summaryMeta"]["id"], "sum_1")
        conv = self._conv()
        self.assertEqual(conv["summary"], "第一版")
        self.assertEqual(conv["summaryUpTo"], 2)
        self.assertEqual(conv["ctxUsed"], 0, "摘要落地后占用按裁剪后的历史重算")
        self.assertEqual(conv["summaryMeta"], record)
        self.assertEqual(conv["summaryHistory"], [])
        loaded = sessions.read_meta("c1")
        self.assertEqual(loaded["summary_meta"], record)
        self.assertEqual(loaded["summary_history"], [])
        indexed = panelsess.load_index()["workspaces"][0]["convs"][0]
        self.assertEqual(indexed["summaryMeta"], record)
        self.assertEqual(indexed["summaryHistory"], [])

    def test_set_summary_without_meta_keeps_record_and_history(self):
        self._seed_versions(2)
        before = self._conv()
        out = sessions.set_summary("c1", "手工摘要", 4)
        self.assertNotIn("summaryMeta", out)
        conv = self._conv()
        self.assertEqual(conv["summary"], "手工摘要")
        self.assertEqual(conv["summaryUpTo"], 4)
        self.assertEqual(conv["summaryMeta"], before["summaryMeta"])
        self.assertEqual(conv["summaryHistory"], before["summaryHistory"])

    def test_history_is_newest_first_and_capped_at_eight(self):
        for i in range(1, 12):
            sessions.set_summary("c1", f"摘要{i}", i * 2,
                                 meta=meta(f"sum_{i}", upto=i * 2, text=f"摘要{i}"))
        conv = self._conv()
        self.assertEqual(conv["summaryMeta"]["id"], "sum_11")
        history = conv["summaryHistory"]
        self.assertEqual(len(history), sessions.SUMMARY_HISTORY_MAX)
        self.assertEqual(sessions.SUMMARY_HISTORY_MAX, 8)
        self.assertEqual([item["id"] for item in history],
                         [f"sum_{i}" for i in range(10, 2, -1)])
        self.assertEqual([item["summary"] for item in history],
                         [f"摘要{i}" for i in range(10, 2, -1)])
        self.assertEqual(history[0]["summary"], "摘要10", "旧的当前摘要放最前")

    def test_same_id_does_not_duplicate_old_current(self):
        sessions.set_summary("c1", "一", 1, meta=meta("sum_x", upto=1, text="一"))
        sessions.set_summary("c1", "二", 2, meta=meta("sum_x", upto=2, text="二"))
        conv = self._conv()
        self.assertEqual(conv["summaryHistory"], [])
        self.assertEqual(conv["summaryMeta"]["summary"], "二")

    def test_record_summary_upto_chars_follow_written_values(self):
        sessions.set_summary("c1", "实际摘要", 3,
                             meta=meta("sum_1", upto=99, text="记录的"))
        record = self._conv()["summaryMeta"]
        self.assertEqual(record["summary"], "实际摘要")
        self.assertEqual(record["upto"], 3)
        self.assertEqual(record["chars"], len("实际摘要"))

    def test_meta_without_id_gets_generated_one(self):
        record = meta("", text="摘要")
        record.pop("id")
        sessions.set_summary("c1", "摘要", 1, meta=record)
        current = self._conv()["summaryMeta"]
        self.assertTrue(current["id"].startswith("sum_"))
        self.assertEqual(len(current["id"]), len("sum_") + 12)

    def test_conflict_retry_does_not_duplicate_history(self):
        self._seed_versions(1)
        real = panelsess.save_sessions
        calls = {"n": 0}

        def flaky(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                raise panelsess.SessionConflict("另一个窗口刚写过")
            return real(payload)

        with mock.patch.object(panelsess, "save_sessions", flaky):
            out = sessions.set_summary("c1", "摘要2", 2,
                                       meta=meta("sum_2", upto=2, text="摘要2"))
        self.assertEqual(out["attempts"], 2)
        conv = self._conv()
        self.assertEqual(conv["summaryMeta"]["id"], "sum_2")
        self.assertEqual([item["id"] for item in conv["summaryHistory"]], ["sum_1"])

    def test_write_failure_leaves_old_summary_and_history(self):
        self._seed_versions(2)
        before = self._conv()
        with mock.patch.object(panelsess, "save_sessions",
                               side_effect=panelsess.SessionConflict("no")):
            with self.assertRaises(sessions.SessionWriteError):
                sessions.set_summary("c1", "新摘要", 9,
                                     meta=meta("sum_9", upto=9, text="新摘要"),
                                     attempts=2)
        after = self._conv()
        self.assertEqual(after["summary"], before["summary"])
        self.assertEqual(after["summaryUpTo"], before["summaryUpTo"])
        self.assertEqual(after["summaryMeta"], before["summaryMeta"])
        self.assertEqual(after["summaryHistory"], before["summaryHistory"])
        self.assertEqual(after["ctxUsed"], before["ctxUsed"])

    def test_read_meta_old_session_without_record(self):
        loaded = sessions.read_meta("c1")
        self.assertIsNone(loaded["summary_meta"])
        self.assertEqual(loaded["summary_history"], [])


class SummaryRollbackCase(SessionsCase):
    """`rollback_summary`：恢复旧摘要/记录、裁剪历史、CAS 与失败语义。"""

    def _seed_versions(self, count: int = 3):
        sessions.append_many("c1", [
            {"role": "user", "content": "问1"}, {"role": "assistant", "content": "答1"},
            {"role": "user", "content": "问2"}, {"role": "assistant", "content": "答2"},
            {"role": "user", "content": "问3"}, {"role": "assistant", "content": "答3"},
            {"role": "user", "content": "问4"}, {"role": "assistant", "content": "答4"},
        ])
        for i in range(1, count + 1):
            sessions.set_summary("c1", f"摘要{i}", i * 2,
                                 meta=meta(f"sum_{i}", upto=i * 2, text=f"摘要{i}"))

    def test_default_rolls_back_to_previous_and_trims_history(self):
        self._seed_versions(3)
        sessions.append("c1", {"role": "assistant", "content": "后续",
                               "meta": {"t": 777}})
        messages_before = self._messages()
        self.assertEqual(self._conv()["ctxUsed"], 777)
        out = sessions.rollback_summary("c1")
        self.assertTrue(out["ok"])
        self.assertEqual(out["conv"], "c1")
        self.assertEqual(out["summary"], "摘要2")
        self.assertEqual(out["summaryUpTo"], 4)
        self.assertEqual(out["summaryMeta"]["id"], "sum_2")
        self.assertEqual([item["id"] for item in out["summaryHistory"]], ["sum_1"])
        conv = self._conv()
        self.assertEqual(conv["summary"], "摘要2")
        self.assertEqual(conv["summaryUpTo"], 4)
        self.assertEqual(conv["ctxUsed"], 0)
        self.assertEqual(conv["summaryMeta"]["id"], "sum_2")
        self.assertEqual([item["id"] for item in conv["summaryHistory"]], ["sum_1"])
        self.assertEqual(self._messages(), messages_before, "回滚不动消息数组")
        self.assertEqual(sessions.read_meta("c1")["summary"], "摘要2")

    def test_specific_middle_id_keeps_older_history(self):
        self._seed_versions(3)
        out = sessions.rollback_summary("c1", "sum_2")
        self.assertEqual(out["summaryMeta"]["id"], "sum_2")
        self.assertEqual(out["summary"], "摘要2")
        self.assertEqual([item["id"] for item in out["summaryHistory"]], ["sum_1"])

    def test_specific_oldest_discards_target_and_newer(self):
        self._seed_versions(3)
        out = sessions.rollback_summary("c1", "sum_1")
        self.assertEqual(out["summaryMeta"]["id"], "sum_1")
        self.assertEqual(out["summary"], "摘要1")
        self.assertEqual(out["summaryUpTo"], 2)
        self.assertEqual(out["summaryHistory"], [])

    def test_current_id_is_noop_without_write(self):
        self._seed_versions(3)
        before = self._conv()
        index_before = panelsess.load_index()["updatedAt"]
        out = sessions.rollback_summary("c1", "sum_3")
        self.assertTrue(out["ok"])
        self.assertEqual(out["attempts"], 0)
        self.assertEqual(out["summaryMeta"]["id"], "sum_3")
        self.assertEqual([item["id"] for item in out["summaryHistory"]],
                         ["sum_2", "sum_1"])
        after = self._conv()
        self.assertEqual(after["summaryMeta"], before["summaryMeta"])
        self.assertEqual(after["summaryHistory"], before["summaryHistory"])
        self.assertEqual(panelsess.load_index()["updatedAt"], index_before)

    def test_repeated_rollback_walks_back_until_empty(self):
        self._seed_versions(3)
        self.assertEqual(sessions.rollback_summary("c1")["summaryMeta"]["id"], "sum_2")
        self.assertEqual(sessions.rollback_summary("c1")["summaryMeta"]["id"], "sum_1")
        with self.assertRaises(ValueError) as ctx:
            sessions.rollback_summary("c1")
        self.assertIn("没有可回滚的历史摘要", str(ctx.exception))

    def test_no_history_raises_value_error_and_keeps_store(self):
        sessions.append("c1", {"role": "user", "content": "问"})
        before = self._conv()
        with self.assertRaises(ValueError):
            sessions.rollback_summary("c1")
        self.assertEqual(self._conv()["summary"], before["summary"])

    def test_single_version_without_history_rejects_default(self):
        self._seed_versions(1)
        with self.assertRaises(ValueError):
            sessions.rollback_summary("c1")
        out = sessions.rollback_summary("c1", "sum_1")
        self.assertEqual(out["summaryMeta"]["id"], "sum_1")

    def test_unknown_target_id_raises(self):
        self._seed_versions(3)
        with self.assertRaises(ValueError):
            sessions.rollback_summary("c1", "sum_404")

    def test_unknown_conv_raises_not_found(self):
        with self.assertRaises(sessions.SessionNotFound) as ctx:
            sessions.rollback_summary("nope")
        self.assertIsInstance(ctx.exception, sessions.SessionWriteError)

    def test_write_failure_keeps_current_summary_and_history(self):
        self._seed_versions(3)
        before = self._conv()
        with mock.patch.object(panelsess, "save_sessions",
                               side_effect=panelsess.SessionConflict("no")):
            with self.assertRaises(sessions.SessionWriteError):
                sessions.rollback_summary("c1", attempts=2)
        after = self._conv()
        self.assertEqual(after["summary"], before["summary"])
        self.assertEqual(after["summaryMeta"], before["summaryMeta"])
        self.assertEqual(after["summaryHistory"], before["summaryHistory"])
        self.assertEqual(after["summaryUpTo"], before["summaryUpTo"])

    def test_conflict_retry_succeeds(self):
        self._seed_versions(3)
        real = panelsess.save_sessions
        calls = {"n": 0}

        def flaky(payload):
            calls["n"] += 1
            if calls["n"] == 1:
                raise panelsess.SessionConflict("另一个窗口刚写过")
            return real(payload)

        with mock.patch.object(panelsess, "save_sessions", flaky):
            out = sessions.rollback_summary("c1")
        self.assertEqual(out["attempts"], 2)
        self.assertEqual(self._conv()["summaryMeta"]["id"], "sum_2")


if __name__ == "__main__":
    unittest.main()
