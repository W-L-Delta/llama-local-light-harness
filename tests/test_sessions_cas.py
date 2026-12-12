# -*- coding: utf-8 -*-
"""会话保存必须带 baseUpdatedAt（审计 S3/P2-2）。

不传就退化成 last-writer-wins：B 窗口的旧快照会把 A 窗口刚建的会话挤掉。
缺失时 API 返回 428，并且**不调用** save_sessions。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from api import post_sys  # noqa: E402


class _H:
    def __init__(self):
        self.out = None

    def _json(self, payload, status=200):
        self.out = (payload, status)
        return self.out

    def _error(self, message, status=400):
        self.out = ({"error": message}, status)
        return self.out


class _Conflict(Exception):
    pass


def _app():
    app = mock.Mock()
    app.SessionConflict = _Conflict
    app.load_sessions.return_value = {"workspaces": []}
    app.SESS_FILE = "sess.json"
    return app


class SessionCasTest(unittest.TestCase):
    def test_missing_base_is_428_and_does_not_save(self):
        h, app = _H(), _app()
        post_sys.post_1_sessions(h, "", {"workspaces": []}, app)
        payload, status = h.out
        self.assertEqual(status, 428)
        self.assertTrue(payload["missing_base"])
        app.save_sessions.assert_not_called()

    def test_explicit_zero_base_is_accepted(self):
        # 首屏没有历史时前端发 0，这是合法基线（不能把 0 当「没传」）
        h, app = _H(), _app()
        app.save_sessions.return_value = 10
        post_sys.post_1_sessions(h, "", {"workspaces": [], "baseUpdatedAt": 0}, app)
        self.assertEqual(h.out[1], 200)
        app.save_sessions.assert_called_once()

    def test_conflict_still_409(self):
        h, app = _H(), _app()
        app.save_sessions.side_effect = _Conflict()
        post_sys.post_1_sessions(h, "", {"workspaces": [], "baseUpdatedAt": 1}, app)
        self.assertEqual(h.out[1], 409)
        self.assertTrue(h.out[0]["conflict"])

    def test_bad_shape_still_400(self):
        h, app = _H(), _app()
        post_sys.post_1_sessions(h, "", {"nope": 1}, app)
        self.assertEqual(h.out[1], 400)

    def test_ui_only_keeps_server_messages_and_summary(self):
        h, app = _H(), _app()
        app.save_sessions.return_value = 10
        existing = {
            "workspaces": [{
                "id": "w1",
                "convs": [{
                    "id": "c1",
                    "messages": [{"role": "user", "content": "服务端消息"}],
                    "summary": "旧摘要",
                    "summaryUpTo": 3,
                }],
            }],
        }
        payload = {
            "baseUpdatedAt": 0,
            "uiOnly": True,
            "workspaces": [{
                "id": "w1",
                "convs": [{
                    "id": "c1", "draft": "草稿",
                    "messages": [{"role": "user", "content": "浏览器旧消息"}],
                    "summary": "浏览器旧摘要", "summaryUpTo": 0,
                }],
            }],
        }
        with mock.patch("core.panelsess.load_sessions", return_value=existing):
            post_sys.post_1_sessions(h, "", payload, app)
        self.assertEqual(h.out[1], 200)
        saved = app.save_sessions.call_args[0][0]
        conv = saved["workspaces"][0]["convs"][0]
        self.assertEqual(conv["messages"], [{"role": "user", "content": "服务端消息"}])
        self.assertEqual(conv["summary"], "旧摘要")
        self.assertEqual(conv["summaryUpTo"], 3)
        self.assertEqual(conv["draft"], "草稿")


if __name__ == "__main__":
    unittest.main()
