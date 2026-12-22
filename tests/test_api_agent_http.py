# -*- coding: utf-8 -*-
"""C 迁移阶段 2：`/api/agent/*` 的真 HTTP 契约测试。

和 `test_api_agent.py` 的区别：那边用假 handler 测适配层逻辑，这里起**真面板进程**
（`python panel/app.py`）+ 真 `PanelHTTPBase` + 假 llama-server，验证的是：

- 路由真的并进了 `POST_ROUTES`（不是只有 ROUTES 里挂着）；
- SSE 走的是 `_stream_start/_stream_write`，帧格式 `event: <type>\\ndata: <json>`，
  首帧 `turn.started`、末帧 `turn.finished`，之后服务端关连接；
- 权限仍然来自服务端会话：客户端塞 level/workspace/role 不会改变行为；
- 错误走 `{"error": ...}` + 4xx，不是 500。

顺带能抓到"装配层读错端口"这类问题：假上游在随机端口上，如果 `server_base()`
退回默认 8080，这里会直接失败。
"""

import base64
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CONF = """[tools]
level = read
workspace = {ws}

[gpu]
tools_level = full

[server]
alias = qwen
port = {port}
"""


def _sse(obj):
    return ("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")


def tool_round(name, args, call_id="call_1"):
    return [
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }]}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]


def answer_round(text):
    return [
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 9, "completion_tokens": 3}},
    ]


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size)
        self.server.requests.append(json.loads(raw.decode("utf-8") or "{}"))
        chunks = self.server.scripts.pop(0) if self.server.scripts else answer_round("（无脚本）")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        delay = float(getattr(self.server, "delay", 0.0) or 0.0)
        try:
            for item in chunks:
                self.wfile.write(_sse(item))
                self.wfile.flush()
                if delay:
                    time.sleep(delay)
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # 客户端中途断开：这正是中断用例要的，别往 stderr 刷栈
            return

    def log_message(self, *args):
        pass


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class AgentApiContractCase(unittest.TestCase):
    """每个用例独立的临时工作区 / 配置 / 数据目录 / 假上游 / 面板进程。"""

    scripts: list = []

    @staticmethod
    def _repo_log_snapshot():
        """仓库 panel/panel.log* 的大小+mtime（B-19 守卫：测试不得写仓库日志）。"""
        out = {}
        for p in sorted((ROOT / "panel").glob("panel.log*")):
            try:
                st = p.stat()
            except OSError:
                continue
            out[p.name] = (st.st_size, st.st_mtime_ns)
        return out

    def _assert_repo_logs_unchanged(self):
        self.assertEqual(
            self._repo_log_snapshot(), self._repo_log_before,
            "测试运行改动了仓库 panel/panel.log*（B-19：面板子进程必须设 LLAMA_PANEL_LOG）")

    def setUp(self):
        self._repo_log_before = self._repo_log_snapshot()
        self.addCleanup(self._assert_repo_logs_unchanged)
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-api-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        (self.ws / "README.md").write_text("这是说明文件。", encoding="utf-8")
        self.data = self.tmp / "data"
        self.data.mkdir()
        self._start_upstream()
        self._write_conf()
        self._write_index(perm=None)
        self._start_panel()

    # -- 环境 ----------------------------------------------------------

    def _start_upstream(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        self.upstream.requests = []
        self.upstream.scripts = list(self.scripts)
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.upstream_port = self.upstream.server_address[1]

    def _write_conf(self):
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text(CONF.format(ws=str(self.ws).replace("\\", "/"),
                                         port=self.upstream_port), encoding="utf-8")

    def _write_index(self, perm=None):
        index = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": "c1",
            "workspaces": [{
                "id": "w1", "name": "测试", "folder": str(self.ws).replace("\\", "/"),
                "includeListing": False,
                "convs": [{"id": "c1", "perm": perm, "model": "qwen"}],
            }],
        }
        (self.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")

    def _start_panel(self):
        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(self.conf),
            "LLAMA_PANEL_DATA": str(self.data),
            # B-19：panel.log 写到临时目录；否则真面板进程会把日志写进仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(self.tmp / "panel-app.log"),
            "PYTHONIOENCODING": "utf-8",
        })
        self.panel_port = _free_port()
        self.base = f"http://127.0.0.1:{self.panel_port}"
        log = open(self.tmp / "panel.log", "wb")
        self.addCleanup(log.close)
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(self.panel_port)],
            env=env, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
        )
        self.addCleanup(self._stop, proc)
        deadline = time.time() + 40
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("面板退出了：" + self._panel_log_tail(4000))
            try:
                with urllib.request.urlopen(self.base + "/api/state", timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:  # noqa: BLE001
                time.sleep(0.3)
        raise RuntimeError("面板 40 秒内没起来")

    def _stop(self, proc):
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    def _panel_log_tail(self, limit=2500):
        """失败信息里带上面板日志尾巴：并发 500 只有那里能看到真实异常。

        stdout/stderr 在 `panel.log`；`panelpaths.log()` 写到 `panel-app.log`
        （B-19：LLAMA_PANEL_LOG 注入临时目录），失败信息两份都带上。
        """
        parts = []
        for name in ("panel-app.log", "panel.log"):
            try:
                text = (self.tmp / name).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if text:
                parts.append(f"\n--- {name} ---\n" + text[-limit:])
        return "".join(parts) or "\n（没有 panel.log）"

    def _post(self, path, body, timeout=60):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"Content-Type": "application/json"}, method="POST")
        return urllib.request.urlopen(req, timeout=timeout)

    def _post_json(self, path, body):
        try:
            with self._post(path, body) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def _post_sse(self, path, body):
        with self._post(path, body) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            raw = b""
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                raw += chunk
        frames = []
        for block in raw.decode("utf-8").split("\n\n"):
            if not block.strip():
                continue
            head, _, data = block.partition("\ndata: ")
            frames.append((head.replace("event: ", "").strip(), json.loads(data.strip())))
        return frames


class RunContractCase(AgentApiContractCase):
    scripts = [[tool_round("read_file", {"path": "README.md"})[0],
                tool_round("read_file", {"path": "README.md"})[1]],
               answer_round("README 讲的是用法。")]

    def test_run_returns_final_message(self):
        status, body = self._post_json("/api/agent/run", {"prompt": "读一下 README"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(body["finish_reason"], "stop")
        self.assertIn("README 讲的是用法", body["message"]["content"])
        self.assertEqual(body["tool_calls"][0]["name"], "read_file")
        self.assertIn("这是说明文件", body["tool_calls"][0]["output"])
        self.assertEqual(len(self.upstream.requests), 2)
        # 第二轮请求里带上了工具回执
        roles = [m.get("role") for m in self.upstream.requests[1]["messages"]]
        self.assertIn("tool", roles)

    def test_missing_prompt_is_400(self):
        status, body = self._post_json("/api/agent/run", {"conv": "c1"})
        self.assertEqual(status, 400)
        self.assertIn("prompt", body["error"])


class StreamContractCase(AgentApiContractCase):
    scripts = [[answer_round("流式回答")[0], answer_round("流式回答")[1]]]

    def test_stream_frames_and_close(self):
        frames = self._post_sse("/api/agent/stream", {"prompt": "hi"})
        types = [name for name, _ in frames]
        self.assertEqual(types[0], "turn.started")
        self.assertEqual(types[-1], "turn.finished")
        self.assertIn("message.delta", types)
        self.assertEqual(frames[-1][1]["finish_reason"], "stop")
        self.assertEqual(frames[-1][1]["message"]["content"], "流式回答")
        # 每帧的 data.type 与 event 名一致
        for name, body in frames:
            self.assertEqual(body["type"], name)


class AuthorityContractCase(AgentApiContractCase):
    """会话是 full、但客户端没资格决定档位：写工具仍然被服务端拒绝。"""

    scripts = [[tool_round("write_file", {"path": "out.txt", "content": "x"})[0],
                tool_round("write_file", {"path": "out.txt", "content": "x"})[1]],
               answer_round("没写成。")]

    def setUp(self):
        super().setUp()
        self._write_index(perm="full")

    def test_write_needs_approval_even_if_client_asks_full(self):
        status, body = self._post_json("/api/agent/run", {
            "prompt": "写个文件",
            "level": "full", "workspace": str(self.ws), "role": "base",
        })
        self.assertEqual(status, 200, body)
        self.assertFalse((self.ws / "out.txt").exists(), "审批没接线时不能落盘")
        self.assertIn("需要人工审批", body["tool_calls"][0]["output"])
        self.assertEqual(self.upstream.requests[0].get("model"), "qwen")
        # 工具 schema 仍按会话档位（full）下发，但执行被服务端拦住
        names = [t["function"]["name"] for t in self.upstream.requests[0].get("tools") or []]
        self.assertIn("write_file", names)


class UploadContractCase(AgentApiContractCase):
    """附件：上传端点 + 运行时按 id 取图（服务端编码）。"""

    scripts = [[answer_round("看到了")[0], answer_round("看到了")[1]]]

    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    def _upload(self, name, data):
        return self._post_json("/api/agent/upload", {
            "name": name,
            "data": "data:image/png;base64," + base64.b64encode(data).decode("ascii"),
        })

    def test_upload_then_run_sends_image_part(self):
        status, uploaded = self._upload("截图.png", self.PNG)
        self.assertEqual(status, 200, uploaded)
        self.assertTrue(uploaded["ok"])
        self.assertRegex(uploaded["id"], r"^[0-9a-f]{16}$")

        status, body = self._post_json("/api/agent/run",
                                       {"prompt": "看图", "attachments": [uploaded["id"]]})
        self.assertEqual(status, 200, body)
        last = self.upstream.requests[0]["messages"][-1]
        self.assertEqual(last["role"], "user")
        parts = last["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "看图"})
        self.assertEqual(parts[1]["type"], "image_url")
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))

        # 会话文件只存 id + 页面 URL，不存 base64
        msg_file = next((self.data / "session-messages").glob("*.json"))
        stored = json.loads(msg_file.read_text(encoding="utf-8"))
        user = next(m for m in stored["messages"] if m.get("role") == "user")
        self.assertEqual(user["attachment_ids"], [uploaded["id"]])
        self.assertTrue(user["images"][0].startswith("/api/agent/attachment?id="))
        self.assertNotIn("data:image", json.dumps(user, ensure_ascii=False))

        # 页面地址能取回原始图片
        with urllib.request.urlopen(self.base + user["images"][0], timeout=10) as resp:
            self.assertEqual(resp.headers.get_content_type(), "image/png")
            self.assertEqual(resp.read(), self.PNG)

    def test_unknown_attachment_id_is_ignored(self):
        status, body = self._post_json("/api/agent/run",
                                       {"prompt": "看图", "attachments": ["0" * 16]})
        self.assertEqual(status, 200, body)
        last = self.upstream.requests[0]["messages"][-1]
        self.assertEqual(last, {"role": "user", "content": "看图"})

    def test_upload_rejects_non_image(self):
        status, body = self._post_json("/api/agent/upload",
                                       {"name": "x.png", "data": "aGVsbG8="})
        self.assertEqual(status, 400)
        self.assertIn("图片", body["error"])


class PersistenceContractCase(AgentApiContractCase):
    """会话所有权在服务端：跑完一轮，消息与标题都要真的落进会话文件。"""

    scripts = [[answer_round("写进会话")[0], answer_round("写进会话")[1]]]

    def test_run_persists_messages_and_title(self):
        status, body = self._post_json("/api/agent/run", {"prompt": "  第一句   问题 "})
        self.assertEqual(status, 200, body)

        index = json.loads((self.data / "chat-sessions.json").read_text(encoding="utf-8"))
        conv = index["workspaces"][0]["convs"][0]
        self.assertEqual(conv["title"], "第一句 问题", "标题要跟消息一起落库（浏览器不再整包写）")
        # 上下文占用要写回真实 usage（9 + 3），否则占用环退回字符估算
        self.assertEqual(conv["ctxUsed"], 12)

        stored = json.loads((self.data / "session-messages" / "c1.json").read_text(encoding="utf-8"))
        self.assertEqual([m["role"] for m in stored["messages"]], ["user", "assistant"])
        self.assertEqual(stored["messages"][0]["content"], "第一句   问题")   # 原文保留
        self.assertEqual(stored["messages"][-1]["content"], "写进会话")
        # 提问要带发出时间（旧路径 `at: Date.now()`），否则气泡底栏没有时间
        self.assertIsInstance(stored["messages"][0].get("at"), int)
        self.assertGreater(stored["messages"][0]["at"], 0)

        # 第二条消息不能把标题改掉：可能已经手动改过名字
        status2, _ = self._post_json("/api/agent/run", {"prompt": "第二句"})
        self.assertEqual(status2, 200)
        index = json.loads((self.data / "chat-sessions.json").read_text(encoding="utf-8"))
        self.assertEqual(index["workspaces"][0]["convs"][0]["title"], "第一句 问题")

    def test_text_attachment_keeps_files_metadata(self):
        """文本附件：正文进 content，另外留 `files` 元数据给前端画芯片（旧 `umsg.files`）。"""
        status, body = self._post_json("/api/agent/run", {
            "prompt": "看下", "files": [{"name": "a.md", "text": "hello"}]})
        self.assertEqual(status, 200, body)
        stored = json.loads((self.data / "session-messages" / "c1.json").read_text(encoding="utf-8"))
        user = stored["messages"][0]
        self.assertEqual(user["files"], [{"name": "a.md", "chars": 5}])
        self.assertIn("【附件：a.md】", user["content"])
        self.assertIn("hello", user["content"])


class RefreshResumeContractCase(AgentApiContractCase):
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


class ConcurrencyContractCase(AgentApiContractCase):
    """多窗口并发：几个请求同时给同一个会话追加消息，一条都不能丢。

    服务端控制面是"每个连接一个线程"，所以写入天然并发。CAS 保护跨进程，
    进程内还要串行化——否则线程 A 的读-改-写会被线程 B 覆盖掉。
    """

    scripts = [[answer_round(f"回答{i}")[0], answer_round(f"回答{i}")[1]] for i in range(6)]

    def test_parallel_runs_keep_every_message(self):
        results = []

        def fire(index):
            try:
                status, body = self._post_json("/api/agent/run", {"prompt": f"问题{index}"})
                results.append((status, body.get("finish_reason")))
            except Exception as exc:  # noqa: BLE001
                results.append((-1, str(exc)))

        threads = [threading.Thread(target=fire, args=(i,)) for i in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual([r for r in results if r[0] != 200], [], f"有请求失败：{results}" + self._panel_log_tail())
        stored = json.loads((self.data / "session-messages" / "c1.json").read_text(encoding="utf-8"))
        messages = stored["messages"]
        users = [m for m in messages if m.get("role") == "user"]
        answers = [m for m in messages if m.get("role") == "assistant"]
        self.assertEqual(len(users), 6, f"提问丢了：{[m.get('content') for m in users]}")
        self.assertEqual(len(answers), 6, "回答丢了")


class DeleteContractCase(AgentApiContractCase):
    """删除一轮也由服务端改文件：浏览器不再 splice + save。"""

    scripts = [[answer_round("第一答")[0], answer_round("第一答")[1]],
               [answer_round("第二答")[0], answer_round("第二答")[1]]]

    def test_delete_last_round(self):
        self._post_json("/api/agent/run", {"prompt": "第一问"})
        status, body = self._post_json("/api/agent/run", {"prompt": "第二问"})
        self.assertEqual(status, 200, body)
        status, body = self._post_json("/api/agent/delete", {"conv": "c1"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        stored = json.loads(next((self.data / "session-messages").glob("*.json"))
                            .read_text(encoding="utf-8"))
        self.assertEqual([m["role"] for m in stored["messages"]], ["user", "assistant"])
        self.assertEqual(stored["messages"][0]["content"], "第一问")


class RegenContractCase(AgentApiContractCase):
    """重新生成：丢掉最后一轮回答、复用那条提问，服务端改写会话（浏览器不再整包写）。"""

    scripts = [
        [answer_round("第一次回答")[0], answer_round("第一次回答")[1]],
        [answer_round("第二次回答")[0], answer_round("第二次回答")[1]],
    ]

    def test_regen_replaces_last_answer(self):
        status, body = self._post_json("/api/agent/run", {"prompt": "问一句"})
        self.assertEqual(status, 200, body)
        stored = json.loads((self.data / "session-messages" / "c1.json").read_text(encoding="utf-8"))
        self.assertEqual([m["role"] for m in stored["messages"]], ["user", "assistant"])

        status, body = self._post_json("/api/agent/run", {"regen": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["message"]["content"], "第二次回答")
        stored = json.loads((self.data / "session-messages" / "c1.json").read_text(encoding="utf-8"))
        messages = stored["messages"]
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"], "不该多出一条提问")
        self.assertEqual(messages[0]["content"], "问一句")
        self.assertEqual(messages[1]["content"], "第二次回答")
        # 第二次请求用的还是那条提问，且只出现一次（不能 history 里一条、再补一条）
        req = self.upstream.requests[1]["messages"]
        self.assertEqual([m["role"] for m in req], ["user"])
        self.assertEqual(req[-1]["content"], "问一句")

    def test_regen_without_a_round_is_400(self):
        status, body = self._post_json("/api/agent/run", {"regen": True})
        self.assertEqual(status, 400)
        self.assertIn("重新生成", body["error"])


class TextAttachmentContractCase(AgentApiContractCase):
    """文本附件：正文在服务端拼成围栏，与旧路径逐字一致。"""

    scripts = [[answer_round("看到了")[0], answer_round("看到了")[1]]]

    def test_files_are_fenced_into_the_user_message(self):
        status, body = self._post_json("/api/agent/run", {
            "prompt": "看这个",
            "files": [{"name": "a.py", "text": "print(1)\n"}],
        })
        self.assertEqual(status, 200, body)
        sent = self.upstream.requests[0]["messages"][-1]["content"]
        self.assertEqual(sent, "看这个\n\n【附件：a.py】\n```python\nprint(1)\n```")

    def test_oversize_file_is_400(self):
        status, body = self._post_json("/api/agent/run", {
            "prompt": "x",
            "files": [{"name": "big.txt", "text": "x" * (400 * 1024 + 1)}],
        })
        self.assertEqual(status, 400)
        self.assertIn("太大", body["error"])


class LanguageContractCase(AgentApiContractCase):
    """工具描述的语言：目录只有服务端一份，界面语言决定用 desc 还是 desc_en。"""

    scripts = [[answer_round("ok")[0], answer_round("ok")[1]]]

    def test_zh_descriptions_by_default(self):
        status, _ = self._post_json("/api/agent/run", {"prompt": "看看工具"})
        self.assertEqual(status, 200)
        descs = [t["function"]["description"] for t in self.upstream.requests[0].get("tools") or []]
        self.assertTrue(descs)
        self.assertTrue(any("列出目录" in d for d in descs), descs)

    def test_en_descriptions_when_asked(self):
        status, _ = self._post_json("/api/agent/run", {"prompt": "list tools", "lang": "en"})
        self.assertEqual(status, 200)
        descs = [t["function"]["description"] for t in self.upstream.requests[0].get("tools") or []]
        self.assertTrue(descs)
        self.assertFalse(any("列出目录" in d for d in descs), "英文界面不该再收到中文描述")
        self.assertTrue(all(d.isascii() for d in descs), descs)


class LegacySessionContractCase(AgentApiContractCase):
    """老会话没记 model（旧前端把模型存在全局）：必须能正常发消息，回落到激活卡。"""

    scripts = [[answer_round("老会话也能用")[0], answer_round("老会话也能用")[1]]]

    def test_conv_without_model_still_runs(self):
        index = {
            "workspaces": [{
                "id": "w1", "name": "测试", "folder": str(self.ws).replace("\\", "/"),
                "includeListing": False,
                "convs": [{"id": "c1", "perm": "off"}],      # 注意：没有 model
            }],
        }
        (self.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")

        status, body = self._post_json("/api/agent/run", {"conv": "c1", "prompt": "在吗"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["message"]["content"], "老会话也能用")
        # 发给上游的 model 是激活卡的别名，不是空串、也不是槽位名
        self.assertEqual(self.upstream.requests[0]["model"], "qwen")


    def test_conv_without_model_still_streams(self):
        """UI 走的是 /api/agent/stream，同一条解析路径也要能过。"""
        index = {
            "workspaces": [{
                "id": "w1", "name": "测试", "folder": str(self.ws).replace("\\", "/"),
                "includeListing": False,
                "convs": [{"id": "c1", "perm": "off"}],      # 没有 model
            }],
        }
        (self.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")

        frames = self._post_sse("/api/agent/stream", {"conv": "c1", "prompt": "在吗"})
        types = [name for name, _ in frames]
        self.assertEqual(types[0], "turn.started")
        self.assertEqual(types[-1], "turn.finished")
        self.assertEqual(frames[-1][1]["finish_reason"], "stop")
        self.assertEqual(self.upstream.requests[0]["model"], "qwen")


if __name__ == "__main__":
    unittest.main()
