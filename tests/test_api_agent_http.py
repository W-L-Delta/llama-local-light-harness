# -*- coding: utf-8 -*-
"""`/api/agent/*` 的真 HTTP 契约测试：刷新/续传/取消与并发。

和 `test_api_agent.py` 的区别：那边用假 handler 测适配层逻辑，这里起**真面板进程**
（`python panel/app.py`）+ 真 `PanelHTTPBase` + 假 llama-server，验证的是：

- 刷新/断线只退订、不回滚：回合继续在后台跑，`/api/agent/attach` 从缓冲重放完整事件；
- 只有 `/api/agent/cancel` 才让 loop 收尾为 interrupted，并保留半截回答；
- 多窗口并发给同一会话追加消息，一条都不能丢（进程内串行化 + CAS 保护跨进程）；
- 装配层读配置端口：假上游在随机端口上，如果 `server_base()` 退回默认 8080 会直接失败。

通用 HTTP/SSE 契约（run/stream/上传/持久化/删除/重新生成/附件/语言/老会话）见
`test_api_agent_http_contracts.py`。
"""

import http.client
import json
import threading
import time
import unittest

try:
    from _api_agent_http import AgentApiContractCase as _ContractCase, answer_round
except ImportError:  # 从 repo 根以 tests.test_api_agent_http 方式加载
    from tests._api_agent_http import AgentApiContractCase as _ContractCase, answer_round


class RefreshResumeContractCase(_ContractCase):
    """刷新/断线后的新契约：断开只退订，回合继续；attach 重放；cancel 显式中断。

    旧契约把 TCP FIN 当停止并在断线时落 interrupted 占位。现在生成属于服务端后台
    回合，页面刷新不打断回答；只有 `/api/agent/cancel` 才会让 loop 收尾为 interrupted。
    """

    FULL = "第一段第二段第三段第四段"
    scripts = [[
        {"choices": [{"delta": {"content": "第一段"}}]},
        {"choices": [{"delta": {"content": "第二段"}}]},
        {"choices": [{"delta": {"content": "第三段"}}]},
        {"choices": [{"delta": {"content": "第四段"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
    ]]

    def setUp(self):
        super().setUp()
        self.upstream.delay = 0.35      # 每帧之间停一下，便于中途断开/重连

    def _open_stream(self, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.panel_port, timeout=30)
        conn.request("POST", path,
                     body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        return conn, resp

    @staticmethod
    def _close(conn, resp):
        # 必须把 resp 也关掉：它持有 socket 的 makefile 引用；只关 conn 服务端看不到 FIN。
        if resp is not None:
            resp.close()
        if conn is not None:
            conn.close()

    @staticmethod
    def _parse_sse(raw):
        frames = []
        for block in raw.decode("utf-8").split("\n\n"):
            if not block.strip():
                continue
            head, _, data = block.partition("\ndata: ")
            frames.append((head.replace("event: ", "").strip(), json.loads(data.strip())))
        return frames

    def _wait_messages(self, predicate, timeout=20.0):
        path = self.data / "session-messages" / "c1.json"
        deadline = time.time() + timeout
        last = []
        while time.time() < deadline:
            try:
                stored = json.loads(path.read_text(encoding="utf-8"))
                last = stored.get("messages") or []
                if predicate(last):
                    return last
            except (OSError, ValueError):
                pass
            time.sleep(0.2)
        self.fail(f"等不到期望的会话状态，最后是：{last}")

    def _first_delta_then_disconnect(self):
        conn, resp = self._open_stream("/api/agent/stream", {"conv": "c1", "prompt": "说长一点"})
        seen = b""
        try:
            while b"message.delta" not in seen:
                chunk = resp.read(64)
                if not chunk:
                    self.fail("流在收到第一段增量前就结束了")
                seen += chunk
        finally:
            self._close(conn, resp)
        return seen

    def test_client_disconnect_does_not_abort_turn(self):
        self._first_delta_then_disconnect()
        stored = self._wait_messages(
            lambda msgs: any(m.get("role") == "assistant" and m.get("meta") for m in msgs))
        answers = [m for m in stored if m.get("role") == "assistant" and not m.get("tool_calls")]
        self.assertEqual(len(answers), 1, stored)
        self.assertEqual(answers[0]["content"], self.FULL, "断开订阅不能截断后台生成")
        self.assertFalse(answers[0].get("interrupted"), stored)
        self.assertFalse(stored[0].get("interrupted"), "提问也不应被标成中断")

    def test_attach_replays_buffered_events_and_finishes(self):
        self._first_delta_then_disconnect()
        status, body = self._post_json("/api/agent/runs", {})
        self.assertEqual(status, 200, body)
        run = next((r for r in body["runs"] if r["conv"] == "c1"), None)
        self.assertIsNotNone(run, body)
        frames = self._post_sse("/api/agent/attach",
                                {"conv": "c1", "turn_id": run["turn_id"], "since": 0})
        types = [name for name, _ in frames]
        self.assertEqual(types[0], "turn.started")
        self.assertEqual(types[-1], "turn.finished")
        text = "".join(data.get("text", "") for name, data in frames
                       if name == "message.delta" and data.get("channel") == "content")
        self.assertEqual(text, self.FULL, "重连必须从缓冲重放完整事件，不漏已生成的字")
        self.assertEqual(frames[-1][1]["finish_reason"], "stop")

    def test_cancel_is_explicit_and_keeps_partial_answer(self):
        # 取消必须稳定落在完整回答之前：拉大帧间隔，首个增量之后还有 4.5 秒窗口，
        # 慢机/负载高时取消请求也来得及在第四段产出前到达。
        self.upstream.delay = 1.5
        conn, resp = self._open_stream("/api/agent/stream", {"conv": "c1", "prompt": "说长一点"})
        seen = b""
        try:
            while b"message.delta" not in seen:
                chunk = resp.read(64)
                if not chunk:
                    self.fail("流在收到第一段增量前就结束了")
                seen += chunk
            status, body = self._post_json("/api/agent/cancel", {"conv": "c1"})
            self.assertEqual(status, 200, body)
            self.assertTrue(body["found"], body)
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                seen += chunk
        finally:
            self._close(conn, resp)
        frames = self._parse_sse(seen)
        self.assertEqual(frames[-1][1]["finish_reason"], "abort")
        self.assertTrue(frames[-1][1]["message"].get("interrupted"))
        stored = self._wait_messages(lambda msgs: any(m.get("interrupted") for m in msgs))
        answer = [m for m in stored if m.get("role") == "assistant"][-1]
        self.assertTrue(answer["content"], "显式停止要保留半截回答")
        self.assertNotEqual(answer["content"], self.FULL, "取消后不能再跑完")
        self.assertTrue(stored[0].get("interrupted"), "提问上也要能删除这一轮")


class ConcurrencyContractCase(_ContractCase):
    """并发契约：`/run` 也走 `agent_runs` 登记表——同会话互斥，不同会话可并行。

    同一会话并发两个回合会把 user/assistant/tool 互相穿插（历史写乱），所以第二个
    请求在准入阶段就返回 409/503；被拒绝的请求不能先写提问。进程内写串行化与 CAS
    仍然保留，但同会话的互斥由回合登记表负责。
    """

    scripts = [[answer_round(f"回答{i}")[0], answer_round(f"回答{i}")[1]] for i in range(6)]
    _prompts = {f"问题{i}" for i in range(6)}

    def setUp(self):
        super().setUp()
        # 让首个被接受的 /run 在假上游上持续约 1 秒（每帧 0.5s）：同会话其余并发请求必须撞上
        # TurnRegistry 互斥而被 409/503 拒绝。若假上游零延迟、请求又被串行调度，先到的回合可能
        # 已经完成并释放槽位，后来的请求会合法地再次进入（CI Windows py3.13 曾因此偶发 2 个 200）。
        self.upstream.delay = 0.5

    def test_parallel_runs_on_same_conv_only_one_enters(self):
        results = []

        def fire(index):
            try:
                status, body = self._post_json("/api/agent/run", {"prompt": f"问题{index}"})
                results.append((status, body.get("finish_reason"), body.get("error", "")))
            except Exception as exc:  # noqa: BLE001
                results.append((-1, str(exc), ""))

        threads = [threading.Thread(target=fire, args=(i,)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        accepted = [r for r in results if r[0] == 200]
        rejected = [r for r in results if r[0] in (409, 503)]
        self.assertEqual(len(accepted), 1,
                         f"同会话并发只能有一个回合进入：{results}" + self._panel_log_tail())
        self.assertEqual(len(rejected), 5, f"其余请求应被互斥/容量拒绝：{results}")
        self.assertTrue(all("正在回答" in r[2] or "上限" in r[2] for r in rejected), rejected)
        stored = json.loads((self.data / "session-messages" / "c1.json").read_text(encoding="utf-8"))
        roles = [m.get("role") for m in stored["messages"]]
        self.assertEqual(roles, ["user", "assistant"], "被拒绝的请求不能写入孤提问/多余回答")
        self.assertIn(stored["messages"][0]["content"], self._prompts)

    def test_parallel_runs_on_different_convs_all_succeed(self):
        """互斥只针对同一会话：不同会话并行的 /run 互不影响（写锁/CAS 仍不丢消息）。"""
        index = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1",
            "workspaces": [{
                "id": "w1", "name": "测试", "folder": str(self.ws).replace("\\", "/"),
                "includeListing": False,
                "convs": [{"id": "c1", "perm": None, "model": "qwen"},
                          {"id": "c2", "perm": None, "model": "qwen"}],
            }],
        }
        (self.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")
        results = []

        def fire(conv, index):
            try:
                status, body = self._post_json(
                    "/api/agent/run", {"conv": conv, "prompt": f"问题{index}"})
                results.append((conv, status, body.get("finish_reason")))
            except Exception as exc:  # noqa: BLE001
                results.append((conv, -1, str(exc)))

        threads = [threading.Thread(target=fire, args=("c1", 0)),
                   threading.Thread(target=fire, args=("c2", 1))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual([r[:2] for r in sorted(results)], [("c1", 200), ("c2", 200)],
                         f"不同会话并行不应被互斥：{results}" + self._panel_log_tail())
        for conv in ("c1", "c2"):
            stored = json.loads(
                (self.data / "session-messages" / f"{conv}.json").read_text(encoding="utf-8"))
            self.assertEqual([m.get("role") for m in stored["messages"]], ["user", "assistant"],
                             f"{conv} 的消息不完整")


if __name__ == "__main__":
    unittest.main()
