# -*- coding: utf-8 -*-
"""上下文/归档/回滚 API 测试：`api.agent_context` 与摘要元数据的服务端权威。

- GET `/api/agent/context?conv=`：摘要/元数据/历史、归档索引（仅元数据）、占用/配置；
  缺参 400、会话不存在 404、不跨会话、旧会话无 meta 兼容；
- GET `/api/agent/archive?conv=&ref=&offset=&limit=`：分页读取、缺参/坏参 400、
  不存在/跨会话 404；
- POST `/api/agent/summary/rollback {conv,id?}`：缺省回上一条、指定 id、当前 id
  幂等、无历史/不存在 400、写冲突 409、日志事件；
- `summaryMeta`/`summaryHistory` 经 uiOnly / 完整保存都不能被客户端伪造或冲掉。
"""

import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import context_archive, context_log, runtime, sessions  # noqa: E402
from agent.view import SessionView  # noqa: E402
from api import agent as api_agent  # noqa: E402
from api import get_routes  # noqa: E402
from api.agent_context import _archive_enabled  # noqa: E402
from core import panelsess  # noqa: E402

VIEW = SessionView(
    conv="c1", perm="read", effective_perm="read", workspace="D:/ws", workspace_note="",
    role="base", alias="qwen", max_tokens=1024,
    tool_names=("read",), all_tools=("read", "write"),
    tool_levels={"read": "read", "write": "write"},
)
ROLLBACK = api_agent.ROUTES["/api/agent/summary/rollback"]


def meta(sid="sum_1", *, upto=2, text="第一版", frm=0, reason="threshold"):
    return {"id": sid, "from": frm, "upto": upto, "summary": text,
            "createdAt": 1700000000000, "model": "qwen", "lang": "zh",
            "reason": reason, "chars": len(text), "estBefore": 100,
            "estAfter": 50, "used": 80, "limit": 1000}


def seed_store(messages=None, *, settings=None, extra_conv_ids=()):
    convs = [{"id": "c1", "title": "会话一", "perm": "read", "model": "qwen",
              "messages": [dict(m) for m in (messages or [])]}]
    for cid in extra_conv_ids:
        convs.append({"id": cid, "title": "旧会话", "perm": "read", "model": "qwen",
                      "messages": []})
    payload = {
        "v": 1, "settings": dict(settings or {}), "activeWs": "w1", "activeConv": "c1",
        "updatedAt": 1,
        "workspaces": [{"id": "w1", "name": "测试", "folder": "D:/ws",
                        "includeListing": False, "convs": convs}],
    }
    panelsess.save_sessions(payload)
    return payload


def q(**kw):
    return {key: [str(value)] for key, value in kw.items()}


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = 200

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status
        return payload

    def _error(self, message, status=400):
        return self._json({"error": message}, status)


class ApiCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ctx-api-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._old_paths = (panelsess.SESS_FILE, panelsess.MSG_DIR,
                           panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR)
        panelsess.SESS_FILE = self.tmp / "chat-sessions.json"
        panelsess.MSG_DIR = self.tmp / "session-messages"
        panelsess.SESS_BACKUP_DIR = self.tmp / "backups"
        panelsess.DELETED_DIR = panelsess.SESS_BACKUP_DIR / "deleted"
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""
        self.addCleanup(self._restore_store)
        self._old_data_dir = context_archive.DATA_DIR
        context_archive.DATA_DIR = self.tmp / "data"
        self.addCleanup(self._restore_archive)
        self.log_file = self.tmp / "context.log"
        patch = mock.patch.object(context_log, "LOG_FILE", self.log_file)
        patch.start()
        self.addCleanup(patch.stop)
        self.cfg = {"summarize": True, "sum_threshold": 0.8, "sum_keep": 3,
                    "context_archive": True}
        self.limit = 32768
        patches = [
            mock.patch.object(runtime, "resolve_view", lambda conv="": VIEW),
            mock.patch.object(runtime, "ctx_limit", lambda view: self.limit),
            mock.patch.object(runtime, "chat_cfg", lambda: dict(self.cfg)),
            mock.patch.object(runtime, "server_base_for", lambda view: "http://127.0.0.1:1"),
            mock.patch.object(runtime, "make_transport", lambda *a, **k: object()),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _restore_store(self):
        (panelsess.SESS_FILE, panelsess.MSG_DIR,
         panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR) = self._old_paths
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""

    def _restore_archive(self):
        context_archive.DATA_DIR = self._old_data_dir

    def events(self, name):
        if not self.log_file.exists():
            return []
        out = []
        for line in self.log_file.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if rec.get("event") == name:
                out.append(rec)
        return out

    def conv(self, cid="c1"):
        for ws in panelsess.load_sessions()["workspaces"]:
            for conv in ws["convs"]:
                if conv["id"] == cid:
                    return conv
        return None

    def get_context(self, **query):
        h = FakeHandler()
        get_routes.get_agent_context(h, "/api/agent/context", q(**query), None)
        return h

    def get_archive(self, **query):
        h = FakeHandler()
        get_routes.get_agent_archive(h, "/api/agent/archive", q(**query), None)
        return h

    def rollback(self, payload):
        h = FakeHandler()
        ROLLBACK(h, "/api/agent/summary/rollback", payload, None)
        return h

    def seed_versions(self, count=2):
        messages = [{"role": "user", "content": "问1"},
                    {"role": "assistant", "content": "答1"},
                    {"role": "user", "content": "问2"},
                    {"role": "assistant", "content": "答2"},
                    {"role": "user", "content": "问3"},
                    {"role": "assistant", "content": "答3"}]
        seed_store(messages)
        for i in range(1, count + 1):
            sessions.set_summary("c1", f"第{i}版", i * 2,
                                 meta=meta(f"sum_{i}", upto=i * 2, text=f"第{i}版"))


class ContextGetCase(ApiCase):
    def test_context_returns_summary_meta_history_usage_and_config(self):
        self.seed_versions(2)
        sessions.append("c1", {"role": "assistant", "content": "续",
                               "meta": {"t": 1234}})
        h = self.get_context(conv="c1")
        self.assertEqual(h.status, 200, h.payload)
        out = h.payload
        self.assertTrue(out["ok"])
        self.assertEqual(out["conv"], "c1")
        self.assertEqual(out["summary"], "第2版")
        self.assertEqual(out["summaryUpTo"], 4)
        self.assertEqual(out["summaryMeta"]["id"], "sum_2")
        self.assertEqual(out["summaryHistory"], [meta("sum_1", upto=2, text="第1版")])
        self.assertEqual(out["ctxUsed"], 1234)
        self.assertEqual(out["ctxLimit"], 32768)
        self.assertEqual(out["sumThreshold"], 0.8)
        self.assertEqual(out["sumKeep"], 3)
        self.assertTrue(out["archiveEnabled"])
        self.assertEqual(out["archives"], [])

    def test_archives_metadata_only_newest_first_and_isolated(self):
        self.seed_versions(1)
        first = context_archive.archive_text("c1", "read_file", "A" * 5000, call_id="c1")
        time.sleep(0.01)
        second = context_archive.archive_text("c1", "run_command", "B" * 6000, call_id="c2")
        other = context_archive.archive_text("c2", "read_file", "C" * 5000, call_id="c3")
        self.assertTrue(first and second and other)
        h = self.get_context(conv="c1")
        self.assertEqual(h.status, 200, h.payload)
        rows = h.payload["archives"]
        self.assertEqual([row["ref"] for row in rows], [second, first], "新→旧")
        self.assertEqual([row["tool"] for row in rows], ["run_command", "read_file"])
        for row in rows:
            self.assertEqual(set(row), {"ref", "tool", "chars", "stored_chars",
                                        "lines", "sha256", "created"})
            self.assertNotIn("text", row, "概览只给归档元数据，不返回正文")
            self.assertNotIn("call_id", row)
        self.assertNotIn(other, [row["ref"] for row in rows], "不列其它会话归档")

    def test_old_session_without_meta_is_compatible(self):
        seed_store([{"role": "user", "content": "旧问"}])
        sessions.set_summary("c1", "旧摘要", 1)
        h = self.get_context(conv="c1")
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(h.payload["summary"], "旧摘要")
        self.assertEqual(h.payload["summaryUpTo"], 1)
        self.assertIsNone(h.payload["summaryMeta"])
        self.assertEqual(h.payload["summaryHistory"], [])
        self.assertEqual(h.payload["ctxUsed"], 0)

    def test_archive_disabled_still_lists_existing_archives(self):
        self.seed_versions(1)
        ref = context_archive.archive_text("c1", "read_file", "A" * 5000)
        self.cfg["context_archive"] = False
        h = self.get_context(conv="c1")
        self.assertEqual(h.status, 200, h.payload)
        self.assertFalse(h.payload["archiveEnabled"])
        self.assertEqual([row["ref"] for row in h.payload["archives"]], [ref])

    def test_archive_enabled_flag_forms(self):
        for raw, expected in ((True, True), (False, False), ("false", False),
                              ("off", False), ("0", False), ("no", False),
                              ("true", True), (None, True), ("yes", True)):
            self.assertEqual(_archive_enabled({"context_archive": raw}), expected, raw)
        self.assertTrue(_archive_enabled({}))
        self.assertTrue(_archive_enabled(None))

    def test_defaults_when_config_and_view_unavailable(self):
        self.seed_versions(1)
        self.cfg = {}
        with mock.patch.object(runtime, "resolve_view",
                               side_effect=RuntimeError("no view")):
            h = self.get_context(conv="c1")
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(h.payload["ctxLimit"], 0)
        self.assertEqual(h.payload["sumThreshold"], 0.75)
        self.assertEqual(h.payload["sumKeep"], 4)
        self.assertTrue(h.payload["archiveEnabled"])

    def test_archive_index_failure_degrades_to_empty_list(self):
        self.seed_versions(1)
        with mock.patch.object(context_archive, "list_entries",
                               side_effect=OSError("坏了")):
            h = self.get_context(conv="c1")
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(h.payload["archives"], [])

    def test_missing_unknown_and_invalid_conv(self):
        seed_store([])
        self.assertEqual(self.get_context().status, 400)
        self.assertEqual(self.get_context().payload["error"], "缺少 conv")
        h = self.get_context(conv="nope")
        self.assertEqual(h.status, 404)
        self.assertEqual(h.payload["error"], "会话不存在")
        h2 = self.get_context(conv="../etc")
        self.assertEqual(h2.status, 404)
        self.assertEqual(h2.payload["error"], "会话不存在")


class ArchiveGetCase(ApiCase):
    def setUp(self):
        super().setUp()
        self.text = "0123456789" * 500
        self.ref = context_archive.archive_text("c1", "read_file", self.text,
                                                call_id="call_1")
        self.assertTrue(self.ref)

    def test_default_and_paginated_reads(self):
        h = self.get_archive(conv="c1", ref=self.ref)
        self.assertEqual(h.status, 200, h.payload)
        out = h.payload
        self.assertTrue(out["ok"])
        self.assertEqual(out["ref"], self.ref)
        self.assertEqual(out["tool"], "read_file")
        self.assertEqual((out["chars"], out["stored_chars"], out["lines"]),
                         (5000, 5000, 1))
        self.assertEqual((out["offset"], out["limit"]), (0, 4000))
        self.assertEqual(out["text"], self.text[:4000])
        self.assertEqual(out["next_offset"], 4000)
        self.assertFalse(out["eof"])
        for key in ("sha256", "created"):
            self.assertIn(key, out)

        second = self.get_archive(conv="c1", ref=self.ref, offset=4000)
        self.assertEqual(second.status, 200)
        self.assertEqual(second.payload["text"], self.text[4000:])
        self.assertIsNone(second.payload["next_offset"])
        self.assertTrue(second.payload["eof"])

        page = self.get_archive(conv="c1", ref=self.ref, offset=1000, limit=500)
        self.assertEqual(page.payload["text"], self.text[1000:1500])
        self.assertEqual(page.payload["next_offset"], 1500)
        self.assertFalse(page.payload["eof"])

    def test_limit_clamped_and_offset_past_end(self):
        big = self.get_archive(conv="c1", ref=self.ref, offset=0, limit=99999)
        self.assertEqual(big.status, 200)
        self.assertEqual(big.payload["limit"], 8000)
        self.assertEqual(big.payload["text"], self.text)
        self.assertTrue(big.payload["eof"])
        tiny = self.get_archive(conv="c1", ref=self.ref, limit=0)
        self.assertEqual(tiny.payload["limit"], 1)
        self.assertEqual(len(tiny.payload["text"]), 1)
        end = self.get_archive(conv="c1", ref=self.ref, offset=99999)
        self.assertEqual(end.status, 200)
        self.assertEqual(end.payload["text"], "")
        self.assertTrue(end.payload["eof"])
        self.assertIsNone(end.payload["next_offset"])

    def test_missing_or_bad_arguments_are_400(self):
        cases = [
            ({}, "缺少 conv"),
            ({"conv": "c1"}, "缺少 ref"),
        ]
        for query, error in cases:
            h = self.get_archive(**query)
            self.assertEqual(h.status, 400, query)
            self.assertEqual(h.payload["error"], error)
        for query in ({"conv": "c1", "ref": self.ref, "offset": "abc"},
                      {"conv": "c1", "ref": self.ref, "limit": "x"},
                      {"conv": "c1", "ref": self.ref, "offset": "-1"},
                      {"conv": "c1", "ref": self.ref, "offset": "1.5"},
                      {"conv": "c1", "ref": "../secret"},
                      {"conv": "c1", "ref": "ctx_short"}):
            h = self.get_archive(**query)
            self.assertEqual(h.status, 400, query)
            self.assertEqual(h.payload["error"], "参数不合法", query)

    def test_not_found_and_cross_conv_are_404(self):
        missing = self.get_archive(conv="c1", ref="ctx_" + "0" * 16)
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.payload["error"], "归档不存在或已过期")
        other = context_archive.archive_text("c2", "read_file", "Z" * 5000)
        cross = self.get_archive(conv="c1", ref=other)
        self.assertEqual(cross.status, 404)
        self.assertEqual(cross.payload["error"], "归档不存在或已过期")
        own = self.get_archive(conv="c2", ref=other)
        self.assertEqual(own.status, 200)
        with mock.patch.object(context_archive, "read_entry",
                               side_effect=OSError("disk")):
            broken = self.get_archive(conv="c1", ref=self.ref)
        self.assertEqual(broken.status, 404)


class RollbackCase(ApiCase):
    def _messages(self):
        return sessions.load_messages("c1")

    def test_default_rollback_restores_previous_and_logs(self):
        self.seed_versions(3)
        messages = self._messages()
        h = self.rollback({"conv": "c1"})
        self.assertEqual(h.status, 200, h.payload)
        out = h.payload
        self.assertTrue(out["ok"])
        self.assertEqual(out["conv"], "c1")
        self.assertEqual(out["summary"], "第2版")
        self.assertEqual(out["summaryUpTo"], 4)
        self.assertEqual(out["summaryMeta"]["id"], "sum_2")
        self.assertEqual([item["id"] for item in out["summaryHistory"]], ["sum_1"])
        conv = self.conv()
        self.assertEqual(conv["summary"], "第2版")
        self.assertEqual(conv["summaryUpTo"], 4)
        self.assertEqual(conv["ctxUsed"], 0)
        self.assertEqual(conv["summaryMeta"]["id"], "sum_2")
        self.assertEqual([item["id"] for item in conv["summaryHistory"]], ["sum_1"])
        self.assertEqual(self._messages(), messages, "回滚不改消息")
        events = self.events("rollback")
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertTrue(ev["ok"])
        self.assertEqual((ev["conv"], ev["id"]), ("c1", "sum_2"))
        self.assertIsInstance(ev["ms"], int)
        self.assertNotIn("第2版", self.log_file.read_text(encoding="utf-8"))
        # 再回滚一次到 sum_1，然后无历史可回
        h2 = self.rollback({"conv": "c1"})
        self.assertEqual(h2.status, 200, h2.payload)
        self.assertEqual(h2.payload["summaryMeta"]["id"], "sum_1")
        self.assertEqual(h2.payload["summaryHistory"], [])
        h3 = self.rollback({"conv": "c1"})
        self.assertEqual(h3.status, 400)
        self.assertEqual(h3.payload["error"], "没有可回滚的历史摘要")

    def test_rollback_to_specific_id(self):
        self.seed_versions(3)
        h = self.rollback({"conv": "c1", "id": "sum_1"})
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(h.payload["summary"], "第1版")
        self.assertEqual(h.payload["summaryUpTo"], 2)
        self.assertEqual(h.payload["summaryMeta"]["id"], "sum_1")
        self.assertEqual(h.payload["summaryHistory"], [])
        self.assertEqual(self.conv()["summaryMeta"]["id"], "sum_1")

    def test_current_id_is_idempotent_noop(self):
        self.seed_versions(3)
        before = self.conv()
        updated = panelsess.load_index()["updatedAt"]
        h = self.rollback({"conv": "c1", "id": "sum_3"})
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(h.payload["summaryMeta"]["id"], "sum_3")
        self.assertEqual([item["id"] for item in h.payload["summaryHistory"]],
                         ["sum_2", "sum_1"])
        self.assertEqual(self.conv()["summaryMeta"], before["summaryMeta"])
        self.assertEqual(panelsess.load_index()["updatedAt"], updated)

    def test_empty_id_is_treated_as_default(self):
        self.seed_versions(2)
        h = self.rollback({"conv": "c1", "id": "  "})
        self.assertEqual(h.status, 200, h.payload)
        self.assertEqual(h.payload["summaryMeta"]["id"], "sum_1")

    def test_no_history_or_unknown_id_is_400(self):
        seed_store([{"role": "user", "content": "问"}])
        sessions.set_summary("c1", "旧摘要", 1)
        h = self.rollback({"conv": "c1"})
        self.assertEqual(h.status, 400)
        self.assertEqual(h.payload["error"], "没有可回滚的历史摘要")
        self.assertEqual(self.conv()["summary"], "旧摘要", "失败不改会话")

        self.seed_versions(2)
        h2 = self.rollback({"conv": "c1", "id": "sum_404"})
        self.assertEqual(h2.status, 400)
        self.assertEqual(h2.payload["error"], "没有可回滚的历史摘要")
        self.assertEqual(self.conv()["summaryMeta"]["id"], "sum_2")
        failed = [ev for ev in self.events("rollback") if not ev["ok"]]
        self.assertEqual(len(failed), 2)
        self.assertEqual(failed[0]["error"], "ValueError")

    def test_payload_and_conv_validation(self):
        self.seed_versions(1)
        self.assertEqual(self.rollback("not-a-dict").status, 400)
        self.assertEqual(self.rollback([1, 2]).payload["error"], "请求体必须是 JSON 对象")
        self.assertEqual(self.rollback({}).payload["error"], "缺少 conv")
        self.assertEqual(self.rollback({"conv": "c1", "id": 5}).status, 400)
        self.assertEqual(self.rollback({"conv": "c1", "id": 5}).payload["error"],
                         "id 必须是字符串")
        h = self.rollback({"conv": "nope"})
        self.assertEqual(h.status, 400)
        self.assertEqual(h.payload["error"], "会话不存在：nope")

    def test_write_conflict_is_409_and_keeps_state(self):
        self.seed_versions(3)
        before = self.conv()
        with mock.patch.object(panelsess, "save_sessions",
                               side_effect=panelsess.SessionConflict("别处写了")):
            h = self.rollback({"conv": "c1"})
        self.assertEqual(h.status, 409)
        self.assertIn("摘要回滚写入失败：", h.payload["error"])
        after = self.conv()
        self.assertEqual(after["summary"], before["summary"])
        self.assertEqual(after["summaryMeta"], before["summaryMeta"])
        self.assertEqual(after["summaryHistory"], before["summaryHistory"])
        ev = self.events("rollback")[-1]
        self.assertFalse(ev["ok"])
        self.assertEqual(ev["error"], "SessionWriteError")

    def test_unexpected_error_is_500(self):
        self.seed_versions(1)
        with mock.patch.object(sessions, "rollback_summary",
                               side_effect=RuntimeError("boom")):
            h = self.rollback({"conv": "c1"})
        self.assertEqual(h.status, 500)
        self.assertIn("摘要回滚失败：", h.payload["error"])
        ev = self.events("rollback")[-1]
        self.assertFalse(ev["ok"])
        self.assertEqual(ev["error"], "RuntimeError")


class AuthorityFlowCase(ApiCase):
    """uiOnly / 完整保存路径都不能伪造或冲掉摘要记录与历史。"""

    def _seed(self):
        messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"}
                    for i in range(6)]
        seed_store(messages, extra_conv_ids=("c2",))

    def _forged(self, *, forge_summary=True):
        data = panelsess.load_sessions()
        payload = json.loads(json.dumps(data))
        payload["baseUpdatedAt"] = int(data.get("updatedAt") or 0)
        payload["updatedAt"] = int(data.get("updatedAt") or 0) + 1
        for ws in payload["workspaces"]:
            for conv in ws["convs"]:
                conv["summaryMeta"] = {"id": "hacked", "summary": "伪造"}
                conv["summaryHistory"] = [{"id": "hacked-old", "summary": "伪造旧"}]
                if forge_summary and conv["id"] == "c1":
                    conv["summary"] = "浏览器伪造摘要"
            break
        return payload

    def _assert_disk_preserved(self):
        c1 = self.conv("c1")
        self.assertEqual(c1["summary"], "第2版", "摘要仍是服务端权威值")
        self.assertEqual(c1["summaryMeta"]["id"], "sum_2")
        self.assertEqual([item["id"] for item in c1["summaryHistory"]], ["sum_1"])
        c2 = self.conv("c2")
        self.assertNotIn("summaryMeta", c2, "旧会话没有摘要记录，伪造值被丢弃")
        self.assertNotIn("summaryHistory", c2)

    def test_ui_only_save_preserves_summary_records(self):
        self._seed()
        sessions.set_summary("c1", "第1版", 2, meta=meta("sum_1", upto=2, text="第1版"))
        sessions.set_summary("c1", "第2版", 4, meta=meta("sum_2", upto=4, text="第2版"))
        payload = self._forged()
        payload["uiOnly"] = True
        merged = panelsess.merge_ui_state(payload)
        panelsess.save_sessions(merged)
        self._assert_disk_preserved()
        h = self.get_context(conv="c1")
        self.assertEqual(h.payload["summaryMeta"]["id"], "sum_2")
        self.assertEqual([item["id"] for item in h.payload["summaryHistory"]], ["sum_1"])
        self.assertEqual(h.payload["summary"], "第2版")

    def test_full_save_preserves_disk_records_and_pops_forged_for_old(self):
        self._seed()
        sessions.set_summary("c1", "第1版", 2, meta=meta("sum_1", upto=2, text="第1版"))
        sessions.set_summary("c1", "第2版", 4, meta=meta("sum_2", upto=4, text="第2版"))
        payload = self._forged(forge_summary=False)
        cleaned = panelsess.sanitize_sessions_payload(payload)
        panelsess.save_sessions(cleaned)
        self._assert_disk_preserved()

    def test_old_session_ui_only_with_forged_meta_is_popped(self):
        self._seed()
        payload = self._forged()
        payload["uiOnly"] = True
        merged = panelsess.merge_ui_state(payload)
        c1 = merged["workspaces"][0]["convs"][0]
        c2 = merged["workspaces"][0]["convs"][1]
        self.assertNotIn("summaryMeta", c1, "旧会话没有磁盘记录就不带")
        self.assertNotIn("summaryHistory", c1)
        self.assertNotIn("summaryMeta", c2)
        self.assertNotIn("summaryHistory", c2)


if __name__ == "__main__":
    unittest.main()
