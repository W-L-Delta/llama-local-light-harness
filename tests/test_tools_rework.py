# -*- coding: utf-8 -*-
"""工具改版扩展：工具等级、新 handler、http_request 安全边界与 ask_user 协议。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import ctl  # noqa: E402
import modelcards_build  # noqa: E402
import tools  # noqa: E402
import tools_catalog  # noqa: E402
from agent import events as E  # noqa: E402
from agent import executor as ex  # noqa: E402
from agent import prompt as prompt_mod  # noqa: E402
from agent import runtime  # noqa: E402
from agent.loop import run_turn  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402
from core import asks, net  # noqa: E402


class ToolTierTest(unittest.TestCase):
    def test_tier_membership_and_counts(self):
        self.assertEqual(len(tools.tier_catalog()), 3)
        self.assertEqual([len(t["tools"]) for t in tools.tier_catalog()], [11, 20, 54])
        t1 = set(tools.tier_tool_names("tier1"))
        self.assertEqual(t1, {
            "get_time", "read_file", "list_dir", "write_file", "edit_file",
            "run_command", "web_search", "web_fetch", "view_image",
            "list_checkpoints", "undo",
        })
        for name in ("download_file", "search_text", "run_tests", "diff_view", "env_info"):
            self.assertIn(name, tools.tier_tool_names("tier2"))
            self.assertIn(name, tools.tier_tool_names("tier3"))
        for name in ("copy_file", "archive", "http_local", "screenshot",
                     "capture_window", "capture_desktop", "clipboard",
                     "git_inspect", "git_commit", "git_branch", "git_clone"):
            self.assertIn(name, tools.tier_tool_names("tier3"))
        for name in ("read_document", "create_docx", "create_xlsx", "create_pptx",
                     "edit_docx", "edit_xlsx", "edit_pptx", "export_pdf",
                     "pdf_pages", "diff_document"):
            self.assertIn(name, tools.tier_tool_names("tier3"))
        for legacy in ("grep", "search_codebase"):
            self.assertNotIn(legacy, tools.BY_NAME)
        for name in ("watch", "template", "notify", "schedule"):
            self.assertNotIn(name, tools.tier_tool_names("tier2"))
            self.assertIn(name, tools.tier_tool_names("tier3"))
        self.assertNotIn("delete_file", t1)
        self.assertNotIn("move_file", t1)
        self.assertNotIn("run_in_background", t1)
        self.assertNotIn("read_output", t1)
        self.assertNotIn("ask_user", tools.tier_tool_names("tier2"))
        self.assertNotIn("run_in_background", tools.tier_tool_names("tier2"))
        self.assertNotIn("read_output", tools.tier_tool_names("tier2"))
        self.assertIn("ask_user", tools.tier_tool_names("tier3"))
        self.assertIn("http_request", tools.tier_tool_names("tier3"))
        self.assertIn("run_python", tools.tier_tool_names("tier3"))
        self.assertIn("run_in_background", tools.tier_tool_names("tier3"))
        self.assertIn("read_output", tools.tier_tool_names("tier3"))
        self.assertIn("stop_background", tools.tier_tool_names("tier3"))
        self.assertIn("list_jobs", tools.tier_tool_names("tier3"))
        self.assertNotIn("stop_background", tools.tier_tool_names("tier2"))
        self.assertNotIn("list_jobs", tools.tier_tool_names("tier2"))
        # recall_context 是上下文维护 meta 工具：不在任何能力档位/自定义清单里。
        for tier in ("tier1", "tier2", "tier3"):
            self.assertNotIn("recall_context", tools.tier_tool_names(tier))
        self.assertEqual(set(tools.tier_tool_names("tier3")),
                         set(tools.BY_NAME) - set(tools_catalog.META_TOOLS))
        self.assertEqual(tools.tier_tool_names("custom", ["recall_context", "read_file"]),
                         ("read_file",))

    def test_custom_normalization_keeps_catalog_order_and_drops_unknown(self):
        got = tools.tier_tool_names("custom", ["http_request", "bogus", "read_file", "read_file"])
        self.assertEqual(got, ("read_file", "http_request"))
        self.assertEqual(tools.tier_tool_names("custom", []), ())

    def test_suggest_tier_thresholds(self):
        self.assertEqual(tools_catalog.suggest_tool_tier(4.0, 0), "tier1")
        self.assertEqual(tools_catalog.suggest_tool_tier(10.0, 0), "tier2")
        self.assertEqual(tools_catalog.suggest_tool_tier(30.0, 0), "tier3")
        self.assertEqual(tools_catalog.suggest_tool_tier(26.0, 8), "tier3")
        self.assertEqual(tools_catalog.suggest_tool_tier(3.0, 8), "tier1")
        self.assertEqual(tools_catalog.suggest_tool_tier(0.0, 0), "tier2")


class PromptLanguageTest(unittest.TestCase):
    def test_system_prompt_follows_lang(self):
        en = prompt_mod.build_system(prompt_mod.PromptInput(
            perm="write", workspace_note="missing", lang="en"))
        self.assertEqual(en, "Note: missing")
        zh = prompt_mod.build_system(prompt_mod.PromptInput(
            perm="write", workspace_note="missing", lang="zh"))
        self.assertEqual(zh, "注意：missing")
        for text in (en, zh):
            self.assertNotIn("For long-form writing", text)
            self.assertNotIn("写长文", text)

    def test_tool_notice_follows_lang_and_only_reports_delta(self):
        prev = prompt_mod.permission_signature("read", ["read_file"])
        nxt = prompt_mod.permission_signature("read", ["read_file", "write_file"])
        en = prompt_mod.permission_notice(prev, nxt, lang="en")
        self.assertIn("Added tools: write_file", en)
        self.assertNotIn("权限", en)
        zh = prompt_mod.permission_notice(prev, nxt, lang="zh")
        self.assertIn("新增可用工具：write_file", zh)
        # 权限标签变了但工具没变：两种语言都不提醒。
        same_tools = prompt_mod.permission_signature("write", ["read_file", "write_file"])
        self.assertEqual(prompt_mod.permission_notice(nxt, same_tools, lang="en"), "")
        self.assertEqual(prompt_mod.permission_notice(nxt, same_tools, lang="zh"), "")
        removed = prompt_mod.permission_notice(nxt, prev, lang="en")
        self.assertIn("Removed tools: write_file", removed)

    def test_model_notice_summary_and_history_notes_follow_lang(self):
        self.assertTrue(runtime.model_tools_notice("note", lang="en").startswith(
            "[System reminder] Tool settings notice:"))
        self.assertTrue(runtime.model_tools_notice("note", lang="zh").startswith(
            "【系统提醒】工具设置通知："))
        msgs = prompt_mod.assemble(system="sys", summary="sum", lang="en")
        self.assertIn("[Summary of earlier conversation]", msgs[0]["content"])
        interrupted = prompt_mod.to_api_message(
            {"role": "assistant", "content": "half", "interrupted": True}, lang="en")
        self.assertIn("The user interrupted", interrupted["content"])
        self.assertIn("【附件：", prompt_mod.attach_files("x", [{"name": "a.txt", "text": "y"}], lang="zh"))
        self.assertIn("[Attachment: a.txt]", prompt_mod.attach_files(
            "x", [{"name": "a.txt", "text": "y"}], lang="en"))


class ToolsTierFieldsTest(unittest.TestCase):
    def _q4_10b(self):
        # quant_bpp("Q4_K_M") ≈ 0.58；体积/0.58/1e9 ≈ 10B。
        return int(10e9 * 0.58)

    def test_missing_tier_gets_editable_recommendation(self):
        f = modelcards_build._tools_tier_fields(
            {}, "gpu", {"experts": 0}, self._q4_10b(), "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(f["tools_tier"], "tier2")
        self.assertFalse(f["tools_tier_explicit"])
        self.assertIn("read_file", f["tools_allowed"])
        self.assertNotIn("http_request", f["tools_allowed"])

    def test_explicit_custom_keeps_only_known_tools(self):
        values = {"gpu": {"tools_tier": "custom",
                          "tools_custom": "read_file, run_python, bogus, read_file"}}
        f = modelcards_build._tools_tier_fields(
            values, "gpu", {"experts": 0}, self._q4_10b(), "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(f["tools_tier"], "custom")
        self.assertTrue(f["tools_tier_explicit"])
        self.assertEqual(f["tools_allowed"], ["read_file", "run_python"])

    def test_explicit_tier3_includes_new_tools(self):
        values = {"gpu": {"tools_tier": "tier3"}}
        f = modelcards_build._tools_tier_fields(
            values, "gpu", {"experts": 0}, self._q4_10b(), "Qwen-10B-Q4_K_M.gguf")
        self.assertEqual(set(f["tools_allowed"]),
                         set(tools.BY_NAME) - set(tools_catalog.META_TOOLS))

    def test_set_trust_persists_tier_and_custom_list(self):
        values = {"models": {"active": "base"}, "model": {"model": "m.gguf"}}
        with mock.patch.object(ctl, "parse_conf", return_value=values), \
             mock.patch.object(ctl, "all_roles", return_value=["base"]), \
             mock.patch.object(ctl, "backup_conf"), \
             mock.patch.object(ctl, "update_conf") as upd, \
             mock.patch.object(ctl, "trust_policy", return_value={}), \
             mock.patch.object(ctl, "log"):
            res = ctl.set_trust({"model": "base", "tools_tier": "custom",
                                 "tools_custom": ["run_python", "read_file", "bogus"]})
        self.assertTrue(res["ok"])
        self.assertEqual(upd.call_args[0][0],
                         {"gpu": {"tools_tier": "custom",
                                  "tools_custom": "read_file,run_python"}})


class ToolsTierUiStaticTest(unittest.TestCase):
    def test_console_has_tier_pills_and_custom_checklist(self):
        ui = (ROOT / "panel" / "ui.html").read_text(encoding="utf-8")
        trust = (ROOT / "panel" / "assets" / "ui" / "trust.js").read_text(encoding="utf-8")
        for needle in ('id="tierPills"', 'id="tierTools"', 'id="tierSave"',
                       "工具等级"):
            self.assertIn(needle, ui)
        self.assertIn("tools_custom", trust)
        self.assertIn("tools_tier", trust)
        self.assertIn("toolTiers", trust)
        self.assertNotIn("webEnabled", (ROOT / "panel" / "assets" / "ui" /
                                       "render-form.js").read_text(encoding="utf-8"))

    def test_ask_user_frontend_wiring(self):
        ar = (ROOT / "web" / "assets" / "chat" / "agent-render.js").read_text(encoding="utf-8")
        ui = (ROOT / "web" / "assets" / "chat" / "tools-ui.js").read_text(encoding="utf-8")
        self.assertIn('type === "tool.ask"', ar)
        self.assertIn("showAskQuestion", ar)
        self.assertIn("settleAskUser", ar)
        self.assertIn("window.showAskQuestion", ui)
        self.assertIn("window.settleAskUser", ui)


class NewHandlersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tools-v04-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_get_time_and_system_info(self):
        t = tools.run("get_time", {}, "read", str(self.tmp))
        self.assertTrue(t["ok"])
        self.assertIn("UTC", t["output"])
        self.assertIn("本地时间", t["output"])
        with mock.patch("core.tuning.hardware_snapshot", return_value={
            "gpu_name": "Test GPU", "vram_total_mb": 4096, "vram_free_mb": 3500,
            "ram_total_gb": 16, "ram_used_gb": 4, "disk_free_gb": 100,
        }):
            s = tools.run("system_info", {}, "read", str(self.tmp))
        self.assertTrue(s["ok"])
        self.assertIn("Test GPU", s["output"])
        self.assertIn("CPU", s["output"])
        self.assertNotIn(self.tmp.name, s["output"])

    def test_write_returns_lines_and_bytes_and_move_delete(self):
        w = tools.run("write_file", {"path": "a.txt", "content": "hello\nworld"},
                      "write", str(self.tmp))
        self.assertTrue(w["ok"])
        self.assertIn("2 行", w["output"])
        self.assertIn("11 字节", w["output"])
        m = tools.run("move_file", {"path": "a.txt", "destination": "sub/b.txt"},
                      "write", str(self.tmp))
        self.assertTrue(m["ok"])
        self.assertTrue((self.tmp / "sub/b.txt").is_file())
        self.assertFalse((self.tmp / "a.txt").exists())
        again = tools.run("move_file", {"path": "sub/b.txt", "destination": "sub/b.txt"},
                          "write", str(self.tmp))
        self.assertFalse(again["ok"])
        inside = tools.run("delete_file", {"path": "sub"}, "write", str(self.tmp))
        self.assertFalse(inside["ok"])
        self.assertIn("不是空的", inside["error"])
        d = tools.run("delete_file", {"path": "sub/b.txt"}, "write", str(self.tmp))
        self.assertTrue(d["ok"])
        d2 = tools.run("delete_file", {"path": "sub"}, "write", str(self.tmp))
        self.assertTrue(d2["ok"])
        self.assertFalse((self.tmp / "sub").exists())

    def test_move_and_delete_never_escape_workspace_even_full(self):
        outside = self.tmp.parent / (self.tmp.name + "-outside")
        outside.mkdir()
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        victim = outside / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        r = tools.run("delete_file", {"path": str(victim)}, "full", str(self.tmp))
        self.assertFalse(r["ok"])
        self.assertTrue(victim.exists())
        src = self.tmp / "src.txt"
        src.write_text("x", encoding="utf-8")
        r2 = tools.run("move_file", {"path": "src.txt", "destination": str(outside / "x.txt")},
                       "full", str(self.tmp))
        self.assertFalse(r2["ok"])
        self.assertTrue(src.exists())

    def test_run_python_does_not_use_shell_quotes(self):
        r = tools.run("run_python", {"code": "print(6 * 7)"}, "full", str(self.tmp))
        self.assertTrue(r["ok"], r)
        self.assertIn("42", r["output"])
        self.assertTrue(r["output"].startswith("exit=0"))


class HttpRequestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="http-v04-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_localhost_private_always_blocked_even_when_web_block_private_off(self):
        for url in ("http://127.0.0.1:8090/", "http://localhost/", "http://[::1]/",
                    "http://169.254.169.254/latest/meta-data/"):
            with mock.patch.dict(net.WEB, {"block_private": False, "use_system_proxy": True}):
                with self.assertRaises(net.SSRFBlocked, msg=url):
                    net.http_request(url, method="GET")

    def test_methods_json_body_and_format(self):
        captured = {}

        def fake(url, *, method="GET", headers=None, body=None, **kw):
            captured.update(url=url, method=method, headers=dict(headers or {}), body=body)
            return {"status": 201, "reason": "Created",
                    "headers": {"Content-Type": "application/json", "Retry-After": "3"},
                    "raw_bytes": 11, "truncated": False, "content_type": "application/json",
                    "text": '{"ok":true}'}

        with mock.patch.object(net, "http_request", side_effect=fake):
            r = tools.run("http_request", {
                "method": "post", "url": "https://api.example.com/x",
                "json": {"a": 1}, "headers": {"Authorization": "Bearer t"},
            }, "full", str(self.tmp))
        self.assertTrue(r["ok"], r)
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["body"], b'{"a":1}')
        self.assertEqual(captured["headers"]["Content-Type"], "application/json")
        self.assertIn("HTTP 201 Created", r["output"])
        self.assertIn("Retry-After: 3", r["output"])
        self.assertIn('{"ok":true}', r["output"])

        r2 = tools.run("http_request", {"method": "GET", "url": "https://api.example.com/x",
                                        "body": "x", "json": {"a": 1}}, "full", str(self.tmp))
        self.assertFalse(r2["ok"])
        self.assertIn("只能给一个", r2["error"])
        r3 = tools.run("http_request", {"method": "TRACE", "url": "https://api.example.com/x"},
                       "full", str(self.tmp))
        self.assertFalse(r3["ok"])

    def test_net_request_pins_public_ip_and_does_not_follow_redirects(self):
        seen = {}

        def fake_pin(method, url, host, port, addrs, timeout, headers, body, max_bytes):
            seen.update(url=url, host=host, port=port, addrs=list(addrs), method=method)
            return 302, "Found", {"Location": "https://other.example/next", "Content-Type": "text/plain"}, b"", False

        with mock.patch.object(net, "_resolve_checked", return_value=["93.184.216.34"]), \
             mock.patch.object(net, "_pinned_request", side_effect=fake_pin):
            out = net.http_request("https://api.example.test/items", method="POST",
                                   headers={"X-Method": "POST"}, body=b"{}")
        self.assertEqual(seen["addrs"], ["93.184.216.34"])
        self.assertEqual(out["status"], 302)
        self.assertEqual(out["headers"].get("Location"), "https://other.example/next")

    def test_bad_header_values_rejected(self):
        r = tools.run("http_request", {"method": "GET", "url": "https://api.example.com/",
                                       "headers": {"X-A": "bad\r\nB"}}, "full", str(self.tmp))
        self.assertFalse(r["ok"])


def _ask_view(**over):
    base = dict(conv="c1", perm="read", effective_perm="read", workspace="D:/ws",
                workspace_note="", role="base", alias="qwen", max_tokens=1024,
                tool_names=("ask_user",), all_tools=("ask_user",),
                tool_levels={"ask_user": "read"}, tool_limits={"ask_user": 3})
    base.update(over)
    return SessionView(**base)


class AskUserTest(unittest.TestCase):
    def tearDown(self):
        asks._TICKETS.clear()

    def test_options_validation_and_one_shot_answer(self):
        self.assertTrue(asks.validate_args({"question": "Q?"})[2] == "")
        self.assertTrue(asks.validate_args({"question": "Q?", "options": ["A"]})[2])
        self.assertTrue(asks.validate_args({"question": "Q?", "options": ["A", "A"]})[2])
        r = asks.request("c1", "选哪个？", ["A", "B"])
        self.assertTrue(r["ok"])
        self.assertTrue(asks.answer(r["ticket"], "B")["ok"])
        self.assertFalse(asks.answer(r["ticket"], "A")["ok"])
        self.assertEqual(asks.wait_answer(r["ticket"], timeout=1),
                         {"status": "answered", "answer": "B"})

    def test_cancel_and_timeout_are_explicit_outcomes(self):
        r = asks.request("c1", "Q?", [])
        self.assertTrue(asks.answer(r["ticket"], "", cancel=True)["ok"])
        self.assertEqual(asks.wait_answer(r["ticket"], timeout=1)["status"], "cancelled")
        r2 = asks.request("c1", "Q?", [])
        self.assertEqual(asks.wait_answer(r2["ticket"], timeout=0.01, step=0.005)["status"], "timeout")

    def test_executor_ask_pending_resume_and_over_limit(self):
        seen = []

        def requester(conv, question, options):
            seen.append((conv, question, options))
            return {"ok": True, "ticket": "t1", "expires_at": 9999999999}

        e = ex.Executor(_ask_view(), headless=False, interactive=True,
                        ask_requester=requester,
                        ask_waiter=lambda ticket, should_stop=None: {"status": "answered", "answer": "A"})
        pending = e.run("ask_user", {"question": "选哪个？", "options": ["A", "B"]})
        self.assertEqual(pending.pending.get("kind"), "ask")
        self.assertEqual(seen, [("c1", "选哪个？", ["A", "B"])])
        out = e.resume_ask(pending.pending)
        self.assertTrue(out.ok)
        self.assertEqual(out.output, "操作者回答：A")

        over = e.run("ask_user", {"question": "Q?"}, force_confirm="over")
        self.assertIsNone(over.pending)
        self.assertIn("提问次数已用完", over.output)
        noninteractive = ex.Executor(_ask_view(), headless=True, interactive=False).run(
            "ask_user", {"question": "Q?"})
        self.assertIsNone(noninteractive.pending)
        self.assertIn("没有交互界面", noninteractive.output)

    def test_executor_cancel_and_timeout_render_failure(self):
        e = ex.Executor(_ask_view(), headless=False, interactive=True,
                        ask_waiter=lambda ticket, should_stop=None: {"status": "cancelled"})
        p = e.run("ask_user", {"question": "Q?"})
        out = e.resume_ask(p.pending)
        self.assertFalse(out.ok)
        self.assertIn("操作者取消了回答", out.output)

    def test_loop_emits_tool_ask_and_resumes_with_answer(self):
        class Transport:
            def __init__(self):
                self.rounds = [
                    [StreamEnd(finish_reason="tool_calls", tool_calls=[{
                        "id": "c1", "type": "function",
                        "function": {"name": "ask_user",
                                     "arguments": '{"question":"选哪个？","options":["A","B"]}'},
                    }])],
                    [StreamEnd(finish_reason="stop")],
                ]

            def stream(self, payload, signal=None):
                for item in self.rounds.pop(0):
                    yield item

        view = _ask_view(perm="read", effective_perm="read")
        executor = ex.Executor(view, headless=False, interactive=True,
                               precheck=lambda *a, **k: {"needs_confirm": False})
        events = []
        for ev in run_turn(view=view, user_message={"role": "user", "content": "问一下"},
                           transport=Transport(), executor=executor, turn_id="t1"):
            events.append(ev)
            if ev.type == "tool.ask":
                self.assertTrue(ev.ticket)
                self.assertEqual(ev.options, ("A", "B"))
                self.assertTrue(asks.answer(ev.ticket, "B")["ok"])
        E.validate(events)
        types = [e.type for e in events]
        self.assertIn("tool.ask", types)
        result = next(e for e in events if e.type == "tool.result")
        self.assertTrue(result.ok)
        self.assertEqual(result.output, "操作者回答：B")
        self.assertEqual(types[-1], "turn.finished")

    def test_tool_ask_event_protocol(self):
        b = E.Builder()
        events = [b.started("t1", "c1", "qwen"), b.tool_call("c1", "ask_user", {"question": "Q?"})]
        with self.assertRaises(E.ProtocolError):
            b.tool_ask("c2", "Q?")          # 没有对应 tool.call
        events.append(b.tool_ask("c1", "Q?", ["A", "B"], ticket="t", expires_in=300))
        with self.assertRaises(E.ProtocolError):
            b.tool_ask("c1", "again")
        events.append(b.tool_result("c1", True, "操作者回答：A"))
        events.append(b.finished("t1", "stop", {"role": "assistant", "content": "ok"}))
        E.validate(events)
        self.assertEqual(E.encode(events[2])["type"], "tool.ask")
        self.assertEqual(E.encode(events[2])["options"], ["A", "B"])


if __name__ == "__main__":
    unittest.main()
