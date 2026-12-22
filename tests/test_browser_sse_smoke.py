# -*- coding: utf-8 -*-
"""用真无头浏览器验证「浏览器能消费服务端事件流」和整条聊天页链路。

`scripts/dev/browser_sse_smoke.mjs` 用 CDP 驱动无头 Edge：
- `module` 模式：把 `agent-client.js` 原件注入页面，直接调 `streamAgentTurn()`；
- `chat` 模式：加载真 `/chat`，开开关、往输入框发一句、等服务端写回后重载可见；
- `approval-allow` / `approval-deny`：模型要写文件 → 自动点「允许」/「拒绝」；
- `abort`：上游慢速吐字时点停止 → 检查会话里留下 interrupted 占位。

没有浏览器或没有 node 时自动 skip；CDP 起不来（退出码 3）也 skip ——
不能因为环境缺件让整套测试红掉。
"""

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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "dev" / "browser_sse_smoke.mjs"
BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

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


def answer_round(text):
    return [
        {"choices": [{"delta": {"content": text}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 3, "completion_tokens": 2}},
    ]


def tool_round(name, args, call_id="call_1"):
    return [
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
        }]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(size)
        scripts = getattr(self.server, "scripts", None) or []
        script = scripts.pop(0) if scripts else answer_round("浏览器收到")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        delay = float(getattr(self.server, "delay", 0.0) or 0.0)
        try:
            before_first = float(getattr(self.server, "delay_before", 0.0) or 0.0)
            if before_first:
                time.sleep(before_first)
            for obj in script:
                self.wfile.write(_sse(obj))
                self.wfile.flush()
                if delay:
                    time.sleep(delay)
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def log_message(self, *args):
        pass


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _browser():
    for path in BROWSERS:
        if Path(path).is_file():
            return path
    return ""


class BrowserSseSmokeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")
        cls.browser = _browser()
        if not cls.node or not cls.browser:
            raise unittest.SkipTest("没有 node 或无头浏览器，跳过浏览器冒烟")
        if not SCRIPT.is_file():
            raise unittest.SkipTest("browser_sse_smoke.mjs 不见了")

        cls.tmp = Path(tempfile.mkdtemp(prefix="browser-smoke-"))
        cls.ws = cls.tmp / "ws"
        cls.ws.mkdir()
        cls.data = cls.tmp / "data"
        cls.data.mkdir()
        cls._write_index()

        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
        cls.upstream.scripts = []
        cls.upstream.delay = 0.0
        cls.upstream.delay_before = 0.0
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        upstream_port = cls.upstream.server_address[1]

        conf = cls.tmp / "llama.conf.ini"
        conf.write_text(CONF.format(ws=str(cls.ws).replace("\\", "/"), port=upstream_port),
                        encoding="utf-8")

        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(conf),
            "LLAMA_PANEL_DATA": str(cls.data),
            # B-19：面板日志写临时目录，不污染仓库 panel/panel.log
            "LLAMA_PANEL_LOG": str(cls.tmp / "panel-app.log"),
            "PYTHONIOENCODING": "utf-8",
        })
        cls.panel_port = _free_port()
        cls.panel_log = open(cls.tmp / "panel.log", "wb")
        cls.panel = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(cls.panel_port)],
            env=env, cwd=str(ROOT), stdout=cls.panel_log, stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                import urllib.request

                with urllib.request.urlopen(
                        f"http://127.0.0.1:{cls.panel_port}/api/state", timeout=2) as resp:
                    if resp.status == 200:
                        return
            except Exception:  # noqa: BLE001
                time.sleep(0.3)
        raise RuntimeError("面板没起来")

    @classmethod
    def _write_index(cls, perm=None, conv="c1"):
        index = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": conv,
            "workspaces": [{"id": "w1", "name": "冒烟", "folder": str(cls.ws).replace("\\", "/"),
                            "includeListing": False,
                            "convs": [{"id": conv, "perm": perm, "model": "qwen"}]}],
        }
        (cls.data / "chat-sessions.json").write_text(json.dumps(index, ensure_ascii=False),
                                                     encoding="utf-8")
        for name in ("c1.json", "c2.json", "c3.json", "c4.json", "c5.json"):
            (cls.data / "session-messages" / name).unlink(missing_ok=True)
        # 审批状态也要清：kind 模式下批准过一类工具，后续同类调用就不问了
        (cls.data / "approval-state.json").unlink(missing_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.panel.terminate()
        try:
            cls.panel.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.panel.kill()
        cls.panel_log.close()
        cls.upstream.shutdown()
        cls.upstream.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _reset(self, *, perm=None, scripts=None, delay=0.0, delay_before=0.0, conv="c1"):
        self._write_index(perm=perm, conv=conv)
        self.upstream.scripts = list(scripts or [])
        self.upstream.delay = delay
        self.upstream.delay_before = delay_before

    def _run_smoke(self, mode, path, extra=(), conv="c1"):
        proc = subprocess.run(
            [self.node, str(SCRIPT),
             "--url", f"http://127.0.0.1:{self.panel_port}{path}",
             "--browser", self.browser,
             "--mode", mode,
             "--cdp-port", str(_free_port()),
             "--conv", conv,
             "--prompt", "浏览器冒烟：你好",
             "--timeout", "45000",
             *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
        )
        if proc.returncode == 3:
            self.skipTest("浏览器环境不可用（CDP 起不来）：" + (proc.stderr or "").strip()[:300])
        self.assertEqual(proc.returncode, 0, f"浏览器冒烟失败：\n{proc.stdout}\n{proc.stderr}")
        return json.loads(proc.stdout.strip().splitlines()[-1])

    # -- 场景 ----------------------------------------------------------

    def test_1_browser_consumes_the_event_stream(self):
        self._reset()
        payload = self._run_smoke("module", "/api/ping")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["types"][0], "turn.started")
        self.assertEqual(payload["types"][-1], "turn.finished")
        self.assertIn("message.delta", payload["types"])
        self.assertEqual(payload["finish_reason"], "stop")
        self.assertEqual(payload["content"], "浏览器收到")

    def test_2_chat_page_end_to_end(self):
        self._reset()
        payload = self._run_smoke("chat", "/chat")
        self.assertEqual(payload["user"], "浏览器冒烟：你好")
        self.assertEqual(payload["content"], "浏览器收到")
        self.assertEqual(payload["roles"], ["user", "assistant"])

    def test_3_approval_allow_writes_the_file(self):
        self._reset(perm="full", conv="c3", scripts=[
            tool_round("write_file", {"path": "out.txt", "content": "写进来了"}),
            answer_round("写好了"),
        ])
        payload = self._run_smoke("approval-allow", "/chat", conv="c3")
        self.assertEqual(payload["content"], "写好了")
        self.assertTrue((self.ws / "out.txt").is_file(), "点了允许应该真的落盘")
        self.assertEqual((self.ws / "out.txt").read_text(encoding="utf-8"), "写进来了")
        # 工具回执里是"已写入 out.txt"这类回执，不是文件内容
        self.assertTrue(any("out.txt" in t for t in payload["tools"]), payload["tools"])

    def test_4_approval_deny_does_not_write(self):
        self._reset(perm="full", conv="c4", scripts=[
            tool_round("write_file", {"path": "denied.txt", "content": "不该写"}),
            answer_round("没写"),
        ])
        payload = self._run_smoke("approval-deny", "/chat", conv="c4")
        self.assertFalse((self.ws / "denied.txt").exists(), "点了拒绝不能落盘")
        self.assertTrue(any("用户拒绝执行" in t for t in payload["tools"]),
                        payload["tools"])
        audit = self.data / "approval.log"
        self.assertTrue(audit.is_file(), "拒绝要写审计")
        self.assertIn("refused", audit.read_text(encoding="utf-8"))

    def test_5_abort_keeps_partial_answer(self):
        slow = [{"choices": [{"delta": {"content": f"第{i}段"}}]} for i in range(8)]
        slow.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[slow], delay=0.4)
        payload = self._run_smoke("abort", "/chat", extra=("--abort-after", "1400"))
        self.assertTrue(payload["interrupted"], f"应当是中断轮：{payload}")
        self.assertEqual(payload["roles"][-1], "assistant")
        # 2026-12-14 实测反馈：停止后没有「删除本轮」入口。页面必须自己等中断占位落库后
        # 重绘（不能再像以前那样要手动再 loadState 一次才看得见）。
        self.assertGreaterEqual(payload["deleteButtons"]["question"], 1,
                                f"中断后提问要有「删除这条提问」入口：{payload}")
        self.assertGreaterEqual(payload["deleteButtons"]["round"], 1,
                                f"中断轮要有「删除本轮」入口：{payload}")

    def test_6_switch_keeps_answer_running_and_blocks_other_send(self):
        slow = [{"choices": [{"delta": {"content": f"第{i}段"}}]} for i in range(10)]
        slow.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[slow], delay=0.25)
        payload = self._run_smoke("switch", "/chat")
        gate = payload.get("switchGate") or {}
        self.assertTrue(gate.get("busy"), "切换会话后旧流必须还在跑")
        self.assertGreaterEqual(gate.get("spinners", 0), 1, "旧会话应在列表显示运行标记")
        self.assertEqual(gate.get("queue"), 0, "单模型下另一个会话发送应被拦截，不能偷偷进队列")
        self.assertEqual(gate.get("messages"), 0, "被拦截的发送不应写入新会话")
        self.assertEqual(gate.get("input"), "另一个会话里的草稿", "打字内容要保留")
        self.assertEqual((gate.get("stayed") or {}).get("active"), gate.get("active"),
                         "后台流保存冲突（409）不能把操作者抢回旧会话")
        self.assertFalse(payload.get("interrupted"), f"切换会话不应中断回答：{payload}")
        self.assertEqual(payload.get("roles"), ["user", "assistant"])

    def test_7_scroll_is_not_forced_while_answering(self):
        long = [{"choices": [{"delta": {"content": "这是一段用于撑高页面并观察滚动的回答。" * 4}}]}
                for _ in range(20)]
        long.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[long], delay=1.0)
        payload = self._run_smoke("scroll", "/chat")
        sc = payload.get("scrollCheck") or {}
        self.assertTrue(sc.get("during", {}).get("busy"), "滚动检查时回答应仍在进行")
        self.assertLessEqual(sc.get("during", {}).get("top", 999), 2,
                             f"翻到顶部后回答继续时滚动条不能被抢回：{sc}")
        self.assertLessEqual(sc.get("after", {}).get("top", 999), 2,
                             f"回答结束也不能把正在读旧内容的操作者拉走：{sc}")

    def test_8_delete_confirm_keeps_the_thread_until_confirmed(self):
        """停止后停在删除确认窗：后台 reload/409 重绘不能把回答框和删除入口擦掉；
        确认后仍能把这一轮真正删掉（提问下标要按当前 state 重算）。"""
        slow = [{"choices": [{"delta": {"content": f"第{i}段"}}]} for i in range(10)]
        slow.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[slow], delay=0.25)
        payload = self._run_smoke("abort-delete", "/chat", extra=("--abort-after", "800"))
        check = payload.get("deleteCheck") or {}
        self.assertTrue(payload.get("ok"), payload)
        self.assertTrue((check.get("before") or {}).get("answer"),
                        f"停止后应有中断回答：{check}")
        self.assertGreaterEqual((check.get("before") or {}).get("delq", 0), 1, check)
        self.assertTrue((check.get("during") or {}).get("dialog"),
                        f"确认窗口不应被重绘关闭：{check}")
        self.assertTrue((check.get("during") or {}).get("answer"),
                        f"确认窗口打开时回答框被擦掉了：{check}")
        self.assertGreaterEqual((check.get("during") or {}).get("delq", 0), 1,
                               f"确认窗口打开时删除入口被擦掉了：{check}")
        self.assertEqual((check.get("after") or {}).get("messages"), 0,
                         f"确认删除后这一轮应清空：{check}")
        self.assertFalse((check.get("after") or {}).get("answer"), check)

    def test_9_delete_round_confirm_also_survives_reload(self):
        slow = [{"choices": [{"delta": {"content": f"第{i}段"}}]} for i in range(10)]
        slow.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[slow], delay=0.25)
        payload = self._run_smoke("abort-delete", "/chat",
                                  extra=("--abort-after", "800", "--delete-selector", ".del"))
        check = payload.get("deleteCheck") or {}
        self.assertTrue(payload.get("ok"), payload)
        self.assertTrue((check.get("during") or {}).get("answer"),
                        f"确认窗口打开时回答框被擦掉了：{check}")
        self.assertEqual((check.get("after") or {}).get("messages"), 0, check)
        self.assertFalse((check.get("after") or {}).get("answer"), check)

    def test_10_prefill_shows_a_status_instead_of_an_empty_bubble(self):
        self._reset(scripts=[answer_round("预填充完成后回答")], delay_before=1.8)
        payload = self._run_smoke("prefill", "/chat")
        check = payload.get("prefillCheck") or {}
        self.assertTrue(check.get("sawPending"), f"首字前应显示 Prefill 状态：{check}")
        self.assertIn("Prefill", (check.get("before") or {}).get("label", ""), check)
        self.assertTrue((check.get("before") or {}).get("pending"), check)
        self.assertEqual((check.get("before") or {}).get("answer"), "", "此时还没有正文")
        self.assertFalse((check.get("after") or {}).get("pending"), "首字出现后状态应让位给正文")
        self.assertTrue((check.get("after") or {}).get("answer"), check)
        self.assertEqual(payload["content"], "预填充完成后回答")
        self.assertFalse(payload["interrupted"], payload)

    def test_11_soft_refresh_keeps_settings_draft_and_running_answer(self):
        chunks = [{"choices": [{"delta": {"content": f"软刷新第{i}段"}}]} for i in range(14)]
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[chunks], delay=0.25)
        payload = self._run_smoke("soft-refresh", "/chat")
        check = payload.get("softRefreshCheck") or {}
        before, after = check.get("before") or {}, check.get("after") or {}
        self.assertTrue(check.get("opened"), f"设置应已打开：{check}")
        self.assertTrue((check.get("soft") or {}).get("ok"), check)
        self.assertTrue(before.get("open") and after.get("open"), f"软刷新不能关闭设置：{check}")
        self.assertEqual(after.get("softImmediate"), "未保存的设置草稿（软刷新不能覆盖）", check)
        self.assertEqual(after.get("draft"), "未保存的设置草稿（软刷新不能覆盖）",
                         f"后台重绘也不能覆盖已打开设置的未保存草稿：{check}")
        self.assertEqual(after.get("marker"), "same-document", "软刷新不能重建文档")
        self.assertTrue(after.get("busy"), "软刷新不能中断当前回答")
        self.assertTrue(check.get("grew"), f"刷新后正文应继续增长：{check}")
        self.assertEqual(payload["content"], "".join(f"软刷新第{i}段" for i in range(14)))
        self.assertFalse(payload["interrupted"], payload)

    def test_12_hard_reload_resumes_the_running_answer(self):
        chunks = [{"choices": [{"delta": {"content": f"刷新续传第{i}段"}}]} for i in range(14)]
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}]})
        self._reset(scripts=[chunks], delay=0.25)
        payload = self._run_smoke("hard-reload", "/chat", extra=("--timeout", "60000"))
        check = payload.get("hardReloadCheck") or {}
        before, during = check.get("before") or {}, check.get("during") or {}
        self.assertTrue(before.get("busy"), check)
        self.assertTrue(before.get("answer"), check)
        self.assertTrue(check.get("markerGone"), "应发生真正的页面重载")
        self.assertTrue(during.get("markerGone"), check)
        self.assertTrue(during.get("busy"), f"重载后应自动接回运行中的回合：{check}")
        self.assertTrue(during.get("answer"), check)
        self.assertTrue(during.get("answer", "").startswith(before.get("answer", "")),
                        f"重放应从已生成内容接上：{check}")
        self.assertEqual(payload["content"], "".join(f"刷新续传第{i}段" for i in range(14)))
        self.assertEqual(payload["roles"], ["user", "assistant"])
        self.assertFalse(payload["interrupted"], payload)
        self.assertFalse(payload["failed"], payload)

    def test_13_tool_first_turn_shows_calling_tool_instead_of_blank_bubble(self):
        self._reset(perm="full", scripts=[
            tool_round("write_file", {"path": "status.txt", "content": "先调工具也要有提示"}),
            answer_round("写好了"),
        ])
        payload = self._run_smoke("approval-status", "/chat")
        check = payload.get("toolPendingCheck") or {}
        snap = check.get("snap") or {}
        self.assertTrue(check.get("sawCall"), f"工具审批等待时应显示调用提示：{check}")
        self.assertTrue(snap.get("pending"), check)
        self.assertIn("正在调用工具：write_file", snap.get("label", ""), check)
        self.assertEqual(snap.get("raw"), "", "此轮没有正文，不应等到有正文才提示")
        self.assertFalse(snap.get("think"), "此轮没有思考")
        self.assertTrue(snap.get("approvalOpen"), "此时应正在等待审批")
        self.assertEqual(payload["content"], "写好了")
        self.assertFalse(payload["interrupted"], payload)

    def test_14_hard_reload_restores_pending_approval(self):
        # 用独立会话：同一面板进程里 c1 在 test_13 已批准过同类 write_file（standard 只问一次）
        self._reset(perm="full", conv="c5", scripts=[
            tool_round("write_file", {"path": "after_reload.txt", "content": "审批后写入"}),
            answer_round("审批后写好了"),
        ])
        payload = self._run_smoke("hard-reload-approval", "/chat", conv="c5")
        check = payload.get("reloadApprovalCheck") or {}
        snap = check.get("snap") or {}
        self.assertTrue(check.get("ready"), check)
        self.assertTrue(check.get("reopened"), f"硬刷新后原审批单应可继续操作：{check}")
        self.assertTrue(snap.get("markerGone"), check)
        self.assertTrue(snap.get("approvalOpen"), check)
        self.assertEqual(payload["content"], "审批后写好了")
        self.assertFalse(payload["interrupted"], payload)
        self.assertTrue((self.ws / "after_reload.txt").is_file(), "恢复后的允许必须真的执行工具")
        self.assertEqual((self.ws / "after_reload.txt").read_text(encoding="utf-8"), "审批后写入")

    def test_15_dsh_width_drag_and_turn_rail_in_real_browser(self):
        # 纯前端布局：预写 8 轮会话文件，用 CDP 的真实鼠标事件检查 DSH 同款的两侧宽度
        # 拖柄、localStorage 持久化、轮次条悬停预览、点击跳轮和硬刷新恢复。
        self._reset()
        messages = []
        for i in range(1, 9):
            messages.append({"role": "user", "content": f"第{i}轮问题：请检查布局"})
            messages.append({"role": "assistant", "content": f"第{i}轮回答：" +
                             "用于撑高页面并验证轮次导航与宽度拖动的内容。" * 18})
        body = {"v": 1, "id": "c1", "wsId": "w1", "title": "布局检查",
                "messages": messages, "summary": "", "summaryUpTo": 0}
        msg_dir = self.data / "session-messages"
        msg_dir.mkdir(parents=True, exist_ok=True)
        (msg_dir / "c1.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        payload = self._run_smoke("layout", "/chat", extra=("--timeout", "60000"))
        before, hovered = payload["before"], payload["hovered"]
        self.assertEqual(payload["errors"], [], payload["errors"])
        self.assertEqual(before["handles"], 2)
        self.assertEqual(before["widthVar"], "860px")
        self.assertAlmostEqual(before["threadWidth"], 860, delta=1)
        self.assertAlmostEqual(before["composerWidth"], 860, delta=1)
        self.assertFalse(before["railHidden"], "1600px 宽屏应显示轮次选择条")
        self.assertEqual(before["marks"], 8)
        self.assertEqual(before["active"], "8", "渲染后滚到底，最后一轮应是活动刻度")
        self.assertGreater(before["scrollTop"], 0)
        self.assertNotEqual(before["restTransform"], before["activeTransform"])
        self.assertTrue(payload["hoveredClass"], "悬停的非当前轮刻度应放大")
        self.assertFalse(hovered["previewHidden"])
        self.assertIn("第1轮问题", hovered["previewPrompt"])
        self.assertIn("第1轮回答", hovered["previewResponse"])
        self.assertTrue(payload["jumped"], "点击第一轮刻度应把活动轮次与滚动位置带到第一轮")
        self.assertEqual(payload["afterJump"]["active"], "1")
        self.assertLess(payload["afterJump"]["scrollTop"], before["scrollTop"])
        right = payload["afterRight"]
        self.assertEqual(right["widthVar"], "1060px")
        self.assertAlmostEqual(right["threadWidth"], 1060, delta=1)
        self.assertAlmostEqual(right["composerWidth"], 1060, delta=1)
        self.assertEqual(right["saved"], "1060", "鼠标松开后应写入 localStorage")
        self.assertFalse(right["railHidden"], "拖宽后仍留有足够左侧留白")
        left = payload["afterLeft"]
        self.assertEqual(left["widthVar"], "1100px", "左拖柄向左拖 20px 应再宽 40px")
        self.assertEqual(left["saved"], "1100")
        self.assertTrue(payload["reloadedReady"], "硬刷新后页面与新模块应就绪")
        reload = payload["afterReload"]
        self.assertEqual(reload["widthVar"], "1100px", "硬刷新后应从 localStorage 恢复宽度")
        self.assertAlmostEqual(reload["threadWidth"], 1100, delta=1)
        self.assertAlmostEqual(reload["composerWidth"], 1100, delta=1)
        self.assertEqual(reload["saved"], "1100")

    def test_16_ask_card_uses_bubble_surface_and_readable_controls_on_custom_background(self):
        # 真实渲染：历史/重载后的 ask_user 卡片在 .thread 顶层、实时卡片在 assistant .bub 内。
        # 模拟深色背景图的自适应浅色字（bg-ink-light）——卡片表面必须与普通回答气泡一致，
        # 不能再用浅色 panel2 盖一层导致白字白底；实色按钮/输入框恢复主题原色。
        self._reset()
        payload = self._run_smoke("ask-surface", "/chat")
        snap = payload["snapshot"]
        self.assertEqual(payload["errors"], [], payload["errors"])
        self.assertEqual(snap["adaptive"], "rgb(247, 249, 252)", snap)
        hist, bubble, live = snap["hist"], snap["liveBubble"], snap["liveCard"]
        self.assertIn("gradient", hist["bgImage"], hist)
        self.assertEqual(hist["bgImage"], bubble["bgImage"],
                         "历史询问卡片的背景应与普通 assistant 气泡相同")
        self.assertEqual(hist["bgColor"], bubble["bgColor"])
        self.assertEqual(hist["radius"], bubble["radius"])
        self.assertAlmostEqual(hist["left"], bubble["left"], delta=1.5,
                               msg="询问卡片应与普通回答气泡左边对齐")
        self.assertAlmostEqual(hist["width"], bubble["width"], delta=1.5)
        self.assertEqual(live["bgImage"], "none",
                         "实时询问卡片在已有回答气泡内不能再叠一层背景")
        self.assertEqual(live["bgColor"], "rgba(0, 0, 0, 0)")
        self.assertEqual(live["borderTop"], "0px")
        self.assertAlmostEqual(live["left"], bubble["left"] + 16, delta=1.5,
                               msg="实时卡片应贴在气泡的 padding 内，而不是独立凸出")
        self.assertAlmostEqual(live["width"], bubble["width"] - 32, delta=1.5)
        self.assertEqual(snap["questionColor"], snap["liveQuestionColor"])
        self.assertNotEqual(snap["questionColor"], snap["bodyColor"],
                            "背景图自适应浅色字应仍然生效（问题文字不是深色主题字）")
        # 实色按钮/输入框里的字必须是原主题字色，不能在浅色 field 上沿用 bg-ink-light 的白字。
        for key in ("optionColor", "liveOptionColor", "inputColor"):
            self.assertEqual(snap[key], snap["bodyColor"], f"{key} 应恢复主题原字色")
        self.assertNotEqual(snap["optionBg"], "rgba(0, 0, 0, 0)")
        self.assertNotEqual(snap["inputBg"], "rgba(0, 0, 0, 0)")
        self.assertEqual(snap["optionOpacity"], "0.58", "已结算的选项应明确置灰")

    def test_17_language_options_always_use_their_own_language(self):
        # 切到 English 打开设置：语言 select 的 option 与自绘 TLSelect 菜单项都必须是
        # “简体中文 / English”两个自称，不能被翻译成 “Simplified Chinese / English”。
        self._reset()
        payload = self._run_smoke("language-autonyms", "/chat")
        self.assertEqual(payload["errors"], [], payload["errors"])
        expected = ["简体中文", "English"]
        en = payload["en"]
        self.assertEqual(en["lang"], "en")
        self.assertEqual(en["options"], expected)
        self.assertEqual(en["items"], expected, "English 界面下自绘语言菜单项不能变成英文翻译名")
        self.assertNotIn("Simplified Chinese", en["options"] + en["items"] + [en["button"]])
        self.assertTrue(any(x in en["button"] for x in expected), en["button"])
        open_menu = payload["enOpen"]
        self.assertTrue(open_menu["menuOpen"], "点击自绘按钮后语言菜单应展开")
        self.assertEqual(open_menu["options"], expected)
        self.assertEqual(open_menu["items"], expected)
        zh = payload["zh"]
        self.assertTrue(zh["lang"].lower().startswith("zh"), zh["lang"])
        self.assertEqual(zh["options"], expected)
        self.assertEqual(zh["items"], expected)

    def test_18_console_two_column_layout_groups_and_conditional_fields_in_real_browser(self):
        # 真 / 控制台的几何 + 真实脚本运行：左栏四块、右栏 操作条→参数→文件→harness，
        # harness 默认折叠且有状态摘要，MoE 参数仅在 MoE 模型直接展示，否则收进高级折叠。
        self._reset()
        payload = self._run_smoke("console-redesign", "/")
        self.assertEqual(payload["errors"], [], payload["errors"])
        snap = payload["snapshot"]
        self.assertFalse(snap["overflowX"], "控制台桌面宽度不应出现横向溢出")
        self.assertEqual(snap["actionPosition"], "sticky")
        self.assertEqual(snap["harnessOpen"], False, "harness 功能（全局）默认折叠")
        for part in ("harnessNet", "harnessRounds"):
            self.assertTrue(snap[part], snap)
            self.assertNotIn("—", snap[part], snap)
        self.assertIn("联网：", snap["harnessNet"])
        self.assertIn("摘要：", snap["harnessSummary"])
        self.assertIn("回合：", snap["harnessRounds"])
        self.assertNotEqual(snap["harnessSandbox"], "沙箱：—", "沙箱摘要应由 sandbox.js 更新")
        self.assertIn("沙箱：", snap["harnessSandbox"])
        by_id = {x["id"]: x for x in snap["order"]}
        self.assertEqual(snap["fileRows"], ["modelFileItem", "mmprojItem", "mtpItem", "engramItem"])
        self.assertEqual(snap["visibleSamplerMain"], 6, "采样参数应直接露出六项")
        self.assertGreaterEqual(snap["visibleSwitches"], 6)
        self.assertEqual(snap["primary"], "应用并重启")
        self.assertEqual(snap["reg"], "一键调参")
        self.assertFalse(snap["thinkSaveBtn"], "思考上限不再有独立保存按钮")
        self.assertIn("自动保存", snap["thinkHint"])
        # 左栏四块从上到下；右栏操作条→参数→文件→harness；都在底栏诊断之前。
        left_ids = ["modelsCard", "statusGroup", "permsGroup", "lookCard"]
        self.assertEqual([by_id[x]["top"] for x in left_ids], sorted(by_id[x]["top"] for x in left_ids))
        right_ids = ["applyBar", "paramsCard", "filesCard", "harnessGroup"]
        self.assertEqual([by_id[x]["top"] for x in right_ids], sorted(by_id[x]["top"] for x in right_ids))
        self.assertLess(by_id["lookCard"]["top"], by_id["diagGroup"]["top"])
        self.assertLess(by_id["harnessGroup"]["top"], by_id["diagGroup"]["top"])
        self.assertLess(snap["leftcol"]["left"] + snap["leftcol"]["width"], snap["rightcol"]["left"] + 1,
                        "左栏和右栏应在同一行并排")
        # 非 MoE：MoE 开关+数值都收进高级启动参数（折叠可见）；MoE：按类型搬回对应组。
        self.assertEqual(snap["dense"], {"switchParent": "advancedStartupFields",
                                          "numericParent": "advancedStartupFields",
                                          "advancedHidden": False})
        self.assertEqual(snap["moe"], {"switchParent": "switchFields",
                                        "numericParent": "numericFields",
                                        "advancedHidden": True})
        # 自动保存（真实输入事件 → 900ms 防抖 → POST）与 dirty 保护的真实 JS 行为。
        beh = payload["behavior"]
        self.assertEqual(len(beh["calls"]), 1, beh)
        self.assertTrue(beh["calls"][0]["model"])
        self.assertEqual(beh["calls"][0]["think_max_tok"], 321)
        self.assertFalse(beh["dirtyWhileThinkAuto"], "自动保存项不应触发切卡未保存保护")
        self.assertIn("已自动保存", beh["autoHint"])
        self.assertIn("应用并重启模型后生效", beh["autoHint"])
        self.assertTrue(beh["dirtyAfterCtx"], "普通启动参数改动应被识别为未保存")
        self.assertTrue(beh["baselineReset"])
        # 问号圈：点击/再点切换固定说明；模型卡：无下方重复别名行，上方有改名入口并生效。
        self.assertEqual(beh["help"]["open"]["expanded"], "true")
        self.assertTrue(beh["help"]["open"]["visible"])
        self.assertIn("服务、显存内存与对话测速", beh["help"]["open"]["text"])
        self.assertEqual(beh["help"]["closed"], {"expanded": "false", "hidden": True})
        ren = beh["rename"]
        self.assertEqual(ren["beforeName"], "旧名字")
        self.assertEqual(ren["afterName"], "新名字")
        self.assertEqual(ren["hadAliasRow"], 0, "模型卡下方重复的别名行应已删除")
        self.assertTrue(ren["renameEntry"])
        self.assertTrue(ren["copyEntry"])
        self.assertEqual(ren["serverName"], "新名字")
        self.assertEqual(ren["nameInput"], "新名字")

    def test_19_settings_four_modules_and_global_background_in_real_browser(self):
        # 设置弹窗：四栏（个性化/文件选取/显示设置/harness设置）各自一张模块卡；
        # 全局默认背景写入设置+sidecar rev，默认生效、模型卡背景覆盖、清除后回主题渐变。
        self._reset()
        payload = self._run_smoke("settings-layout", "/chat")
        self.assertEqual(payload["errors"], [], payload["errors"])
        snap = payload["snapshot"]
        self.assertEqual([m["id"] for m in snap["mods"]],
                         ["setPersonal", "setFiles", "setDisplay", "setHarness"])
        self.assertEqual([m["title"] for m in snap["mods"]],
                         ["个性化", "文件选取", "显示设置", "harness设置"])
        self.assertEqual(snap["gridCols"], 4, "宽屏设置弹窗应并排四栏")
        self.assertGreater(snap["modalWidth"], 1300)
        self.assertTrue(snap["noHorizontalOverflow"])
        tops = [m["top"] for m in snap["mods"]]
        lefts = [m["left"] for m in snap["mods"]]
        self.assertTrue(max(tops) - min(tops) <= 1, "四栏应在同一行顶部对齐")
        self.assertEqual(lefts, sorted(lefts))
        self.assertTrue(all(m["width"] >= 250 for m in snap["mods"]))
        self.assertEqual(snap["owners"], {
            "personal": ["setPersonal"] * 7,
            "files": ["setFiles"] * 5,
            "display": ["setDisplay"] * 5,
            "harness": ["setHarness"] * 5,
        })
        self.assertEqual(snap["initialBg"], "")
        self.assertTrue(snap["previewHidden"])
        up = payload["upload"]
        self.assertTrue(up["rev"])
        self.assertEqual(up["cfgBg"], up["rev"])
        self.assertTrue(up["previewShown"])
        self.assertIn("role=__default__", up["previewSrc"])
        self.assertIn(up["rev"], up["previewSrc"])
        self.assertIn("自定义背景", up["hint"])
        self.assertTrue(up["defaultSkinApplied"], up)
        self.assertTrue(up["overrideApplied"], up)
        self.assertTrue(up["fallbackRestored"], up)
        self.assertTrue(up["hasBackgroundClass"])
        self.assertEqual(up["draftName"], "未保存草稿", "上传背景只能刷新背景预览，不能重置其它未保存的设置草稿")
        cleared = payload["cleared"]
        self.assertEqual(cleared["rev"], "")
        self.assertEqual(cleared["cfgBg"], "")
        self.assertTrue(cleared["previewHidden"])
        self.assertIn("主题渐变", cleared["hint"])
        self.assertFalse(cleared["hasBackgroundClass"])
        self.assertEqual(cleared["draftName"], "未保存草稿", "清除背景也不能重置其它未保存的设置草稿")

    def test_20_prefill_progress_bar_shows_real_percentages_then_gives_way_to_answer(self):
        # 上游以 llama.cpp return_progress 的 prompt_progress 字段报进度（空 delta chunk）。
        chunks = [
            {"choices": [{"delta": {}}], "prompt_progress": {"total": 1000, "cache": 200, "processed": 400, "time_ms": 11}},
            {"choices": [{"delta": {}}], "prompt_progress": {"total": 1000, "cache": 200, "processed": 800, "time_ms": 55}},
            {"choices": [{"delta": {"content": "进度完成后的回答"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}],
             "usage": {"prompt_tokens": 1000, "completion_tokens": 4}},
        ]
        self._reset(scripts=[chunks], delay=0.5)
        payload = self._run_smoke("prefill-progress", "/chat")
        check = payload.get("prefillCheck") or {}
        self.assertTrue(check.get("sawPending"), check)
        self.assertIn("Prefill", (check.get("before") or {}).get("label", ""), check)
        for pct, expected in ((check.get("at40"), "40"), (check.get("at80"), "80")):
            self.assertIsNotNone(pct, check)
            self.assertFalse(pct["hidden"], pct)
            self.assertEqual(pct["pct"], expected + "%", pct)
            self.assertAlmostEqual(float(pct["width"].rstrip("%")), float(expected), delta=0.15)
            self.assertEqual(pct["role"], "progressbar", pct)
            self.assertEqual(pct["now"], expected, pct)
            self.assertEqual(pct["valuetext"], expected + "%", pct)
        self.assertFalse((check.get("after") or {}).get("pending"), "首字出现后整条等待状态（含进度条）应让位给正文")
        self.assertIn("进度完成后的回答", (check.get("after") or {}).get("answer", ""))
        self.assertEqual(payload["content"], "进度完成后的回答")
        self.assertFalse(payload["interrupted"], payload)


if __name__ == "__main__":
    unittest.main()
