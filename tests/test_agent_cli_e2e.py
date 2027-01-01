# -*- coding: utf-8 -*-
"""C 迁移阶段 1 的退出标准：CLI 全链路 E2E（设计文档 §7「无头 E2E」）。

真子进程 `python -m panel.cli` + 真面板执行面（`ctl.exec_tool` → `tools.run` → 审批/审计）
+ 假 llama-server（stdlib HTTP）+ 临时工作区/临时配置/临时数据目录。

四个场景：
1. read 工具多轮对话：模型第二轮能看到工具回执，退出码 0；
2. 会话权限是 full、但 CLI 没给 `--allow-write` → 上限被夹到 read，工具返回权限不足，
   文件没有被创建（**上限只降不升**的证据）；
3. 给了 `--allow-write` 但写操作需要人工审批 → 无头模式拒绝，`approval.log` 留下 refused 审计；
4. 目录清单功能已删除：旧工作区即使残留 includeListing=true，也不再注入目录内容。
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CONF = """[tools]
level = read
workspace = {ws}

# CLI 端到端测试只验证 CLI 回合链路，不测真实沙箱；显式关闭以免依赖平台能力与耗时。
[sandbox]
level = off

[gpu]
tools_level = full
# 端到端测试要验证写工具被审批拒绝：T1 的 write_file 免询问次数为 0。
trust = t1

[server]
alias = qwen
"""


def _line(obj):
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
         "usage": {"prompt_tokens": 12, "completion_tokens": 4}},
    ]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            payload = {"_bad_body": raw[:200].decode("utf-8", "replace")}
        self.server.requests.append(payload)
        chunks = self.server.next_script()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for item in chunks:
            self.wfile.write(_line(item))
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


class CliE2ECase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-e2e-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        (self.ws / "README.md").write_text("这是说明文件。", encoding="utf-8")
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text(CONF.format(ws=str(self.ws).replace("\\", "/")), encoding="utf-8")

    # -- 环境 ----------------------------------------------------------

    def _serve(self, scripts):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        httpd.requests = []
        httpd._scripts = list(scripts)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def next_script():
            if not httpd._scripts:
                return answer_round("（没有更多脚本）")
            return httpd._scripts.pop(0)

        httpd.next_script = next_script
        self.server = httpd
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    def _state(self, perm=None, include_listing=False):
        index = {
            "v": 1,
            "settings": {},
            "workspaces": [{
                "id": "w1", "name": "测试工作区", "folder": str(self.ws).replace("\\", "/"),
                "includeListing": include_listing,
                "convs": [{"id": "c1", "perm": perm, "model": "qwen"}],
            }],
            "activeWs": "w1",
            "activeConv": "c1",
        }
        (self.data / "chat-sessions.json").write_text(
            json.dumps(index, ensure_ascii=False), encoding="utf-8")

    def _cli(self, prompt, *extra, base=None):
        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(self.conf),
            "LLAMA_PANEL_DATA": str(self.data),
            # B-19：CLI 间接 import panelpaths，失败/提示日志不写仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(self.tmp / "panel-app.log"),
            "PYTHONIOENCODING": "utf-8",
        })
        return subprocess.run(
            [sys.executable, "-m", "panel.cli", "--prompt", prompt,
             "--base", base or f"http://127.0.0.1:{self.server.server_address[1]}", *extra],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
            encoding="utf-8", timeout=180,
        )

    # -- 断言辅助 ------------------------------------------------------

    def _tool_outputs(self, request_index):
        messages = self.server.requests[request_index].get("messages") or []
        return [m.get("content") or "" for m in messages if m.get("role") == "tool"]

    def _system(self, request_index):
        messages = self.server.requests[request_index].get("messages") or []
        for message in messages:
            if message.get("role") == "system":
                return message.get("content") or ""
        return ""

    # -- 场景 ----------------------------------------------------------

    def test_read_tool_multi_round_with_audit(self):
        base = self._serve([tool_round("read_file", {"path": "README.md"}),
                            answer_round("README 讲的是用法。")])
        self._state(perm=None)                      # 回落 [tools] level = read
        result = self._cli("读一下 README", "--quiet", base=base)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("README 讲的是用法", result.stdout)
        self.assertEqual(len(self.server.requests), 2)
        outputs = self._tool_outputs(1)
        self.assertEqual(len(outputs), 1)
        self.assertIn("这是说明文件", outputs[0])
        # 第二轮请求里带上了 tool_call 与回执
        roles = [m.get("role") for m in self.server.requests[1]["messages"]]
        self.assertIn("tool", roles)
        # 工具 schema 是按档位下发的
        names = [t["function"]["name"] for t in self.server.requests[0].get("tools") or []]
        self.assertIn("read_file", names)
        self.assertNotIn("write_file", names)

    def test_session_full_but_headless_caps_at_read(self):
        base = self._serve([tool_round("write_file", {"path": "out.txt", "content": "x"}),
                            answer_round("没写成。")])
        self._state(perm="full")                    # 会话给到 full，CLI 没给 --allow-write
        result = self._cli("把结果写进 out.txt", "--quiet", base=base)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.ws / "out.txt").exists(), "无头默认只读，文件不该被创建")
        outputs = self._tool_outputs(1)
        self.assertIn("权限不足", outputs[0])

    def test_write_requires_approval_and_is_refused_with_audit(self):
        base = self._serve([tool_round("write_file", {"path": "out.txt", "content": "x"}),
                            answer_round("需要你批准。")])
        self._state(perm="full")
        result = self._cli("把结果写进 out.txt", "--quiet", "--allow-write", base=base)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.ws / "out.txt").exists(), "审批未通过时不能落盘")
        outputs = self._tool_outputs(1)
        self.assertIn("需要人工审批", outputs[0])
        self.assertIn("无头模式不会自动同意", outputs[0])

        audit = self.data / "approval.log"
        self.assertTrue(audit.exists(), "拒绝也要写审计")
        lines = [json.loads(x) for x in audit.read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertTrue(any(x.get("event") == "refused" and x.get("tool") == "write_file" for x in lines),
                        lines)

    def test_directory_listing_is_gone_even_with_old_include_listing(self):
        base = self._serve([answer_round("看到了。")])
        self._state(perm=None, include_listing=True)
        result = self._cli("目录里有什么", "--quiet", base=base)

        self.assertEqual(result.returncode, 0, result.stderr)
        system = self._system(0)
        self.assertNotIn("目录内容（顶层，最多 80 项；仅供定位文件，不要主动罗列）：", system)
        self.assertNotIn("README.md", system)


if __name__ == "__main__":
    unittest.main()
