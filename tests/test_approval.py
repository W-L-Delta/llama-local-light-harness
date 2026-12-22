# -*- coding: utf-8 -*-
"""工具审批（v0.2.5）：服务端策略 + 一次性票据 + 会话授权 + 审计。

这些是安全回归测试：判定挪到后端之后，前端不能再靠一个 `confirm: true` 拿到执行权。
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import approval, shellguard  # noqa: E402


class ApprovalCase(unittest.TestCase):
    """每个用例独立的审批状态 / 审计 / 工作区。"""

    ask = "kind"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="approval-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.workspace = self.tmp / "ws"
        self.workspace.mkdir()
        patches = [
            mock.patch.object(approval, "STATE_FILE", self.tmp / "approval-state.json"),
            mock.patch.object(approval, "AUDIT_FILE", self.tmp / "approval.log"),
            mock.patch.object(approval, "_ask_mode", lambda role: self.ask),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self._reset()

    def _reset(self):
        approval._STATE = None
        approval._TICKETS.clear()

    def tearDown(self):
        self._reset()

    def check(self, name, args=None, level="read", conv="c1"):
        return approval.check(conv, name, args or {}, level, "", str(self.workspace))

    def ticket(self, name="write_file", args=None, level="write", conv="c1", allow=True,
               remember=False):
        args = args if args is not None else {"path": "a.txt", "content": "x"}
        req = approval.request(conv, name, args, level, "", str(self.workspace))
        self.assertTrue(req.get("ticket"), req)
        approval.decide(req["ticket"], allow, remember)
        return req["ticket"]

    def consume(self, ticket, conv="c1", name="write_file", args=None,
                level="write", role="", workspace=None):
        args = args if args is not None else {"path": "a.txt", "content": "x"}
        return approval.consume(ticket, conv, name, args, level, role,
                                str(self.workspace) if workspace is None else workspace)

    def audit_events(self):
        path = self.tmp / "approval.log"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class PolicyTest(ApprovalCase):
    def test_read_tools_never_ask(self):
        for name in ("list_dir", "read_file", "glob", "grep", "web_search", "web_fetch"):
            self.assertFalse(self.check(name)["needs_confirm"], name)

    def test_write_asks_first_time_only(self):
        self.ask = "kind"
        first = self.check("write_file")
        self.assertTrue(first["needs_confirm"])
        self.assertEqual(first["kind"], "write")
        self.assertEqual(first["risk"], "mid")

        ticket = self.ticket("write_file")
        self.assertEqual(self.consume(ticket, "c1", "write_file",
                                          {"path": "a.txt", "content": "x"}), "")
        # 允许一次之后，同一类不再问
        self.assertFalse(self.check("write_file")["needs_confirm"])

    def test_high_risk_write_outside_workspace_asks(self):
        self.ask = "risk"
        self.assertFalse(self.check("write_file", {"path": "inside.txt"})["needs_confirm"])
        outside = str(self.tmp / "outside.txt")
        verdict = self.check("write_file", {"path": outside})
        self.assertEqual(verdict["risk"], "high")
        self.assertTrue(verdict["needs_confirm"])

    def test_always_mode_asks_every_time(self):
        self.ask = "always"
        self.assertTrue(self.check("write_file")["needs_confirm"])
        self.assertTrue(self.check("write_file")["needs_confirm"])

    def test_never_mode_asks_nothing(self):
        """C 方案：never 是真的不弹窗，连 shell / delete 也不问（越界除外）。

        下面两条原本断言"仍要强制确认一次"，是审计 P0-1 的补丁；
        明确选择 C 之后反转——代价由控制台的二次确认告知。
        """
        self.ask = "never"
        self.assertFalse(self.check("write_file", level="write")["needs_confirm"])
        self.assertFalse(
            self.check("run_command", {"command": "echo hi"}, level="full")["needs_confirm"])
        self.assertFalse(
            self.check("delete_file", {"path": "a.txt"}, level="write")["needs_confirm"])

    def test_never_mode_forces_write_outside_workspace(self):
        """full + never 下越界写必须确认：原来是静默放行的（无提示覆盖任意文件）。"""
        self.ask = "never"
        outside = {"path": str(self.tmp / "outside.txt"), "content": "x"}
        verdict = self.check("write_file", outside, level="full")
        self.assertTrue(verdict["outside"])
        self.assertTrue(verdict["needs_confirm"])
        self.assertIn("工作区", verdict["reason"])

    def test_never_mode_allows_read_outside_workspace(self):
        """只读越界不弹：full 本来就是给「读工作区外」用的，别把读取也拦了。"""
        self.ask = "never"
        verdict = self.check("read_file", {"path": str(self.tmp / "outside.txt")}, level="full")
        self.assertFalse(verdict["needs_confirm"])

    def test_grant_does_not_cover_outside_write(self):
        """「始终允许」按工具名记，不能替越界写背书（P0-1 的补充）。"""
        self.ask = "always"
        approval.grant("c1", "write_file")
        self.assertFalse(self.check("write_file", {"path": "inside.txt"}, level="write")["needs_confirm"])
        verdict = self.check("write_file", {"path": str(self.tmp / "outside.txt")}, level="full")
        self.assertTrue(verdict["needs_confirm"])

    def test_kind_mode_outside_write_asks_every_time(self):
        """越界写每次都问：不能被「同类只问一次」记住（目标文件每次都不一样）。"""
        self.ask = "kind"
        args = {"path": str(self.tmp / "outside.txt"), "content": "x"}
        self.assertTrue(self.check("write_file", args, level="full")["needs_confirm"])
        ticket = self.ticket("write_file", args, level="full")
        self.assertEqual(self.consume(ticket, "c1", "write_file", args, level="full"), "")
        self.assertTrue(self.check("write_file", args, level="full")["needs_confirm"])

    def test_grant_skips_approval(self):
        self.ask = "always"
        self.assertTrue(self.check("run_command", {"command": "echo hi"}, level="full")["needs_confirm"])
        approval.grant("c1", "run_command")
        self.assertFalse(self.check("run_command", {"command": "echo hi"}, level="full")["needs_confirm"])

    def test_revoke_restores_asking(self):
        self.ask = "always"
        approval.grant("c1", "write_file")
        self.assertFalse(self.check("write_file")["needs_confirm"])
        approval.revoke("c1", "write_file")
        self.assertTrue(self.check("write_file")["needs_confirm"])

    def test_unknown_tool_never_asks(self):
        self.assertFalse(self.check("no_such_tool")["needs_confirm"])

    def test_grant_persists_across_reload(self):
        approval.grant("c1", "write_file")
        approval._STATE = None          # 模拟进程重启
        self.assertFalse(self.check("write_file")["needs_confirm"])
        data = json.loads((self.tmp / "approval-state.json").read_text(encoding="utf-8"))
        self.assertIn("write_file", data["convs"]["c1"]["grants"])


class AskedAccountingTest(ApprovalCase):
    """SEC-01 回归：asked 只属于 kind 模式，risk/always 每次都要重新问。

    旧版 decide() 只要 remember=False 就把 ask_key 写进 asked，check() 又在风险
    判断之前命中 asked —— 结果是「宽松（只问高危）」模式下批准过一次越界写，
    之后同类高危操作全部静默放行。这里锁死修正后的语义。
    """

    def _outside_args(self):
        return {"path": str(self.tmp / "outside.txt"), "content": "x"}

    def test_risk_mode_second_high_risk_still_asks(self):
        self.ask = "risk"
        args = self._outside_args()
        first = self.check("write_file", args)
        self.assertTrue(first["needs_confirm"], first)
        self.assertEqual(first["ask"], "risk")

        req = approval.request("c1", "write_file", args, "write", "", str(self.workspace))
        self.assertEqual(req["ask"], "risk", "票据必须记录发起时的询问模式")
        self.assertTrue(approval.decide(req["ticket"], True, False)["ok"])
        # remember=False：不许记 asked，也不许 grant
        self.assertEqual(approval.snapshot("c1")["asked"], [])
        self.assertEqual(approval.snapshot("c1")["grants"], [])

        second = self.check("write_file", args)
        self.assertTrue(second["needs_confirm"], "risk 模式第二次高危仍必须弹窗")
        # 第二次票还能正常签发/核销（策略回退成需要问人，而不是拒绝执行）
        req2 = approval.request("c1", "write_file", args, "write", "", str(self.workspace))
        self.assertTrue(req2.get("ticket"))
        self.assertTrue(approval.decide(req2["ticket"], True, False)["ok"])
        self.assertEqual(
            approval.consume(req2["ticket"], "c1", "write_file", args, "write", "",
                             str(self.workspace)), "")

    def test_always_mode_never_writes_asked(self):
        self.ask = "always"
        req = approval.request("c1", "write_file", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        self.assertEqual(req["ask"], "always")
        approval.decide(req["ticket"], True, False)
        self.assertEqual(approval.snapshot("c1")["asked"], [])
        self.assertTrue(self.check("write_file")["needs_confirm"], "always 模式每次都问")

    def test_kind_mode_writes_asked_once(self):
        self.ask = "kind"
        req = approval.request("c1", "write_file", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        self.assertEqual(req["ask"], "kind")
        approval.decide(req["ticket"], True, False)
        self.assertEqual(approval.snapshot("c1")["asked"], ["write"])
        self.assertFalse(self.check("write_file")["needs_confirm"])

    def test_explicit_remember_grants_without_asked(self):
        """显式勾选「始终允许」才 grant；grant 与 asked 是两条独立记录。"""
        self.ask = "always"
        req = approval.request("c1", "write_file", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        approval.decide(req["ticket"], True, True)
        snap = approval.snapshot("c1")
        self.assertEqual(snap["grants"], ["write_file"])
        self.assertEqual(snap["asked"], [])
        self.assertFalse(self.check("write_file")["needs_confirm"])

    def test_denied_ticket_does_not_account(self):
        self.ask = "kind"
        req = approval.request("c1", "write_file", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        approval.decide(req["ticket"], False, False)
        snap = approval.snapshot("c1")
        self.assertEqual(snap["asked"], [])
        self.assertEqual(snap["grants"], [])
        self.assertTrue(self.check("write_file")["needs_confirm"])

    def test_stale_asked_from_old_version_does_not_silence_risk(self):
        """旧版状态文件里可能残留 risk 模式的 asked，升级后不能继续放行高危。"""
        self.ask = "risk"
        approval._conv_rec("c1", create=True)["asked"].append("write!")
        self.assertTrue(self.check("write_file", self._outside_args())["needs_confirm"])


class ShellRiskLabelTest(ApprovalCase):
    """2026-12-19 审计 #4：审批弹窗的高危命令风险标签不能空。"""

    def test_check_shell_carries_risk_reasons(self):
        for command, label in (("rm -rf /", "递归删除根目录"),
                               ("mkfs.ext4 /dev/sda1", "格式化文件系统")):
            self.ask = "always"
            verdict = self.check("run_command", {"command": command}, level="full")
            self.assertEqual(verdict.get("risks"), shellguard.risk_reasons(command))
            self.assertIn(label, verdict.get("risks") or [])

    def test_request_keeps_risks_for_tool_approval_event(self):
        self.ask = "always"
        command = "rm -rf /"
        req = approval.request("c1", "run_command", {"command": command}, "full", "", str(self.workspace))
        self.assertTrue(req.get("ticket"), req)
        self.assertEqual(req.get("risks"), shellguard.risk_reasons(command))

    def test_safe_shell_and_other_tools_have_empty_risks(self):
        self.ask = "always"
        self.assertEqual(self.check("run_command", {"command": "echo hi"}, level="full")["risks"], [])
        self.assertEqual(self.check("write_file", {"path": "a.txt"}, level="write")["risks"], [])

    def test_run_python_risks_scan_code(self):
        """SEC-04：run_python 的高危标签来自 code（以前只看 command → 恒空）。"""
        self.ask = "always"
        code = "import os\nos.system('shutdown -s -t 0')\n"
        verdict = self.check("run_python", {"code": code}, level="full")
        self.assertEqual(verdict.get("kind"), "exec")
        self.assertEqual(verdict.get("risks"), shellguard.risk_reasons(code))
        self.assertIn("关机 / 重启", verdict.get("risks") or [])
        req = approval.request("c1", "run_python", {"code": code}, "full", "", str(self.workspace))
        self.assertTrue(req.get("ticket"), req)
        self.assertIn("关机 / 重启", req.get("risks") or [])
        safe = self.check("run_python", {"code": "print('ok')"}, level="full")
        self.assertEqual(safe.get("risks"), [])


class PathQuoteBypassTest(ApprovalCase):
    """2026-12-19 审计 #1：引号包裹的工作区外路径不能绕过越界确认。"""

    def test_quoted_outside_path_always_requires_confirmation(self):
        victim = self.tmp / "victim.txt"
        victim.write_text("secret", encoding="utf-8")
        quoted = [f'  "{victim}"  ', f'"../victim.txt"']  # 绝对 + 相对穿越
        for ask in ("never", "kind", "risk", "always"):
            self.ask = ask
            for raw in quoted:
                verdict = self.check("write_file", {"path": raw, "content": "x"}, level="full")
                self.assertTrue(verdict.get("outside"), (ask, raw, verdict))
                self.assertTrue(verdict.get("needs_confirm"), (ask, raw, verdict))
                self.assertTrue(verdict.get("outside_paths"), (ask, raw, verdict))
                self.assertEqual(Path(verdict["outside_paths"][0]).resolve(), victim.resolve(),
                                 (ask, raw, verdict))

    def test_quoted_outside_request_carries_paths_in_ticket(self):
        self.ask = "never"
        victim = self.tmp / "victim.txt"
        req = approval.request("c1", "write_file", {"path": f'"{victim}"', "content": "x"},
                               "full", "", str(self.workspace))
        self.assertTrue(req.get("ticket"), req)
        self.assertTrue(req.get("outside"), req)
        self.assertEqual(Path(req["outside_paths"][0]).resolve(), victim.resolve())


class TicketTest(ApprovalCase):
    def test_allow_then_consume_once(self):
        ticket = self.ticket()
        self.assertEqual(self.consume(ticket, "c1", "write_file",
                                          {"path": "a.txt", "content": "x"}), "")
        self.assertIn("没有有效", self.consume(ticket, "c1", "write_file",
                                                  {"path": "a.txt", "content": "x"}),
                      "票据只能核销一次")

    def test_denied_ticket_cannot_execute(self):
        ticket = self.ticket(allow=False)
        self.assertIn("没有批准", self.consume(ticket, "c1", "write_file",
                                                  {"path": "a.txt", "content": "x"}))

    def test_args_changed_after_approval_is_refused(self):
        ticket = self.ticket(args={"path": "a.txt", "content": "x"})
        self.assertIn("参数被改过",
                      self.consume(ticket, "c1", "write_file",
                                       {"path": "b.txt", "content": "rm -rf /"}))

    def test_ticket_is_bound_to_conv_and_tool(self):
        ticket = self.ticket()
        self.assertIn("别的会话", self.consume(ticket, "c2", "write_file",
                                                  {"path": "a.txt", "content": "x"}))
        self.assertIn("别的工具", self.consume(ticket, "c1", "edit_file",
                                                  {"path": "a.txt", "content": "x"}))

    def test_expired_ticket_is_refused(self):
        ticket = self.ticket()
        approval._TICKETS[ticket]["expires"] = time.time() - 1
        self.assertIn("过期", self.consume(ticket, "c1", "write_file",
                                              {"path": "a.txt", "content": "x"}))
        self.assertNotIn(ticket, approval._TICKETS)

    def test_workspace_change_after_approval_is_refused(self):
        ticket = self.ticket()
        other = self.tmp / "other"
        other.mkdir()
        self.assertIn("工作区", self.consume(ticket, workspace=str(other)))

    def test_level_change_after_approval_is_refused(self):
        ticket = self.ticket(level="write")
        self.assertIn("权限级别", self.consume(ticket, level="full"))

    def test_role_change_after_approval_is_refused(self):
        req = approval.request("c1", "write_file", {"path": "a.txt"}, "write", "base",
                               str(self.workspace))
        approval.decide(req["ticket"], True)
        self.assertIn("模型卡", self.consume(req["ticket"], role="other"))

    def test_workspace_spelling_is_normalized(self):
        ticket = self.ticket()
        # 末尾斜杠/大小写不算「换了目录」，不能误伤正常审批
        self.assertEqual(self.consume(ticket, workspace=str(self.workspace) + "/"), "")

    def test_decide_twice_is_refused(self):
        req = approval.request("c1", "write_file", {"path": "a.txt"}, "write", "",
                               str(self.workspace))
        self.assertTrue(approval.decide(req["ticket"], True)["ok"])
        second = approval.decide(req["ticket"], True)
        self.assertFalse(second["ok"])

    def test_not_needed_tool_gives_no_ticket(self):
        req = approval.request("c1", "read_file", {"path": "x"}, "read", "", str(self.workspace))
        self.assertFalse(req.get("needs_confirm"))
        self.assertNotIn("ticket", req)

    def test_request_needs_valid_conv(self):
        req = approval.request("", "write_file", {"path": "a.txt"}, "write", "",
                               str(self.workspace))
        self.assertIn("error", req)
        self.assertNotIn("ticket", req)

    def test_audit_records_the_whole_story(self):
        ticket = self.ticket()
        self.consume(ticket, "c1", "write_file", {"path": "a.txt", "content": "x"})
        events = [e["event"] for e in self.audit_events()]
        self.assertEqual(events, ["asked", "decided", "consumed"])

    def test_refusal_is_audited(self):
        approval.refuse("c1", "run_command", "no ticket")
        events = self.audit_events()
        self.assertEqual(events[0]["event"], "refused")


class ForceTicketTest(ApprovalCase):
    """超限强制审批（force=True）的票：跳过 check 的 needs_confirm 直接签票，且不写 asked。

    旧 bug：executor.force_confirm 调 approval.request()，request 又重跑 check()，
    在 never / read 类 / kind 已 asked 时 check 说"不用问" → 拿不到票 → 页面显示
    「无法申请审批票据」，而不是弹窗。
    """

    def _req(self, name="write_file", args=None, level="write", force_reason="", **kw):
        args = args if args is not None else {"path": "a.txt", "content": "x"}
        return approval.request("c1", name, args, level, "", str(self.workspace),
                                force=True, force_reason=force_reason, **kw)

    def test_never_write_force_gets_ticket(self):
        self.ask = "never"
        args = {"path": "a.txt", "content": "x"}
        self.assertFalse(self.check("write_file", args, level="write")["needs_confirm"])
        req = self._req("write_file", args, "write", "本轮 write 已调用 2 次（上限 1），继续执行需要你确认")
        self.assertTrue(req["needs_confirm"])
        self.assertTrue(req["forced"])
        self.assertTrue(req.get("ticket"), req)
        self.assertEqual(req["ask"], "force")
        self.assertIn("上限 1", req["reason"], "force 原因应透传，而不是 check 的'从不询问'")
        self.assertTrue(approval.decide(req["ticket"], True, False)["ok"])
        self.assertEqual(approval.snapshot("c1")["asked"], [], "force 票不得写 asked")
        self.assertEqual(
            approval.consume(req["ticket"], "c1", "write_file", args, "write", "", str(self.workspace)), "")
        events = self.audit_events()
        self.assertEqual([e["event"] for e in events], ["asked", "decided", "consumed"])
        self.assertTrue(events[0]["forced"])
        self.assertTrue(events[1]["forced"])
        self.assertNotIn("asked", approval.snapshot("c1")["asked"])

    def test_read_force_gets_ticket_even_though_read_never_asks(self):
        """read 类工具在 check 里永远 needs_confirm=False；超限时仍要能签票。"""
        self.ask = "kind"
        req = self._req("read_file", {"path": "a.txt"}, "read", "本轮 read 每调用一次都需要确认（上限 0）")
        self.assertTrue(req["needs_confirm"])
        self.assertTrue(req.get("ticket"), req)
        self.assertEqual(req["ask"], "force")
        self.assertTrue(approval.decide(req["ticket"], True, False)["ok"])
        self.assertEqual(approval.snapshot("c1")["asked"], [], "read force 不得把 read 记进 asked")
        self.assertEqual(
            approval.consume(req["ticket"], "c1", "read_file", {"path": "a.txt"}, "read", "",
                             str(self.workspace)), "")

    def test_kind_mode_after_asked_still_gets_force_ticket_and_keeps_asked(self):
        self.ask = "kind"
        args = {"path": "a.txt", "content": "x"}
        # 正常第一次：kind 首问 → 批准后写 asked=["write"]
        normal = approval.request("c1", "write_file", args, "write", "", str(self.workspace))
        self.assertEqual(normal["ask"], "kind")
        self.assertTrue(approval.decide(normal["ticket"], True, False)["ok"])
        self.assertEqual(approval.snapshot("c1")["asked"], ["write"])
        # 之后超限：check 会因为 asked 说不需要问，但 force 票仍要签出来
        self.assertFalse(self.check("write_file", args, level="write")["needs_confirm"])
        forced = self._req("write_file", args, "write", "本轮 write 已调用 2 次（上限 1），继续执行需要你确认")
        self.assertTrue(forced.get("ticket"), forced)
        self.assertTrue(approval.decide(forced["ticket"], True, False)["ok"])
        self.assertEqual(approval.snapshot("c1")["asked"], ["write"], "force 票不改变已有 asked")
        # 用 read（不在 asked 里）做 force：仍不能新增 asked 项
        read_forced = self._req("read_file", {"path": "a.txt"}, "read")
        self.assertTrue(approval.decide(read_forced["ticket"], True, False)["ok"])
        self.assertEqual(approval.snapshot("c1")["asked"], ["write"])

    def test_force_ticket_is_still_bound_one_time_and_expires(self):
        self.ask = "never"
        args = {"path": "a.txt", "content": "x"}
        req = self._req("write_file", args, "write")
        self.assertTrue(approval.decide(req["ticket"], True, False)["ok"])
        # 参数改过 → 拒绝（票据不核销，后面原参数仍可用）
        self.assertIn("参数被改过",
                      approval.consume(req["ticket"], "c1", "write_file",
                                       {"path": "b.txt", "content": "y"},
                                       "write", "", str(self.workspace)))
        self.assertIn("别的工作区",
                      approval.consume(req["ticket"], "c1", "write_file", args, "write", "",
                                       str(self.tmp / "other")))
        self.assertEqual(
            approval.consume(req["ticket"], "c1", "write_file", args, "write", "", str(self.workspace)), "")
        self.assertIn("没有有效",
                      approval.consume(req["ticket"], "c1", "write_file", args, "write", "",
                                       str(self.workspace)),
                      "force 票同样只能核销一次")
        # TTL：过期票拒绝
        exp = self._req("write_file", args, "write")
        self.assertTrue(approval.decide(exp["ticket"], True, False)["ok"])
        approval._TICKETS[exp["ticket"]]["expires"] = time.time() - 1
        self.assertIn("过期",
                      approval.consume(exp["ticket"], "c1", "write_file", args, "write", "",
                                       str(self.workspace)))

    def test_force_capacity_still_refuses(self):
        self.ask = "never"
        tickets = []
        for i in range(approval.MAX_TICKETS):
            req = self._req("write_file", {"path": f"f{i}.txt"}, "write")
            self.assertTrue(req.get("ticket"), req)
            tickets.append(req["ticket"])
        full = self._req("write_file", {"path": "x.txt"}, "write")
        self.assertTrue(full.get("capacity"))
        self.assertFalse(full.get("ticket"))
        self.assertTrue(approval.decide(tickets[0], True, False)["ok"], "旧票不能因容量拒绝被丢")

    def test_force_remember_grants_but_never_writes_asked(self):
        """force 票勾「始终允许」= 明示 grant；仍不写 asked。"""
        self.ask = "always"
        req = self._req("write_file", {"path": "a.txt", "content": "x"}, "write")
        self.assertTrue(approval.decide(req["ticket"], True, True)["ok"])
        snap = approval.snapshot("c1")
        self.assertEqual(snap["grants"], ["write_file"])
        self.assertEqual(snap["asked"], [])

    def test_non_force_semantics_unchanged(self):
        """非 force：never 下不签票；kind 首问/已 asked 行为保持；read 不签票。"""
        self.ask = "never"
        self.assertNotIn("ticket", approval.request(
            "c1", "write_file", {"path": "a.txt"}, "write", "", str(self.workspace)))
        self.assertNotIn("ticket", approval.request(
            "c1", "read_file", {"path": "a.txt"}, "read", "", str(self.workspace)))
        self.ask = "kind"
        first = approval.request("c1", "write_file", {"path": "a.txt"}, "write", "",
                                 str(self.workspace))
        self.assertTrue(first.get("ticket"))
        self.assertEqual(first["ask"], "kind")
        self.assertTrue(approval.decide(first["ticket"], True, False)["ok"])
        self.assertFalse(approval.request(
            "c1", "write_file", {"path": "a.txt"}, "write", "", str(self.workspace))["needs_confirm"])
        self.assertNotIn("ticket", approval.request(
            "c1", "write_file", {"path": "a.txt"}, "write", "", str(self.workspace)))


class TicketCapacityTest(ApprovalCase):
    """票据满了要明确拒绝，且不能丢旧票（审计 S2）。"""

    def test_capacity_refuses_new_but_keeps_old(self):
        self.ask = "always"
        tickets = []
        for i in range(approval.MAX_TICKETS):
            req = approval.request("c1", "write_file", {"path": f"f{i}.txt"}, "write", "",
                                   str(self.workspace))
            self.assertTrue(req.get("ticket"), req)
            tickets.append(req["ticket"])
        full = approval.request("c1", "write_file", {"path": "x.txt"}, "write", "",
                                str(self.workspace))
        self.assertTrue(full.get("capacity"))
        self.assertFalse(full.get("ticket"))
        self.assertTrue(full.get("error"))
        # 旧票仍然有效：旧实现「超量丢最旧」会让操作者手上的票突然失效
        self.assertTrue(approval.decide(tickets[0], True)["ok"])
        # 审计记了容量拒绝
        self.assertIn("capacity", [e["event"] for e in self.audit_events()])


if __name__ == "__main__":
    unittest.main()
