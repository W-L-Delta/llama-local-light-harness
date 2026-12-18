# -*- coding: utf-8 -*-
"""W8 上下文同步：toolsSig 持久化、权限变更提醒与聊天分隔。

W8-01：会话记 `conv.toolsSig`（权限 + 工具名单 + 信任/询问/限额影响）；
W8-02：签名变化时 system 提示追加当前工具列表，不变不重复，无工具明确写出；
W8-03：聊天页在对应提问上方画「工具权限已更新，已提醒模型」分隔（标记随提问落库）；
W8-04：以上行为的单元 / 接线 / UI 静态守卫。
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import runtime  # noqa: E402
from agent import prompt as prompt_mod  # noqa: E402
from agent import view as view_mod  # noqa: E402
from agent.prompt import PromptInput  # noqa: E402
from agent.transport import StreamEnd  # noqa: E402
from agent.view import SessionView  # noqa: E402
from api import agent as api_agent  # noqa: E402
from core import approval, panelsess  # noqa: E402


def make_view(perm="read", tools=("read",), *, conv="w8c1", tools_sig="",
              trust="standard", ask="kind", limits=None, tools_notice=""):
    return SessionView(
        conv=conv, perm=perm, effective_perm=perm, workspace="D:/ws", workspace_note="",
        role="base", alias="qwen", max_tokens=100,
        tool_names=tuple(tools), all_tools=("read", "write", "shell"),
        tool_levels={"read": "read", "write": "write", "shell": "full"},
        trust_level=trust, trust_ask=ask, tool_limits=dict(limits or {}),
        tools_sig=tools_sig, tools_notice=tools_notice,
    )


class W8StoreCase(unittest.TestCase):
    """临时会话库 + 临时审批状态；不碰真实 panel/data。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agent-w8-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._old_paths = (
            panelsess.SESS_FILE, panelsess.MSG_DIR,
            panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR,
        )
        panelsess.SESS_FILE = self.tmp / "chat-sessions.json"
        panelsess.MSG_DIR = self.tmp / "session-messages"
        panelsess.SESS_BACKUP_DIR = self.tmp / "backups"
        panelsess.DELETED_DIR = self.tmp / "backups" / "deleted"
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""
        self._old_approval = (approval.STATE_FILE, approval.AUDIT_FILE)
        approval.STATE_FILE = self.tmp / "approval-state.json"
        approval.AUDIT_FILE = self.tmp / "approval.log"
        approval._STATE = None
        approval._TICKETS.clear()

    def tearDown(self):
        (panelsess.SESS_FILE, panelsess.MSG_DIR,
         panelsess.SESS_BACKUP_DIR, panelsess.DELETED_DIR) = self._old_paths
        panelsess._FINGERPRINTS.clear()
        panelsess._INDEX_FP = ""
        (approval.STATE_FILE, approval.AUDIT_FILE) = self._old_approval
        approval._STATE = None
        approval._TICKETS.clear()

    def _conv(self, cid="w8c1", perm="read", tools_sig="", messages=None):
        conv = {
            "id": cid, "title": "会话 " + cid, "perm": perm,
            "messages": messages if messages is not None else [
                {"role": "user", "content": "问题 " + cid}],
        }
        if tools_sig:
            conv["toolsSig"] = tools_sig
        return conv

    def write_convs(self, convs, updated_at=1):
        payload = {
            "v": 1, "settings": {}, "activeWs": "w1", "activeConv": convs[0]["id"],
            "updatedAt": updated_at,
            "workspaces": [{"id": "w1", "name": "w", "folder": "D:/ws",
                            "includeListing": False, "convs": convs}],
        }
        panelsess.save_sessions(payload)

    def stored_sig(self, cid="w8c1"):
        data = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        for workspace in data.get("workspaces") or []:
            for conv in workspace.get("convs") or []:
                if str(conv.get("id") or "") == cid:
                    return str(conv.get("toolsSig") or "")
        return ""

    def stored_notice(self, cid="w8c1"):
        data = json.loads(panelsess.SESS_FILE.read_text(encoding="utf-8"))
        for workspace in data.get("workspaces") or []:
            for conv in workspace.get("convs") or []:
                if str(conv.get("id") or "") == cid:
                    return str(conv.get("toolsNotice") or "")
        return ""


class ToolsSigCase(W8StoreCase):
    def test_view_reads_persisted_sig_and_trust_ask(self):
        """resolve() 必须把 conv.toolsSig 与卡上 trust_ask 带进 SessionView。"""
        index = {"workspaces": [{
            "id": "w1", "folder": "D:/ws", "includeListing": False,
            "convs": [{"id": "w8c1", "perm": "read", "model": "qwen",
                       "toolsSig": 'SIG-FROM-DISK', "toolsNotice": "NOTICE-FROM-DISK"}],
        }]}
        tools = {
            "level": "read", "workspace": "D:/ws", "workspace_note": "", "max_rounds": 50,
            "tools": [{"name": "read", "level": "read", "kind": "read"}],
        }
        models = {"base": {
            "alias": "qwen", "tools_level": "read", "max_tokens": 1024,
            "trust": "conservative", "trust_ask": "risk", "trust_limits": {"read": 1},
            "exists": True,
        }}
        resolved = view_mod.resolve("w8c1", index=index, tools=tools,
                                    models=models, active="base")
        self.assertEqual(resolved.tools_sig, "SIG-FROM-DISK")
        self.assertEqual(resolved.tools_notice, "NOTICE-FROM-DISK")
        self.assertEqual(resolved.trust_level, "conservative")
        self.assertEqual(resolved.trust_ask, "risk")

    def test_first_turn_records_then_change_notifies(self):
        self.write_convs([self._conv()])
        first = make_view(tools_sig="")
        self.assertEqual(runtime.permission_note_for(first), "")
        sig1 = runtime.tools_signature(first)
        self.assertEqual(self.stored_sig(), sig1)

        second = make_view(perm="write", tools=("read", "write"), tools_sig=sig1)
        note = runtime.permission_note_for(second)
        self.assertIn("已提升", note)
        self.assertIn("write", note)
        sig2 = runtime.tools_signature(second)
        self.assertEqual(self.stored_sig(), sig2)

        third = make_view(perm="write", tools=("read", "write"), tools_sig=sig2)
        self.assertEqual(runtime.permission_note_for(third), "")

    def test_change_is_detected_from_persisted_sig(self):
        old = prompt_mod.permission_signature(
            "read", ("read",), trust="standard", ask="kind", limits={})
        self.write_convs([self._conv(tools_sig=old)])
        # 没有进程内缓存：只靠索引里存的 toolsSig
        note = runtime.permission_note_for(
            make_view(perm="write", tools=("read", "write"), tools_sig=old))
        self.assertIn("已提升", note)

    def test_conversations_do_not_cross(self):
        self.write_convs([self._conv("w8c1"), self._conv("w8c2")])
        self.assertEqual(runtime.permission_note_for(make_view(conv="w8c1", tools_sig="")), "")
        self.assertEqual(
            runtime.permission_note_for(make_view(
                perm="write", tools=("read", "write"), conv="w8c2", tools_sig="")), "")
        note = runtime.permission_note_for(make_view(
            perm="write", tools=("read", "write"), conv="w8c1",
            tools_sig=self.stored_sig("w8c1")))
        self.assertIn("已提升", note)

    def test_tool_change_without_perm_change(self):
        self.write_convs([self._conv()])
        runtime.permission_note_for(make_view(tools_sig=""))
        sig = self.stored_sig()
        note = runtime.permission_note_for(make_view(tools=("read", "write"), tools_sig=sig))
        self.assertIn("已更新", note)
        self.assertIn("新增可用工具", note)

    def test_signature_includes_trust_ask_limits(self):
        base = runtime.tools_signature(
            make_view(trust="standard", ask="kind", limits={"read": 1}))
        self.assertEqual(
            base, runtime.tools_signature(
                make_view(trust="standard", ask="kind", limits={"read": 1})))
        self.assertNotEqual(base, runtime.tools_signature(
            make_view(trust="lenient", ask="kind", limits={"read": 1})))
        self.assertNotEqual(base, runtime.tools_signature(
            make_view(trust="standard", ask="risk", limits={"read": 1})))
        self.assertNotEqual(base, runtime.tools_signature(
            make_view(trust="standard", ask="kind", limits={"read": 2})))
        # 两个参数的旧签名形状不变（冻结 golden 依赖它）
        self.assertEqual(
            prompt_mod.permission_signature("read", ["read", "glob"]),
            '{"perm":"read","tools":["glob","read"]}')

    def test_trust_change_clears_asked_but_does_not_notify_model(self):
        old = prompt_mod.permission_signature(
            "read", ("read",), trust="standard", ask="kind", limits={})
        self.write_convs([self._conv(tools_sig=old)])
        approval._STATE = {"v": 1, "convs": {
            "w8c1": {"grants": ["write"], "asked": ["read"], "updatedAt": 0}}}
        note = runtime.permission_note_for(make_view(trust="lenient", tools_sig=old))
        self.assertEqual(note, "", "信任变化不影响工具列表，不该提醒模型")
        self.assertNotEqual(self.stored_sig(), old)
        snapshot = approval.snapshot("w8c1")
        self.assertEqual(snapshot["asked"], [])
        self.assertEqual(snapshot["grants"], ["write"], "显式始终允许不在这里清")
        audit = (self.tmp / "approval.log").read_text(encoding="utf-8")
        self.assertIn("reset-asked", audit)

    def test_actual_tool_list_override_is_used(self):
        old = runtime.tools_signature(make_view(
            perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=old)])
        view = make_view(perm="full", tools=("read", "write", "shell"), tools_sig=old)
        # CLI 无头把上限夹到 read：system 里的工具列表必须与真正下发的 schema 一致
        note = runtime.permission_note_for(view, perm="read", tools=("read",))
        self.assertIn("已降低", note)
        self.assertIn("当前可用工具：read", note)
        self.assertIn("以下工具已不可用", note)

    def test_no_tools_is_explicit(self):
        prev = prompt_mod.permission_signature("off", [])
        nxt = prompt_mod.permission_signature("read", [])
        self.assertIn("当前没有可用工具", prompt_mod.permission_notice(prev, nxt))

    def test_persist_false_only_reads(self):
        """CLI 没加 --save 时只读签名/给提醒，不写会话也不清 asked。"""
        old = prompt_mod.permission_signature(
            "read", ("read",), trust="standard", ask="kind", limits={})
        self.write_convs([self._conv(tools_sig=old)])
        approval._STATE = {"v": 1, "convs": {
            "w8c1": {"grants": [], "asked": ["read"], "updatedAt": 0}}}
        view = make_view(perm="write", tools=("read", "write"), tools_sig=old)
        note = runtime.permission_note_for(view, persist=False)
        self.assertIn("已提升", note)
        self.assertEqual(self.stored_sig(), old, "不 --save 不该改会话索引")
        self.assertEqual(approval.snapshot("w8c1")["asked"], ["read"],
                         "不 --save 不该改审批状态")


class PersistentNoticeCase(W8StoreCase):
    """工具权限说明是会话级持久事实：变化之后每一轮都带给模型，直到下一次变化。"""

    def test_notice_persists_after_change_turn_and_unchanged_turn_reuses_it(self):
        old = runtime.tools_signature(make_view(
            perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=old)])
        changed = make_view(perm="read", tools=("read",), tools_sig=old)
        note = runtime.permission_note_for(changed)
        self.assertIn("已降低", note)
        self.assertEqual(self.stored_notice(), note, "变化提醒必须落进会话元数据")

        sig = runtime.tools_signature(changed)
        later = make_view(perm="read", tools=("read",), tools_sig=sig, tools_notice=note)
        self.assertEqual(runtime.permission_note_for(later), "", "没变化就不再打展示标记")
        self.assertEqual(runtime.tools_notice_for(later), note,
                         "没变化也沿用持久化的说明，模型下一轮仍能看到")
        system = prompt_mod.assemble(system="你是助手。", perm_note=runtime.tools_notice_for(later))[0]
        self.assertIn("已降低", system["content"])
        self.assertIn("当前可用工具：read", system["content"])

    def test_first_sight_has_no_notice_even_if_stale_notice_was_left(self):
        self.write_convs([self._conv()])
        self.assertTrue(panelsess.set_conv_tools_state("w8c1", "", "陈旧提醒"))
        self.assertEqual(self.stored_notice(), "陈旧提醒")
        first = make_view(tools_sig="", tools_notice="陈旧提醒")
        self.assertEqual(runtime.permission_note_for(first), "")
        self.assertEqual(self.stored_notice(), "", "首次记录签名时清掉没有签名的陈旧提醒")
        self.assertEqual(runtime.tools_notice_for(first, ""), "",
                         "还没有 toolsSig 的会话不能沿用陈旧说明")

    def test_trust_only_change_keeps_the_last_permission_notice(self):
        old = runtime.tools_signature(make_view(
            perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=old)])
        changed = make_view(perm="read", tools=("read",), tools_sig=old)
        note = runtime.permission_note_for(changed)
        sig = runtime.tools_signature(changed)
        # 只改信任等级：签名变化（重置已问过），但没有新的权限文案
        trust_changed = make_view(perm="read", tools=("read",), tools_sig=sig, trust="lenient")
        self.assertNotEqual(runtime.tools_signature(trust_changed), sig)
        self.assertEqual(runtime.permission_note_for(trust_changed), "")
        self.assertEqual(self.stored_notice(), note, "没有新文案时保留仍然准确的旧说明")
        later = make_view(perm="read", tools=("read",),
                          tools_sig=runtime.tools_signature(trust_changed), tools_notice=note)
        self.assertEqual(runtime.tools_notice_for(later), note)

    def test_next_change_replaces_the_persisted_notice(self):
        full = runtime.tools_signature(make_view(perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=full)])
        first = runtime.permission_note_for(make_view(perm="read", tools=("read",), tools_sig=full))
        self.assertIn("已降低", first)
        mid = make_view(perm="read", tools=("read",), tools_sig=runtime.tools_signature(make_view(perm="read", tools=("read",))))
        second = runtime.permission_note_for(make_view(perm="full", tools=("read", "write", "shell"),
                                                        tools_sig=runtime.tools_signature(mid)))
        self.assertIn("已提升", second)
        self.assertEqual(self.stored_notice(), second, "新的权限变化应替换旧提醒")
        self.assertNotEqual(self.stored_notice(), first)

    def test_no_save_read_only_does_not_touch_store(self):
        old = runtime.tools_signature(make_view(perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=old)])
        view = make_view(perm="read", tools=("read",), tools_sig=old)
        note = runtime.permission_note_for(view, persist=False)
        self.assertIn("已降低", note)
        self.assertEqual(self.stored_sig(), old)
        self.assertEqual(self.stored_notice(), "")

    def test_legacy_session_without_notice_gets_current_state_reminder(self):
        """旧版只存了 toolsSig（没 toolsNotice）：升级后不能沉默，要补发当前工具状态。"""
        sig = runtime.tools_signature(make_view(perm="read", tools=("read",), tools_sig=""))
        self.write_convs([self._conv(perm="read", tools_sig=sig)])
        legacy = make_view(perm="read", tools=("read",), tools_sig=sig, tools_notice="")
        self.assertEqual(runtime.permission_note_for(legacy), "",
                         "没有新的变化，不应伪造 perm_changed 标记")
        notice = runtime.tools_notice_for(legacy)
        self.assertIn("当前工具权限为「只读」", notice)
        self.assertIn("当前可用工具：read", notice)
        self.assertNotIn("已提醒", notice)
        self.assertTrue(runtime.remember_tools_notice(legacy, notice))
        self.assertEqual(self.stored_notice(), notice)
        later = make_view(perm="read", tools=("read",), tools_sig=sig, tools_notice=notice)
        self.assertEqual(runtime.tools_notice_for(later), notice)

    def test_model_notice_has_explicit_reminder_heading_once(self):
        text = runtime.tools_notice_for(
            make_view(perm="read", tools=("read",), tools_sig="S", tools_notice="补发说明"))
        prefixed = runtime.model_tools_notice(text)
        self.assertTrue(prefixed.startswith("【系统提醒】工具设置通知：\n"))
        self.assertIn("补发说明", prefixed)
        self.assertEqual(runtime.model_tools_notice(prefixed), prefixed)
        self.assertEqual(runtime.model_tools_notice(""), "")


class SystemPromptWiringCase(W8StoreCase):
    def test_full_to_read_next_system_message_has_new_tools(self):
        old = runtime.tools_signature(make_view(
            perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=old)])
        current = make_view("read", ("read",), tools_sig=old)
        captured = {}
        appended = []

        class Cap:
            def stream(self, payload, signal=None):
                captured.update(payload)
                yield StreamEnd(finish_reason="stop")

        class Sink:
            def append(self, message):
                appended.append(dict(message))

        schema = [{"type": "function", "function": {"name": "read"}}]
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": current),
            mock.patch.object(api_agent.runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": schema),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: Cap()),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": Sink()),
            mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
            mock.patch("agent.sessions.load_messages", lambda conv: []),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        h = mock.Mock()
        h._json.return_value = None
        h._stream_start.return_value = False
        api_agent.post_0_agent_run(h, "/api/agent/run",
                                   {"prompt": "hi", "conv": "w8c1"}, None)
        system = captured["messages"][0]
        self.assertEqual(system["role"], "system")
        self.assertIn("你是助手。", system["content"])
        self.assertIn("已降低", system["content"])
        self.assertIn("当前可用工具：read。", system["content"])
        self.assertIn("以下工具已不可用：shell、write。", system["content"])
        # 展示标记跟着提问落库，但不进模型请求
        user_msgs = [m for m in appended if m.get("role") == "user"]
        self.assertTrue(user_msgs and user_msgs[0].get("perm_changed"))
        self.assertNotIn("perm_changed", json.dumps(captured["messages"], ensure_ascii=False))

    def test_next_turn_still_includes_persisted_notice_without_a_new_marker(self):
        """变化后的下一轮：没有新标记，但 system 里仍带上一条权限说明。"""
        old = runtime.tools_signature(make_view(
            perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=old)])
        changed = make_view("read", ("read",), tools_sig=old)
        schema = [{"type": "function", "function": {"name": "read"}}]
        resolved = {"view": changed}
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": resolved["view"]),
            mock.patch.object(api_agent.runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": schema),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: object()),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
            mock.patch("agent.sessions.load_messages", lambda conv: []),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        first = api_agent._prepare({"prompt": "第一条", "conv": "w8c1"}, persist_user=False)
        self.assertTrue(first["user_message"].get("perm_changed"))
        self.assertIn("已降低", first["perm_note"])
        self.assertEqual(runtime.model_tools_notice(self.stored_notice()), first["perm_note"])

        sig = runtime.tools_signature(changed)
        resolved["view"] = make_view("read", ("read",), tools_sig=sig,
                                     tools_notice=self.stored_notice())
        second = api_agent._prepare({"prompt": "第二条", "conv": "w8c1"}, persist_user=False)
        self.assertFalse(second["user_message"].get("perm_changed"),
                         "没有新的变化就不该在第二条提问上重复打标记")
        self.assertEqual(second["perm_note"], first["perm_note"],
                         "下一轮仍要把已持久化的权限说明带进 system")

        messages = prompt_mod.assemble(system="你是助手。", perm_note=second["perm_note"])
        self.assertIn("已降低", messages[0]["content"])
        self.assertEqual(messages[0]["role"], "system")

    def test_legacy_session_gets_persisted_state_notice_on_next_turn(self):
        """升级前只有 toolsSig 的会话：第一轮就要补发并落盘 toolsNotice，之后沿用。"""
        sig = runtime.tools_signature(make_view(perm="read", tools=("read",), tools_sig=""))
        self.write_convs([self._conv(perm="read", tools_sig=sig)])
        current = make_view("read", ("read",), tools_sig=sig)   # tools_notice 为空（旧会话）
        schema = [{"type": "function", "function": {"name": "read"}}]
        slot = {"view": current}
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": slot["view"]),
            mock.patch.object(api_agent.runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": schema),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: object()),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
            mock.patch("agent.sessions.load_messages",
                       lambda conv: [{"role": "user", "content": "旧问题", "perm_changed": True}]),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        first = api_agent._prepare({"prompt": "继续说", "conv": "w8c1"}, persist_user=False)
        self.assertFalse(first["user_message"].get("perm_changed"),
                         "旧会话补状态说明不应伪造本轮变化标记")
        self.assertTrue(first["perm_note"].startswith("【系统提醒】工具设置通知：\n"))
        self.assertIn("当前工具权限为「只读」", first["perm_note"])
        self.assertIn("当前可用工具：read", first["perm_note"])
        self.assertEqual(runtime.model_tools_notice(self.stored_notice()), first["perm_note"])
        self.assertTrue(self.stored_notice(), "补发的说明必须落盘，后续轮次继续沿用")

        slot["view"] = make_view("read", ("read",), tools_sig=sig,
                                 tools_notice=self.stored_notice())
        second = api_agent._prepare({"prompt": "再问一次", "conv": "w8c1"}, persist_user=False)
        self.assertEqual(second["perm_note"], first["perm_note"])
        self.assertEqual(second["perm_note"].count("【系统提醒】"), 1)

    def test_fresh_session_without_tool_change_gets_no_unsolicited_state_notice(self):
        """新会话首轮只记录 toolsSig：第二轮没工具变化时不该凭空冒出 system 提醒。"""
        sig = runtime.tools_signature(make_view(perm="read", tools=("read",), tools_sig=""))
        self.write_convs([self._conv(perm="read", tools_sig=sig)])
        current = make_view("read", ("read",), tools_sig=sig)   # 新代码首轮记录后的状态
        schema = [{"type": "function", "function": {"name": "read"}}]
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": current),
            mock.patch.object(api_agent.runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": schema),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: object()),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
            mock.patch("agent.sessions.load_messages",
                       lambda conv: [{"role": "user", "content": "上一轮"},
                                     {"role": "assistant", "content": "上一轮回答"}]),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        ctx = api_agent._prepare({"prompt": "再问一句", "conv": "w8c1"}, persist_user=False)
        self.assertEqual(ctx["perm_note"], "")
        self.assertFalse(ctx["user_message"].get("perm_changed"))
        self.assertEqual(self.stored_notice(), "")

    def test_marker_is_not_sent_to_model(self):
        self.assertEqual(
            prompt_mod.to_api_message(
                {"role": "user", "content": "q", "perm_changed": True}),
            {"role": "user", "content": "q"})

    def test_regen_marks_the_reused_question(self):
        """重新生成不新增提问：分隔标记要打到服务端复用的那条 user 消息上。"""
        old = runtime.tools_signature(make_view(
            perm="full", tools=("read", "write", "shell"), tools_sig=""))
        self.write_convs([self._conv(perm="full", tools_sig=old, messages=[
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
        ])])
        current = make_view("read", ("read",), tools_sig=old)
        schema = [{"type": "function", "function": {"name": "read"}}]
        patches = [
            mock.patch.object(api_agent.runtime, "resolve_view", lambda conv="": current),
            mock.patch.object(api_agent.runtime, "prompt_input_for",
                              lambda v: PromptInput(model_prompt="你是助手。")),
            mock.patch.object(api_agent.runtime, "tools_schema",
                              lambda v, lang="zh", level="": schema),
            mock.patch.object(api_agent.runtime, "thinking_kwargs", lambda v: None),
            mock.patch.object(api_agent.runtime, "make_transport", lambda *a, **k: object()),
            mock.patch.object(api_agent.runtime, "make_executor", lambda *a, **k: object()),
            mock.patch.object(api_agent, "_make_session", lambda conv, title="": None),
            mock.patch.object(api_agent, "_maybe_summarize", lambda view, history: ("", 0)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

        ctx = api_agent._prepare({"prompt": "", "regen": True, "conv": "w8c1"},
                                 persist_user=False)
        self.assertIn("已降低", ctx["perm_note"])
        messages = panelsess.load_sessions()["workspaces"][0]["convs"][0]["messages"]
        self.assertEqual([m["role"] for m in messages], ["user"], "重新生成会丢掉旧回答")
        self.assertTrue(messages[0].get("perm_changed"))


class UiSeparatorGuardCase(unittest.TestCase):
    def test_chat_renders_perm_separator(self):
        render = (ROOT / "web" / "assets" / "chat" / "render-msg.js").read_text(encoding="utf-8")
        css = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
        i18n = (ROOT / "web" / "assets" / "chat" / "i18n.js").read_text(encoding="utf-8")
        self.assertIn('m.role === "user" && m.perm_changed', render)
        self.assertIn('sep.className = "perm-sep"', render)
        self.assertIn('I18N.t("工具权限已更新，已提醒模型")', render)
        self.assertIn(".perm-sep", css)
        self.assertIn('"工具权限已更新，已提醒模型": "Tool permissions updated; the model has been told"',
                      i18n)


if __name__ == "__main__":
    unittest.main()
