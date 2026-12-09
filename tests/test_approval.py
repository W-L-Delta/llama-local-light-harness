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

from core import approval  # noqa: E402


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

    def ticket(self, name="write", args=None, level="write", conv="c1", allow=True,
               remember=False):
        args = args if args is not None else {"path": "a.txt", "content": "x"}
        req = approval.request(conv, name, args, level, "", str(self.workspace))
        self.assertTrue(req.get("ticket"), req)
        approval.decide(req["ticket"], allow, remember)
        return req["ticket"]

    def consume(self, ticket, conv="c1", name="write", args=None,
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
        for name in ("list", "read", "glob", "grep", "web_search", "web_fetch"):
            self.assertFalse(self.check(name)["needs_confirm"], name)

    def test_write_asks_first_time_only(self):
        self.ask = "kind"
        first = self.check("write")
        self.assertTrue(first["needs_confirm"])
        self.assertEqual(first["kind"], "write")
        self.assertEqual(first["risk"], "mid")

        ticket = self.ticket("write")
        self.assertEqual(self.consume(ticket, "c1", "write",
                                          {"path": "a.txt", "content": "x"}), "")
        # 允许一次之后，同一类不再问
        self.assertFalse(self.check("write")["needs_confirm"])

    def test_high_risk_write_outside_workspace_asks(self):
        self.ask = "risk"
        self.assertFalse(self.check("write", {"path": "inside.txt"})["needs_confirm"])
        outside = str(self.tmp / "outside.txt")
        verdict = self.check("write", {"path": outside})
        self.assertEqual(verdict["risk"], "high")
        self.assertTrue(verdict["needs_confirm"])

    def test_always_mode_asks_every_time(self):
        self.ask = "always"
        self.assertTrue(self.check("write")["needs_confirm"])
        self.assertTrue(self.check("write")["needs_confirm"])

    def test_never_mode_skips_but_shell_full_is_forced(self):
        self.ask = "never"
        # 工作区内的写仍是 mid：用户明确选了「从不询问」，日常写不该天天弹
        self.assertFalse(self.check("write", level="write")["needs_confirm"])
        forced = self.check("shell", {"command": "echo hi"}, level="full")
        self.assertTrue(forced["needs_confirm"])
        self.assertIn("强制", forced["reason"])

    def test_never_mode_still_forces_delete(self):
        """删除属于 README 定义的三类高危之一：never 下也要确认一次（审计 P0-1）。"""
        self.ask = "never"
        verdict = self.check("delete", {"path": "a.txt"}, level="write")
        self.assertEqual(verdict["risk"], "high")
        self.assertTrue(verdict["needs_confirm"])
        self.assertIn("高危", verdict["reason"])

    def test_never_mode_forces_write_outside_workspace(self):
        """full + never 下越界写必须确认：原来是静默放行的（无提示覆盖任意文件）。"""
        self.ask = "never"
        outside = {"path": str(self.tmp / "outside.txt"), "content": "x"}
        verdict = self.check("write", outside, level="full")
        self.assertTrue(verdict["outside"])
        self.assertTrue(verdict["needs_confirm"])
        self.assertIn("工作区", verdict["reason"])

    def test_never_mode_allows_read_outside_workspace(self):
        """只读越界不弹：full 本来就是给「读工作区外」用的，别把读取也拦了。"""
        self.ask = "never"
        verdict = self.check("read", {"path": str(self.tmp / "outside.txt")}, level="full")
        self.assertFalse(verdict["needs_confirm"])

    def test_grant_does_not_cover_outside_write(self):
        """「始终允许」按工具名记，不能替越界写背书（P0-1 的补充）。"""
        self.ask = "always"
        approval.grant("c1", "write")
        self.assertFalse(self.check("write", {"path": "inside.txt"}, level="write")["needs_confirm"])
        verdict = self.check("write", {"path": str(self.tmp / "outside.txt")}, level="full")
        self.assertTrue(verdict["needs_confirm"])

    def test_kind_mode_outside_write_asks_every_time(self):
        """越界写每次都问：不能被「同类只问一次」记住（目标文件每次都不一样）。"""
        self.ask = "kind"
        args = {"path": str(self.tmp / "outside.txt"), "content": "x"}
        self.assertTrue(self.check("write", args, level="full")["needs_confirm"])
        ticket = self.ticket("write", args, level="full")
        self.assertEqual(self.consume(ticket, "c1", "write", args, level="full"), "")
        self.assertTrue(self.check("write", args, level="full")["needs_confirm"])

    def test_grant_skips_approval(self):
        self.ask = "always"
        self.assertTrue(self.check("shell", {"command": "echo hi"}, level="full")["needs_confirm"])
        approval.grant("c1", "shell")
        self.assertFalse(self.check("shell", {"command": "echo hi"}, level="full")["needs_confirm"])

    def test_revoke_restores_asking(self):
        self.ask = "always"
        approval.grant("c1", "write")
        self.assertFalse(self.check("write")["needs_confirm"])
        approval.revoke("c1", "write")
        self.assertTrue(self.check("write")["needs_confirm"])

    def test_unknown_tool_never_asks(self):
        self.assertFalse(self.check("no_such_tool")["needs_confirm"])

    def test_grant_persists_across_reload(self):
        approval.grant("c1", "write")
        approval._STATE = None          # 模拟进程重启
        self.assertFalse(self.check("write")["needs_confirm"])
        data = json.loads((self.tmp / "approval-state.json").read_text(encoding="utf-8"))
        self.assertIn("write", data["convs"]["c1"]["grants"])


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
        first = self.check("write", args)
        self.assertTrue(first["needs_confirm"], first)
        self.assertEqual(first["ask"], "risk")

        req = approval.request("c1", "write", args, "write", "", str(self.workspace))
        self.assertEqual(req["ask"], "risk", "票据必须记录发起时的询问模式")
        self.assertTrue(approval.decide(req["ticket"], True, False)["ok"])
        # remember=False：不许记 asked，也不许 grant
        self.assertEqual(approval.snapshot("c1")["asked"], [])
        self.assertEqual(approval.snapshot("c1")["grants"], [])

        second = self.check("write", args)
        self.assertTrue(second["needs_confirm"], "risk 模式第二次高危仍必须弹窗")
        # 第二次票还能正常签发/核销（策略回退成需要问人，而不是拒绝执行）
        req2 = approval.request("c1", "write", args, "write", "", str(self.workspace))
        self.assertTrue(req2.get("ticket"))
        self.assertTrue(approval.decide(req2["ticket"], True, False)["ok"])
        self.assertEqual(
            approval.consume(req2["ticket"], "c1", "write", args, "write", "",
                             str(self.workspace)), "")

    def test_always_mode_never_writes_asked(self):
        self.ask = "always"
        req = approval.request("c1", "write", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        self.assertEqual(req["ask"], "always")
        approval.decide(req["ticket"], True, False)
        self.assertEqual(approval.snapshot("c1")["asked"], [])
        self.assertTrue(self.check("write")["needs_confirm"], "always 模式每次都问")

    def test_kind_mode_writes_asked_once(self):
        self.ask = "kind"
        req = approval.request("c1", "write", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        self.assertEqual(req["ask"], "kind")
        approval.decide(req["ticket"], True, False)
        self.assertEqual(approval.snapshot("c1")["asked"], ["write"])
        self.assertFalse(self.check("write")["needs_confirm"])

    def test_explicit_remember_grants_without_asked(self):
        """显式勾选「始终允许」才 grant；grant 与 asked 是两条独立记录。"""
        self.ask = "always"
        req = approval.request("c1", "write", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        approval.decide(req["ticket"], True, True)
        snap = approval.snapshot("c1")
        self.assertEqual(snap["grants"], ["write"])
        self.assertEqual(snap["asked"], [])
        self.assertFalse(self.check("write")["needs_confirm"])

    def test_denied_ticket_does_not_account(self):
        self.ask = "kind"
        req = approval.request("c1", "write", {"path": "a.txt", "content": "x"},
                               "write", "", str(self.workspace))
        approval.decide(req["ticket"], False, False)
        snap = approval.snapshot("c1")
        self.assertEqual(snap["asked"], [])
        self.assertEqual(snap["grants"], [])
        self.assertTrue(self.check("write")["needs_confirm"])

    def test_stale_asked_from_old_version_does_not_silence_risk(self):
        """旧版状态文件里可能残留 risk 模式的 asked，升级后不能继续放行高危。"""
        self.ask = "risk"
        approval._conv_rec("c1", create=True)["asked"].append("write!")
        self.assertTrue(self.check("write", self._outside_args())["needs_confirm"])


class TicketTest(ApprovalCase):
    def test_allow_then_consume_once(self):
        ticket = self.ticket()
        self.assertEqual(self.consume(ticket, "c1", "write",
                                          {"path": "a.txt", "content": "x"}), "")
        self.assertIn("没有有效", self.consume(ticket, "c1", "write",
                                                  {"path": "a.txt", "content": "x"}),
                      "票据只能核销一次")

    def test_denied_ticket_cannot_execute(self):
        ticket = self.ticket(allow=False)
        self.assertIn("没有批准", self.consume(ticket, "c1", "write",
                                                  {"path": "a.txt", "content": "x"}))

    def test_args_changed_after_approval_is_refused(self):
        ticket = self.ticket(args={"path": "a.txt", "content": "x"})
        self.assertIn("参数被改过",
                      self.consume(ticket, "c1", "write",
                                       {"path": "b.txt", "content": "rm -rf /"}))

    def test_ticket_is_bound_to_conv_and_tool(self):
        ticket = self.ticket()
        self.assertIn("别的会话", self.consume(ticket, "c2", "write",
                                                  {"path": "a.txt", "content": "x"}))
        self.assertIn("别的工具", self.consume(ticket, "c1", "edit",
                                                  {"path": "a.txt", "content": "x"}))

    def test_expired_ticket_is_refused(self):
        ticket = self.ticket()
        approval._TICKETS[ticket]["expires"] = time.time() - 1
        self.assertIn("过期", self.consume(ticket, "c1", "write",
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
        req = approval.request("c1", "write", {"path": "a.txt"}, "write", "base",
                               str(self.workspace))
        approval.decide(req["ticket"], True)
        self.assertIn("模型卡", self.consume(req["ticket"], role="other"))

    def test_workspace_spelling_is_normalized(self):
        ticket = self.ticket()
        # 末尾斜杠/大小写不算「换了目录」，不能误伤正常审批
        self.assertEqual(self.consume(ticket, workspace=str(self.workspace) + "/"), "")

    def test_decide_twice_is_refused(self):
        req = approval.request("c1", "write", {"path": "a.txt"}, "write", "",
                               str(self.workspace))
        self.assertTrue(approval.decide(req["ticket"], True)["ok"])
        second = approval.decide(req["ticket"], True)
        self.assertFalse(second["ok"])

    def test_not_needed_tool_gives_no_ticket(self):
        req = approval.request("c1", "read", {"path": "x"}, "read", "", str(self.workspace))
        self.assertFalse(req.get("needs_confirm"))
        self.assertNotIn("ticket", req)

    def test_request_needs_valid_conv(self):
        req = approval.request("", "write", {"path": "a.txt"}, "write", "",
                               str(self.workspace))
        self.assertIn("error", req)
        self.assertNotIn("ticket", req)

    def test_audit_records_the_whole_story(self):
        ticket = self.ticket()
        self.consume(ticket, "c1", "write", {"path": "a.txt", "content": "x"})
        events = [e["event"] for e in self.audit_events()]
        self.assertEqual(events, ["asked", "decided", "consumed"])

    def test_refusal_is_audited(self):
        approval.refuse("c1", "shell", "no ticket")
        events = self.audit_events()
        self.assertEqual(events[0]["event"], "refused")


class TicketCapacityTest(ApprovalCase):
    """票据满了要明确拒绝，且不能丢旧票（审计 S2）。"""

    def test_capacity_refuses_new_but_keeps_old(self):
        self.ask = "always"
        tickets = []
        for i in range(approval.MAX_TICKETS):
            req = approval.request("c1", "write", {"path": f"f{i}.txt"}, "write", "",
                                   str(self.workspace))
            self.assertTrue(req.get("ticket"), req)
            tickets.append(req["ticket"])
        full = approval.request("c1", "write", {"path": "x.txt"}, "write", "",
                                str(self.workspace))
        self.assertTrue(full.get("capacity"))
        self.assertFalse(full.get("ticket"))
        self.assertTrue(full.get("error"))
        # 旧票仍然有效：旧实现「超量丢最旧」会让用户手上的票突然失效
        self.assertTrue(approval.decide(tickets[0], True)["ok"])
        # 审计记了容量拒绝
        self.assertIn("capacity", [e["event"] for e in self.audit_events()])


if __name__ == "__main__":
    unittest.main()
