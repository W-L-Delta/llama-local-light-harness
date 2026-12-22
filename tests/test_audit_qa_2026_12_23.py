# -*- coding: utf-8 -*-
"""2026-12-23 测试质量审计补测（QA-06 / QA-08）。

QA-06：`POST /api/tools/ask/answer` 的路由行为。
  - 直接经 `api.post_routes.ROUTES` 调 handler（票据注册表 `core.asks` 在进程内，
    只有同进程才能签发/读取 ticket），覆盖答题→`wait_answer` 取到、一次性、取消、
    非 dict、空回答、未知/已用 ticket。
  - 另起一个临时面板子进程走真 HTTP，覆盖 `app.do_POST` 的非 dict/坏 JSON 拦截与
    错误 ticket 不会 500。

QA-08：`/api/agent/attach` 与 `/api/agent/cancel` 的边界（400/404/found:false）。
  用独立的 `agent.runs.TurnRegistry`（替换 `runs.HUB`，测完还原）直接调路由 handler；
  不写仓库数据、不绑 live 端口、不启动真实回合线程。
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

try:
    from _api_smoke import PanelSmokeBase, _free_port, _spawn_panel
except ImportError:  # 从 repo 根以 tests.test_xxx 方式加载
    from tests._api_smoke import PanelSmokeBase, _free_port, _spawn_panel

from agent import runs as agent_runs  # noqa: E402
from agent.cancel import CancelSignal  # noqa: E402
from api import agent as api_agent  # noqa: E402
from api import post_routes, post_sys  # noqa: E402
from core import asks  # noqa: E402

ASK_ANSWER = "/api/tools/ask/answer"
ATTACH = "/api/agent/attach"
CANCEL = "/api/agent/cancel"

# 临时面板最小配置（与 test_api_smoke 同口径：不配置真实模型/端口，只求能起来）。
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


class FakeHandler:
    """最小 Handler 替身：记录 `_json` / `_error` 的最终状态与载荷。"""

    def __init__(self, stream_ok=True):
        self.status = None
        self.payload = None
        self.started = False
        self._stream_ok = stream_ok

    def _json(self, payload, status=200):
        self.status, self.payload = status, payload
        return None

    def _error(self, message, status=400):
        return self._json({"error": message}, status)

    def _stream_start(self):
        self.started = True
        return self._stream_ok


def call_route(path, payload, handler=None):
    """按 `post_routes.ROUTES` 的真实映射调 handler（等价 app.do_POST 的分发）。"""
    fn = post_routes.ROUTES.get(path)
    if fn is None:
        raise AssertionError(f"{path} 未注册到 post_routes.ROUTES")
    handler = handler or FakeHandler()
    fn(handler, path, payload, None)
    return handler


class AskAnswerRouteCase(unittest.TestCase):
    """QA-06：答题/取消/一次性/400，均经真实路由表进入 handler。"""

    def setUp(self):
        self._saved_tickets = dict(asks._TICKETS)
        asks._TICKETS.clear()
        self.addCleanup(self._restore_tickets)

    def _restore_tickets(self):
        asks._TICKETS.clear()
        asks._TICKETS.update(self._saved_tickets)

    def _ticket(self, conv="conv-qa"):
        made = asks.request(conv, "选哪个？", ["A", "B"])
        self.assertTrue(made.get("ok"), made)
        return made["ticket"]

    def test_route_is_mounted_and_answer_reaches_wait_answer_once(self):
        self.assertIn(ASK_ANSWER, post_sys.ROUTES)
        self.assertIs(post_routes.ROUTES.get(ASK_ANSWER), post_sys.post_15f_tools_ask_answer)
        tid = self._ticket()
        h = call_route(ASK_ANSWER, {"ticket": tid, "answer": "B"})
        self.assertEqual((h.status, h.payload), (200, {"ok": True, "status": "answered"}))
        # 同一张票只能答一次（还没被 wait_answer 取走时也拒绝）
        again = call_route(ASK_ANSWER, {"ticket": tid, "answer": "A"})
        self.assertEqual(again.status, 400)
        self.assertFalse(again.payload.get("ok"))
        self.assertIn("已经回答", again.payload.get("error", ""))
        # 等回答的 loop 真能取到答案；wait_answer 取走后票据销毁
        self.assertEqual(asks.wait_answer(tid, timeout=0.5, step=0.01),
                         {"status": "answered", "answer": "B"})
        gone = call_route(ASK_ANSWER, {"ticket": tid, "answer": "A"})
        self.assertEqual(gone.status, 400)
        self.assertIn("已失效", gone.payload.get("error", ""))

    def test_cancel_path_marks_ticket_cancelled(self):
        tid = self._ticket()
        h = call_route(ASK_ANSWER, {"ticket": tid, "answer": "不应被采纳", "cancel": True})
        self.assertEqual((h.status, h.payload), (200, {"ok": True, "status": "cancelled"}))
        self.assertEqual(asks.wait_answer(tid, timeout=0.5, step=0.01),
                         {"status": "cancelled", "answer": ""})
        # 取消也是一次性：取走后不能再提交
        again = call_route(ASK_ANSWER, {"ticket": tid, "cancel": True})
        self.assertEqual(again.status, 400)
        self.assertIn("已失效", again.payload.get("error", ""))

    def test_non_dict_payload_is_400(self):
        for payload in ([], "text", 0, None, True):
            with self.subTest(payload=payload):
                h = call_route(ASK_ANSWER, payload)
                self.assertEqual(h.status, 400)
                self.assertEqual(h.payload, {"error": "请求体必须是 JSON 对象"})

    def test_missing_unknown_and_reused_tickets_are_400(self):
        missing = call_route(ASK_ANSWER, {"answer": "A"})
        self.assertEqual(missing.status, 400)
        self.assertEqual(missing.payload, {"ok": False, "error": "缺少提问票据"})
        unknown = call_route(ASK_ANSWER, {"ticket": "no-such-ticket", "answer": "A"})
        self.assertEqual(unknown.status, 400)
        self.assertFalse(unknown.payload.get("ok"))
        self.assertIn("已失效", unknown.payload.get("error", ""))
        unknown_cancel = call_route(ASK_ANSWER, {"ticket": "no-such-ticket", "cancel": True})
        self.assertEqual(unknown_cancel.status, 400)
        self.assertFalse(unknown_cancel.payload.get("ok"))
        self.assertIn("已失效", unknown_cancel.payload.get("error", ""))

    def test_empty_answer_is_rejected_without_consuming_ticket(self):
        tid = self._ticket()
        blank = call_route(ASK_ANSWER, {"ticket": tid, "answer": "   "})
        self.assertEqual(blank.status, 400)
        self.assertEqual(blank.payload, {"ok": False, "error": "回答不能为空"})
        # 空回答被拒后票据仍可正常作答（不是一次性消耗掉的失败）
        ok = call_route(ASK_ANSWER, {"ticket": tid, "answer": "A"})
        self.assertEqual(ok.status, 200)
        self.assertEqual(asks.wait_answer(tid, timeout=0.5, step=0.01),
                         {"status": "answered", "answer": "A"})


class AskAnswerHttpSmokeCase(PanelSmokeBase):
    """QA-06：真 HTTP 下的异常输入（app.do_POST 的 JSON 闸门 + 错误 ticket）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-qa-ask-"))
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
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
            "LLAMA_PANEL_BACKUPS": str(cls.tmp / "backups"),
        })
        cls.proc, cls.spawn_fh, cls.spawn_log = _spawn_panel(env, cls.port, cls.tmp)
        cls._wait_ready()

    def test_bad_inputs_are_400_not_500(self):
        status, j = self._json(ASK_ANSWER, "POST", raw_body="[]")
        self.assertEqual((status, j), (400, {"error": "JSON body must be object"}))
        status, j = self._json(ASK_ANSWER, "POST", raw_body="{not json")
        self.assertEqual((status, j), (400, {"error": "invalid json"}))
        status, j = self._json(ASK_ANSWER, "POST", {})
        self.assertEqual(status, 400, j)
        self.assertIn("缺少提问票据", j.get("error", ""))
        status, j = self._json(ASK_ANSWER, "POST",
                               {"ticket": "no-such-ticket", "answer": "A"})
        self.assertEqual(status, 400, j)
        self.assertFalse(j.get("ok"), j)
        self.assertIn("已失效", j.get("error", ""))


class AgentRouteBoundaryCase(unittest.TestCase):
    """QA-08：attach/cancel 的 400/404/found:false 边界（独立 TurnRegistry）。"""

    def setUp(self):
        self._old_hub = agent_runs.HUB
        agent_runs.HUB = agent_runs.TurnRegistry()
        self.addCleanup(self._restore_hub)

    def _restore_hub(self):
        agent_runs.HUB.reset()
        agent_runs.HUB = self._old_hub

    def _job(self, conv="c1"):
        signal = CancelSignal()
        return agent_runs.create(conv, "qwen", signal), signal

    def test_routes_are_mounted(self):
        for path, fn in ((ATTACH, api_agent.post_1b_agent_attach),
                         (CANCEL, api_agent.post_1c_agent_cancel)):
            self.assertIn(path, api_agent.ROUTES)
            self.assertIs(api_agent.ROUTES[path], fn)
            self.assertIs(post_routes.ROUTES.get(path), fn)

    def test_attach_missing_conv_is_400(self):
        for payload in ({}, {"conv": ""}, {"conv": "   "}):
            with self.subTest(payload=payload):
                h = call_route(ATTACH, payload)
                self.assertEqual((h.status, h.payload), (400, {"error": "缺少 conv"}))
                self.assertFalse(h.started)

    def test_attach_without_matching_turn_is_404(self):
        for payload in ({"conv": "c1"}, {"conv": "c1", "turn_id": "t_missing"}):
            with self.subTest(payload=payload):
                h = call_route(ATTACH, payload)
                self.assertEqual(h.status, 404, h.payload)
                self.assertEqual(h.payload, {"error": "没有可恢复的进行中回合"})
                self.assertFalse(h.started)
        job, _sig = self._job("c1")
        # 活跃回合只认自己的 conv + turn_id；别处/错 turn_id 仍是 404
        for payload in ({"conv": "c2"}, {"conv": "c1", "turn_id": "t_other"}):
            with self.subTest(payload=payload):
                h = call_route(ATTACH, payload)
                self.assertEqual(h.status, 404, h.payload)
                self.assertFalse(h.started)
        self.assertIs(agent_runs.active_for("c1"), job)

    def test_attach_since_must_be_nonnegative_int_within_count(self):
        job, _sig = self._job("c1")
        job.publish({"type": "ping"})
        self.assertEqual(job.count(), 1)
        for since, want in (("abc", "since 必须是非负整数"),
                            ("1.5", "since 必须是非负整数"),
                            ("-1", "since 必须是非负整数"),
                            (True, "since 必须是非负整数"),
                            (False, "since 必须是非负整数"),
                            (1.9, "since 必须是非负整数"),
                            (1.0, "since 必须是非负整数"),
                            (0.5, "since 必须是非负整数"),
                            ([0], "since 必须是非负整数"),
                            (-1, "since 超出范围"),
                            (2, "since 超出范围"),
                            ("2", "since 超出范围")):
            with self.subTest(since=since):
                h = call_route(ATTACH, {"conv": "c1", "since": since})
                self.assertEqual((h.status, h.payload), (400, {"error": want}))
                self.assertFalse(h.started, "since 非法时不得开始 SSE 流")

    def test_attach_accepts_absent_zero_and_count_since(self):
        job, _sig = self._job("c1")
        job.publish({"type": "ping"})
        self.assertEqual(job.count(), 1)
        for since, want in ((None, 0), (0, 0), ("1", 1), ("", 0), (" 1 ", 1)):
            with self.subTest(since=since):
                payload = {"conv": "c1"}
                if since is not None:
                    payload["since"] = since
                with mock.patch.object(api_agent, "_serve_job") as serve:
                    h = call_route(ATTACH, payload)
                self.assertTrue(h.started)
                serve.assert_called_once_with(h, job, want)

    def test_cancel_missing_conv_is_400(self):
        for payload in ({}, {"conv": ""}, {"conv": "  "}):
            with self.subTest(payload=payload):
                h = call_route(CANCEL, payload)
                self.assertEqual((h.status, h.payload), (400, {"error": "缺少 conv"}))

    def test_cancel_without_active_turn_is_ok_found_false(self):
        for payload in ({"conv": "c1"}, {"conv": "c1", "turn_id": "t_missing"}):
            with self.subTest(payload=payload):
                h = call_route(CANCEL, payload)
                self.assertEqual((h.status, h.payload),
                                 (200, {"ok": True, "found": False, "turn_id": ""}))
        # 已结束的回合只能 attach 补看，cancel 只作用于活跃回合
        job, _sig = self._job("c1")
        agent_runs.finish(job)
        done = call_route(CANCEL, {"conv": "c1"})
        self.assertEqual((done.status, done.payload),
                         (200, {"ok": True, "found": False, "turn_id": ""}))

    def test_cancel_found_false_does_not_abort_and_matching_cancels(self):
        job, sig = self._job("c1")
        # turn_id 不匹配不得取消当前回合
        wrong = call_route(CANCEL, {"conv": "c1", "turn_id": "t_other"})
        self.assertEqual((wrong.status, wrong.payload),
                         (200, {"ok": True, "found": False, "turn_id": ""}))
        self.assertFalse(sig.aborted, "turn_id 不匹配不得误取消")
        # 其它会话的 cancel 也不得误伤
        other = call_route(CANCEL, {"conv": "c2"})
        self.assertEqual((other.status, other.payload),
                         (200, {"ok": True, "found": False, "turn_id": ""}))
        self.assertFalse(sig.aborted, "别的会话 cancel 不得误取消")
        # 匹配 turn_id 才取消
        hit = call_route(CANCEL, {"conv": "c1", "turn_id": job.turn_id})
        self.assertEqual((hit.status, hit.payload),
                         (200, {"ok": True, "found": True, "turn_id": job.turn_id}))
        self.assertTrue(sig.aborted)
        self.assertEqual(sig.reason, "操作者停止")
        # 不带 turn_id：取消该会话当前活跃回合
        job2, sig2 = self._job("c3")
        hit2 = call_route(CANCEL, {"conv": "c3"})
        self.assertEqual((hit2.status, hit2.payload),
                         (200, {"ok": True, "found": True, "turn_id": job2.turn_id}))
        self.assertTrue(sig2.aborted)


if __name__ == "__main__":
    unittest.main()
