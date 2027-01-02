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
import sys
import unittest
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase, answer_round, tool_round
except ImportError:  # `python -m unittest discover -s tests` 时测试目录直接在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase, answer_round, tool_round


class BrowserSseSmokeCase(BrowserSmokeBase):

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
        self.assertTrue(any("操作者拒绝执行" in t for t in payload["tools"]),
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
        # 2026-12-14 实测：停止后没有「删除本轮」入口。页面必须自己等中断占位落库后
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
        # §6：拖柄的 aria-valuemin/max 与实际钳制一致（640..列宽-176），并随宽度/刷新更新
        self.assertEqual(before["handleAria"]["min"], "640")
        self.assertEqual(before["handleAria"]["max"], str(max(640, before["columnWidth"] - 176)))
        self.assertEqual(before["handleAria"]["now"], "860")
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
        self.assertEqual(right["handleAria"]["min"], "640")
        self.assertEqual(right["handleAria"]["max"], str(max(640, right["columnWidth"] - 176)))
        self.assertEqual(right["handleAria"]["now"], "1060")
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
        self.assertEqual(reload["handleAria"]["min"], "640")
        self.assertEqual(reload["handleAria"]["max"], str(max(640, reload["columnWidth"] - 176)))
        self.assertEqual(reload["handleAria"]["now"], "1100")
        self.assertEqual(reload["saved"], "1100")
        # §6 移动抽屉：关闭（窄屏、屏外）时 inert + aria-hidden；打开移除；Esc 关闭恢复并还焦点
        drawer = payload["drawer"]
        self.assertTrue(drawer["closed"]["inert"], "窄屏关闭的屏外抽屉应 inert（Tab 不可达）")
        self.assertEqual(drawer["closed"]["ariaHidden"], "true")
        self.assertFalse(drawer["closed"]["open"])
        self.assertTrue(drawer["opened"]["open"], "点移动菜单应打开抽屉")
        self.assertFalse(drawer["opened"]["inert"], "抽屉打开时应可聚焦")
        self.assertIsNone(drawer["opened"]["ariaHidden"])
        self.assertTrue(drawer["focusInDrawer"], "测试应把焦点放进抽屉")
        self.assertFalse(drawer["closedAgain"]["open"], "Esc 应关闭抽屉")
        self.assertTrue(drawer["closedAgain"]["inert"], "关闭后的屏外抽屉应 inert（Tab 不可达）")
        self.assertEqual(drawer["closedAgain"]["ariaHidden"], "true")
        self.assertEqual(drawer["closedAgain"]["focus"], "mobileMenu", "关闭后焦点应还回唤出按钮")

    def test_16_ask_card_uses_bubble_surface_and_readable_controls_on_custom_background(self):
        # 真实渲染：历史/重载后与实时的 ask_user 卡片都在 .thread 顶层（2026-12-23 FE-17：实时卡片
        # 不再放进 assistant .bub，避免下一轮 startRound/finalizeRound 的 innerHTML 把它清掉）。
        # 模拟深色背景图的自适应浅色字（bg-ink-light）——卡片表面必须与普通回答气泡一致，
        # 不能再用浅色 panel2 盖一层导致白字白底；实色按钮/输入框恢复主题原色。
        self._reset()
        payload = self._run_smoke("ask-surface", "/chat")
        snap = payload["snapshot"]
        self.assertEqual(payload["errors"], [], payload["errors"])
        self.assertEqual(snap["adaptive"], "rgb(247, 249, 252)", snap)
        hist, bubble, live = snap["hist"], snap["liveBubble"], snap["liveCard"]
        for name, card in (("hist", hist), ("live", live)):
            self.assertIn("gradient", card["bgImage"], (name, card))
            self.assertEqual(card["bgImage"], bubble["bgImage"],
                             f"{name} 询问卡片的背景应与普通 assistant 气泡相同")
            self.assertEqual(card["bgColor"], bubble["bgColor"])
            self.assertEqual(card["radius"], bubble["radius"])
            self.assertAlmostEqual(card["left"], bubble["left"], delta=1.5,
                                   msg=f"{name} 询问卡片应与普通回答气泡左边对齐")
            self.assertAlmostEqual(card["width"], bubble["width"], delta=1.5)
        self.assertEqual(live["bgImage"], hist["bgImage"],
                         "实时与历史询问卡片应使用同一套顶层气泡表面")
        self.assertAlmostEqual(live["left"], hist["left"], delta=1.5)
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
        # 真 / 控制台的几何 + 真实脚本运行：左栏底部两个 harness 折叠组，右栏 操作条→参数→文件，
        # harness 默认折叠且有状态摘要，MoE 参数仅在 MoE 模型直接展示，否则收进高级折叠。
        self._reset()
        payload = self._run_smoke("console-redesign", "/")
        self.assertEqual(payload["errors"], [], payload["errors"])
        snap = payload["snapshot"]
        self.assertFalse(snap["overflowX"], "控制台桌面宽度不应出现横向溢出")
        self.assertEqual(snap["actionPosition"], "sticky")
        self.assertEqual(snap["harnessOpen"], False, "harness 功能（全局）默认折叠")
        for part in ("harnessNet", "harnessDownload"):
            self.assertTrue(snap[part], snap)
            self.assertNotIn("—", snap[part], snap)
        self.assertIn("联网：", snap["harnessNet"])
        self.assertIn("摘要：", snap["harnessSummary"])
        self.assertIn("下载：", snap["harnessDownload"])
        self.assertNotEqual(snap["harnessSandbox"], "沙箱：—", "沙箱摘要应由 sandbox.js 更新")
        self.assertIn("沙箱：", snap["harnessSandbox"])
        by_id = {x["id"]: x for x in snap["order"]}
        self.assertEqual(snap["fileRows"], ["modelFileItem", "mmprojItem", "mtpItem", "engramItem", "loraCardItem", "skillCardItem"])
        self.assertTrue({"loraGlobalCard", "skillGlobalCard"} <= set(snap["harnessCards"]), "全局卡片应位于 harness 功能（全局）内")
        self.assertEqual(snap["visibleSamplerMain"], 6, "采样参数应直接露出六项")
        self.assertGreaterEqual(snap["visibleSwitches"], 6)
        self.assertEqual(snap["primary"], "应用并重启")
        self.assertEqual(snap["reg"], "一键调参")
        self.assertFalse(snap["thinkSaveBtn"], "思考上限不再有独立保存按钮")
        self.assertIn("自动保存", snap["thinkHint"])
        # 左栏：模型卡→状态→个性化→harness（模型卡）→harness（全局）；右栏：操作条→参数→文件。
        left_ids = ["modelsCard", "statusGroup", "lookCard", "modelHarnessGroup", "harnessGroup"]
        self.assertEqual([by_id[x]["top"] for x in left_ids], sorted(by_id[x]["top"] for x in left_ids))
        right_ids = ["applyBar", "paramsCard", "filesCard"]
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
        self.assertEqual(ren["afterName"], "旧名字", "聊天显示名不应改模型卡的 label 名字")
        self.assertEqual(ren["hadAliasRow"], 0, "模型卡下方重复的别名行应已删除")
        self.assertTrue(ren["renameEntry"])
        self.assertTrue(ren["copyEntry"])
        self.assertEqual(ren["serverName"], "新名字", "display_name 仍要保存给聊天页使用")
        self.assertEqual(ren["nameInput"], "新名字")
    def test_19_settings_four_modules_and_global_background_in_real_browser(self):
        # 设置弹窗：560px 原宽 + 四标签页各自独立滚动；外观预览仅在保存后写 state/sidecar。
        self._reset()
        payload = self._run_smoke("settings-layout", "/chat")
        self.assertEqual(payload["errors"], [], payload["errors"])
        snap = payload["snapshot"]
        self.assertEqual([(m["id"], m["title"]) for m in snap["mods"]], [("setPersonal", "个性化"), ("setFiles", "文件选取"), ("setDisplay", "显示设置"), ("setHarness", "harness设置")])
        self.assertEqual([(t["id"], t["target"]) for t in snap["tabs"]], [("setTabPersonal", "setPersonal"), ("setTabFiles", "setFiles"), ("setTabDisplay", "setDisplay"), ("setTabHarness", "setHarness")])
        self.assertTrue(snap["tabs"][0]["selected"])
        self.assertTrue(500 <= snap["modalWidth"] <= 600, "设置弹窗应恢复约 560px 原宽")
        self.assertTrue(snap["noHorizontalOverflow"] and snap["modalHeight"] <= 861,
                        "高度应保持默认 86vh 上限且不横向溢出")
        for tab_id in ("setPersonal", "setFiles", "setDisplay", "setHarness"):
            check = snap["tabChecks"][tab_id]
            self.assertTrue(check["active"] and not check["hidden"]
                            and check["display"] == "block" and check["overflowY"] == "auto", tab_id)
            self.assertEqual(check["open"], [tab_id], "同一时间只显示一个标签页")
        files_scroll = snap["filesScroll"]
        self.assertGreater(files_scroll["scrollHeight"], files_scroll["clientHeight"],
                           "文件选取标签内容应可独立滚动")
        self.assertTrue(files_scroll["scrolled"] > 0
                        and files_scroll["restored"] == files_scroll["scrolled"],
                        "切换标签后应保留各标签自己的滚动位置")
        self.assertEqual(snap["owners"], {
            "personal": ["setPersonal"] * 7,
            "files": ["setFiles"] * 5,
            "display": ["setDisplay"] * 5,
            "harness": ["setHarness"] * 5,
        })
        self.assertEqual(snap["initialBg"], "")
        self.assertEqual(snap["initialAccent"], "")
        self.assertTrue(snap["previewHidden"])
        self.assertFalse(snap["bg"]["has"])
        self.assertEqual(snap["bg"]["active"], "")

        # ---- 预览：即时可见，但 state / sidecar / 服务端都还是旧值/空 ----
        up = payload["uploadPreview"]
        self.assertTrue(up["previewFlag"], "上传应进入预览层")
        self.assertEqual(up["stateBg"], "", "未保存前 state.settings.background 不能变")
        self.assertEqual(up["cfgBg"], "", "预览期间 __skinCfg 不暴露旧 rev")
        self.assertEqual(up["sidecarStatus"], 404, "未保存不能写 sidecar")
        self.assertEqual(up["serverSettingsBg"], "", "服务端 settings 不能带预览背景")
        self.assertEqual(up["serverSettingsAccent"], "")
        self.assertTrue(up["previewShown"])
        self.assertTrue(up["previewIsDataUrl"], up["previewSrc"][:40])
        self.assertIn("已选择背景图", up["hint"])
        self.assertIn("保存后生效", up["hint"])
        self.assertTrue(up["previewApplied"], "预览 data URL 要立刻铺到页面背景层: " + up["layerUrl"][:120])
        self.assertTrue(up["overrideApplied"], up)
        self.assertTrue(up["modelCardWins"], "模型卡背景仍优先于全局预览")
        self.assertTrue(up["fallbackIsPreview"], "移除模型卡背景后回到预览 data URL")
        self.assertTrue(up["hasBackgroundClass"], "预览背景也要启用自适应文字/欢迎空态标记")
        self.assertEqual(up["draftName"], "未保存草稿", "上传背景只能刷新背景预览，不能重置其它未保存的设置草稿")
        self.assertEqual(up["accentPreviewSkin"], "#123456", "选色预览应立刻应用")
        self.assertEqual(up["accentPreviewState"], "", "选色预览不能写 state.settings.accent")

        # ---- Esc 关闭（未保存）：预览丢弃、视觉还原、不写 sidecar/state ----
        ac = payload["afterCancel"]
        self.assertFalse(ac["open"])
        self.assertTrue(ac["previewNull"], "关闭后预览层应清空")
        self.assertEqual(ac["stateBg"], "")
        self.assertEqual(ac["cfgBg"], "")
        self.assertTrue(ac["previewHidden"])
        self.assertIn("主题渐变", ac["hint"])
        self.assertNotIn("data:image", ac["layerUrl"], "关闭后页面不应再显示预览背景")
        self.assertFalse(ac["hasBackgroundClass"])
        self.assertEqual(ac["accentState"], "", "取消选色后 state 不变")
        self.assertEqual(ac["accentSkin"], "", "取消选色后视觉回退已保存值")
        self.assertEqual(ac["stateUserName"], "")
        self.assertEqual(ac["sidecarStatus"], 404, "取消后仍不能写 sidecar")

        # ---- 关闭后打字触发自动保存：服务端 settings 不得带预览值 ----
        au = payload["autosave"]
        self.assertEqual(au["inputValue"], "自动保存不带预览")
        self.assertEqual(au["stateDraft"], "自动保存不带预览")
        self.assertEqual(au["stateBg"], "")
        self.assertEqual(au["stateAccent"], "")
        self.assertEqual(au["serverSettingsBg"], "", "自动保存不能带上未保存的预览背景")
        self.assertEqual(au["serverAccent"], "", "自动保存不能带上未保存的预览 accent")

        # ---- 上传 + 选色 → 保存：此刻才 POST sidecar / 写 settings / 落盘 ----
        sv = payload["saved"]
        self.assertTrue(sv["rev"], sv)
        self.assertFalse(sv["open"])
        self.assertEqual(sv["stateBg"], sv["rev"])
        self.assertEqual(sv["cfgBg"], sv["rev"])
        self.assertEqual(sv["sidecarStatus"], 200, "保存后 sidecar 才有背景")
        self.assertTrue(sv["previewShown"])
        self.assertIn("role=__default__", sv["previewSrc"])
        self.assertIn(sv["rev"], sv["previewSrc"])
        self.assertIn("已设置自定义背景", sv["hint"])
        self.assertIn("rev=" + sv["rev"], sv["layerUrl"])
        self.assertTrue(sv["hasBackgroundClass"])
        self.assertTrue(sv["previewNull"], "保存关闭后预览层应清空")
        self.assertIn("设置已保存", sv["toast"])
        self.assertIn("背景图已更新", sv["toast"])
        self.assertEqual(sv["stateAccent"], "#123456", "保存后 accent 才写入 state.settings")
        self.assertEqual(sv["accentSkin"], "#123456")
        self.assertEqual(sv["serverSettingsBg"], sv["rev"])
        self.assertEqual(sv["serverAccent"], "#123456")

        # ---- 清除先预览：视觉立即去掉，但 sidecar/settings 仍保留已保存背景 ----
        cp = payload["clearPreview"]
        self.assertEqual(cp["stateBg"], sv["rev"], "清除预览不能立刻改 state.settings")
        self.assertEqual(cp["sidecarStatus"], 200, "清除预览阶段 sidecar 仍保留")
        self.assertTrue(cp["previewClear"])
        self.assertEqual(cp["cfgBg"], "")
        self.assertTrue(cp["previewHidden"])
        self.assertIn("已清除背景图", cp["hint"])
        self.assertIn("保存后生效", cp["hint"])
        self.assertNotIn("rev=" + sv["rev"], cp["layerUrl"], "预览清除后页面立即不铺全局背景")
        self.assertFalse(cp["hasBackgroundClass"])

        # ---- × 关闭（未保存）：已保存背景恢复、sidecar 未变 ----
        cc = payload["clearCancel"]
        self.assertFalse(cc["open"])
        self.assertTrue(cc["previewNull"])
        self.assertEqual(cc["stateBg"], sv["rev"])
        self.assertEqual(cc["cfgBg"], sv["rev"])
        self.assertTrue(cc["previewShown"])
        self.assertIn("rev=" + sv["rev"], cc["previewSrc"])
        self.assertIn("已设置自定义背景", cc["hint"])
        self.assertIn("rev=" + sv["rev"], cc["layerUrl"])
        self.assertTrue(cc["hasBackgroundClass"])
        self.assertEqual(cc["sidecarStatus"], 200)

        # ---- 重开 → 清除 → 保存：sidecar 清空、settings 清空、提示回主题渐变 ----
        cleared = payload["cleared"]
        self.assertFalse(cleared["open"])
        self.assertEqual(cleared["rev"], "")
        self.assertEqual(cleared["stateBg"], "")
        self.assertEqual(cleared["cfgBg"], "")
        self.assertEqual(cleared["sidecarStatus"], 404, "保存清除后 sidecar 应清空")
        self.assertTrue(cleared["previewHidden"])
        self.assertIn("主题渐变", cleared["hint"])
        self.assertNotIn("rev=", cleared["layerUrl"])
        self.assertFalse(cleared["hasBackgroundClass"])
        self.assertTrue(cleared["previewNull"])
        self.assertIn("已清除背景图", cleared["toast"])
        self.assertEqual(cleared["serverSettingsBg"], "")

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
