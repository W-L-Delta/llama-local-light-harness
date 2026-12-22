# -*- coding: utf-8 -*-
"""`/api/agent/*` 的一般真 HTTP 契约测试：run / stream / 上传 / 持久化 / 删除 / 重新生成 / 附件 / 语言 / 老会话。

和 `test_api_agent.py` 的区别：那边用假 handler 测适配层逻辑，这里起**真面板进程**
（`python panel/app.py`）+ 真 `PanelHTTPBase` + 假 llama-server，验证的是：

- 路由真的并进了 `POST_ROUTES`（不是只有 ROUTES 里挂着）；
- SSE 走的是 `_stream_start/_stream_write`，帧格式 `event: <type>\ndata: <json>`，
  首帧 `turn.started`、末帧 `turn.finished`，之后服务端关连接；
- 权限仍然来自服务端会话：客户端塞 level/workspace/role 不会改变行为；
- 错误走 `{"error": ...}` + 4xx，不是 500。

顺带能抓到"装配层读错端口"这类问题：假上游在随机端口上，如果 `server_base()`
退回默认 8080，这里会直接失败。

刷新/续传/取消与并发契约在 `test_api_agent_http.py`。
"""

import base64
import json
import unittest
import urllib.request

try:
    from _api_agent_http import AgentApiContractCase as _ContractCase, answer_round, tool_round
except ImportError:  # 从 repo 根以 tests.test_api_agent_http_contracts 方式加载
    from tests._api_agent_http import AgentApiContractCase as _ContractCase, answer_round, tool_round


class RunContractCase(_ContractCase):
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


class StreamContractCase(_ContractCase):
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


class AuthorityContractCase(_ContractCase):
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


class UploadContractCase(_ContractCase):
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


class PersistenceContractCase(_ContractCase):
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


class DeleteContractCase(_ContractCase):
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


class RegenContractCase(_ContractCase):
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


class TextAttachmentContractCase(_ContractCase):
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


class LanguageContractCase(_ContractCase):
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


class LegacySessionContractCase(_ContractCase):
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
