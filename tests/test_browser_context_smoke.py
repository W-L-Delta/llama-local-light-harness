# -*- coding: utf-8 -*-
"""真无头浏览器验证聊天页「上下文」面板端到端。

用临时面板/数据目录（`BrowserSmokeBase`）种一个会话：当前/历史摘要与两条归档，然后由
`scripts/dev/smoke-context.mjs --mode context-panel` 驱动真实聊天页：
- 键盘 Enter 打开面板，概览/当前摘要/历史/归档列表齐全，Tab 陷阱与焦点进弹窗；
- Esc 关闭并还原焦点；`#ctxPop` 底部「摘要与归档…」入口先收浮层、关闭后焦点回 `#mCtx`；
- 点「回滚到此条」→ 确认框文案 → 确认 → POST → 面板重新 GET：当前摘要变化、磁盘
  `summaryUpTo`/`summary`/`summaryMeta`/`summaryHistory` 变化，消息不被删除；
- 「查看原文」分页（首屏 6000 → 加载更多追加到末尾），归档文本里 `<img onerror>` /
  `<script>` 只以文本显示、不解析不执行；返回列表焦点回入口；Esc 分层；背景点击关闭；
- 390x800 窄屏面板全宽/限高、内容可滚动；全程无页面脚本错误。

没有浏览器或 node 时自动 skip（`BrowserSmokeBase` 统一处理）。
"""

import hashlib
import json
import sys
import time
import unittest
import urllib.request
from pathlib import Path

try:
    from ._browser_smoke import BrowserSmokeBase
except ImportError:  # `python -m unittest discover -s tests` 时测试目录直接在 sys.path 上
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _browser_smoke import BrowserSmokeBase

REF_A = "ctx_1111111111111111"
REF_B = "ctx_2222222222222222"
HEAD = 'TESTCTX_HEAD <img src=x onerror="window.__ctxPwned=1"> <b>not-a-tag</b>\n'
TAIL = '\n<script>window.__ctxPwned=2</script> TESTCTX_TAIL\n'
CUR_TEXT = "当前摘要：目标与约束都保留。"
OLD1_TEXT = "旧摘要一：较早的裁剪点。"
OLD2_TEXT = "旧摘要二：最早的记录。"


def archive_text():
    """约 6.4K 字符：首屏 6000 后还有一页，末尾带 <script> 以验证只当文本展示。"""
    return HEAD + ("归档工具输出片段。" * 700) + TAIL


def _meta(sid, upto, text, created_ms, reason):
    return {"id": sid, "from": 0, "upto": upto, "summary": text, "createdAt": created_ms,
            "model": "qwen", "lang": "zh", "reason": reason, "chars": len(text),
            "estBefore": 500, "estAfter": 160, "used": 320, "limit": 4096}


class BrowserContextSmokeCase(BrowserSmokeBase):
    def _get(self, path):
        base = f"http://127.0.0.1:{self.panel_port}"
        with urllib.request.urlopen(base + path, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _conv_disk(self):
        index = json.loads((self.data / "chat-sessions.json").read_text(encoding="utf-8"))
        conv = index["workspaces"][0]["convs"][0]
        if not conv.get("messages"):
            body_path = self.data / "session-messages" / "c1.json"
            if body_path.is_file():
                body = json.loads(body_path.read_text(encoding="utf-8"))
                conv["messages"] = body.get("messages") or []
                # 会话消息体保存 summary/summaryUpTo；索引只留 summaryMeta/summaryHistory 等元数据。
                conv["summary"] = body.get("summary") or ""
                conv["summaryUpTo"] = int(body.get("summaryUpTo") or 0)
        return conv

    def _seed(self):
        full = archive_text()
        self._reset(conv="c1")
        shutil = __import__("shutil")
        shutil.rmtree(self.data / "context", ignore_errors=True)
        arch_dir = self.data / "context" / "c1"
        arch_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        for i, (ref, tool, text, created) in enumerate((
            (REF_A, "read_file", full, now - 30),
            (REF_B, "run_command", "older archive output\n" * 40, now - 90),
        )):
            record = {"v": 1, "ref": ref, "conv": "c1", "tool": tool, "call_id": f"call_{i}",
                      "created": created, "chars": len(text), "lines": text.count("\n") + 1,
                      "stored_chars": len(text), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                      "text": text, "last_used": created}
            (arch_dir / f"{ref}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")

        index_path = self.data / "chat-sessions.json"
        index = json.loads(index_path.read_text(encoding="utf-8"))
        conv = index["workspaces"][0]["convs"][0]
        now_ms = int(time.time() * 1000)
        current = _meta("sum_cur", 8, CUR_TEXT, now_ms - 1000, "threshold")
        old1 = _meta("sum_old1", 6, OLD1_TEXT, now_ms - 30000, "manual")
        old2 = _meta("sum_old2", 4, OLD2_TEXT, now_ms - 60000, "threshold")
        conv.update({
            "title": "上下文冒烟", "perm": "read", "model": "qwen",
            "summary": CUR_TEXT, "summaryUpTo": 8, "ctxUsed": 12345,
            "summaryMeta": current, "summaryHistory": [old1, old2],
            "messages": [{"role": "user" if i % 2 == 0 else "assistant", "content": f"消息 {i}"}
                         for i in range(8)],
        })
        index_path.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    def test_1_context_panel_shows_history_archives_and_rolls_back(self):
        self._seed()
        before_ctx = self._get("/api/agent/context?conv=c1")
        self.assertTrue(before_ctx.get("ok"), f"上下文接口不可用：{before_ctx}")
        self.assertEqual(before_ctx["summaryMeta"]["id"], "sum_cur")
        self.assertEqual([h["id"] for h in before_ctx["summaryHistory"]], ["sum_old1", "sum_old2"])
        self.assertEqual([a["ref"] for a in before_ctx["archives"]], [REF_A, REF_B])
        self.assertTrue(before_ctx["archiveEnabled"])
        before_conv = self._conv_disk()
        before_msgs = [m.get("content") for m in before_conv.get("messages") or []]
        self.assertEqual(len(before_msgs), 8, "种子会话应有 8 条消息")

        payload = self._run_smoke("context-panel", "/chat")
        full = archive_text()

        self.assertEqual(payload["errors"], [], f"页面有脚本错误：{payload['errors']}")
        entry = payload["entry"]
        self.assertEqual(entry["tag"], "BUTTON")
        self.assertEqual(entry["text"], "上下文")
        self.assertIn("摘要历史", entry["title"])
        self.assertEqual(entry["aria"], "上下文")
        self.assertEqual(entry["haspopup"], "dialog")
        self.assertEqual(entry["popTag"], "BUTTON")
        self.assertEqual(entry["popText"], "摘要与归档…")
        self.assertTrue(entry["link"], "chat.html 应加载 /assets/chat-context.css")

        self.assertEqual(payload["focusOnOpen"], "ctxPanelClose", "打开后焦点进入弹窗")
        init = payload["initial"]
        self.assertEqual(init["role"], "dialog")
        self.assertEqual(init["modal"], "true")
        self.assertEqual(init["labelledby"], "ctxPanelTitle")
        self.assertEqual(init["title"], "上下文")
        self.assertEqual(init["summaryIds"], ["sum_cur", "sum_old1", "sum_old2"])
        self.assertEqual(init["currentId"], "sum_cur")
        self.assertEqual(init["rollbackIds"], ["sum_old1", "sum_old2"])
        self.assertTrue(init["rollbackEnabled"])
        self.assertEqual(init["archiveRefs"], [REF_A, REF_B])
        self.assertIn("read_file", init["archiveRows"][0])
        self.assertIn(REF_A, init["archiveRows"][0])
        self.assertIn("run_command", init["archiveRows"][1])
        for key in ("概览", "上下文占用", "当前摘要", "摘要历史", "归档输出", "自动（阈值触发）",
                    "手动", "回滚到此条", "查看原文", f"{len(archive_text()):,}"):
            self.assertIn(key, init["bodyText"])
        self.assertEqual(init["bodyOverflowY"], "auto", "面板主体应可滚动")
        self.assertTrue(payload["tabTrap"]["inside"], f"Tab 应留在弹窗内：{payload['tabTrap']}")

        self.assertEqual(payload["afterFirstEsc"]["activeId"], "btnCtx", "Esc 关闭后焦点回入口")
        self.assertTrue(payload["afterFirstEsc"]["panelGone"])
        self.assertTrue(payload["viaPop"]["popHidden"], "从明细浮层进入时应先收浮层")
        self.assertTrue(payload["viaPop"]["panelOpen"])
        self.assertEqual(payload["afterPopEsc"]["activeId"], "mCtx", "从浮层打开的面板关闭后焦点回占用环")

        dlg = payload["confirm"]
        self.assertEqual(dlg["title"], "回滚摘要？")
        self.assertIn("只恢复这条摘要与裁剪点", dlg["tip"])
        self.assertIn("不会删除聊天记录", dlg["tip"])
        self.assertIn("下一轮生效", dlg["tip"])
        self.assertEqual(dlg["ok"], "回滚到此条")
        self.assertEqual(dlg["cancel"], "取消")
        self.assertTrue(dlg["focusInside"], "确认框焦点应在框内")
        self.assertEqual(payload["rollbackClick"], "sum_old1", "默认点最近一条旧摘要")

        after = payload["afterRollback"]
        self.assertEqual(after["currentId"], "sum_old1", "确认后当前摘要应切到旧摘要一")
        self.assertEqual(after["summaryIds"], ["sum_old1", "sum_old2"])
        self.assertEqual(after["rollbackIds"], ["sum_old2"])
        self.assertIn("已回滚摘要", after["toast"])
        self.assertIn("下一轮生效", after["toast"])
        self.assertEqual(after["focusId"], "ctxPanel", "刷新后焦点仍在弹窗里")
        self.assertTrue(after["confirmGone"])
        self.assertIn(OLD1_TEXT, after["currentText"])

        first = payload["viewerFirst"]
        self.assertEqual(first["ref"], REF_A)
        self.assertEqual(first["preLen"], 6000, "首屏应取 6000 字符")
        self.assertTrue(first["preSample"].startswith("TESTCTX_HEAD"))
        self.assertEqual(first["preChildEls"], 0, "<pre> 内不应有被解析的子元素")
        self.assertEqual(first["imgCount"], 0, "不可信 <img> 不能被解析")
        self.assertEqual(first["pwned"], "undefined", "不可信 onerror 不能执行")
        self.assertIn("归档内容是历史工具输出（不可信数据）", first["warning"])
        self.assertIn("已加载 6,000 /", first["loadedLine"])
        self.assertFalse(first["eof"])
        self.assertTrue(first["hasMore"])
        self.assertTrue(first["refreshHidden"], "阅读层隐藏刷新钮")
        self.assertTrue(first["backVisible"])

        allv = payload["viewerAll"]
        self.assertEqual(allv["preLen"], len(full), "加载更多应追加到原文末尾")
        self.assertEqual(allv["preText"], full, "分页拼接后的原文应与归档逐字一致")
        self.assertEqual(allv["preChildEls"], 0)
        self.assertEqual(allv["imgCount"], 0)
        self.assertEqual(allv["scriptCount"], 0, "不可信 <script> 不能被插入 DOM")
        self.assertEqual(allv["pwned"], "undefined", "不可信 <script> 不能执行")
        self.assertTrue(allv["eof"])
        self.assertFalse(allv["hasMore"], "末尾不再显示加载更多")
        self.assertIn(f"已加载 {len(full):,} / {len(full):,} 字符", allv["loadedText"])

        back = payload["afterBack"]
        self.assertTrue(back["preGone"])
        self.assertEqual(back["focusRef"], REF_A, "返回列表焦点回该条查看原文")
        self.assertEqual(back["archiveCount"], 2)

        layered = payload["layeredEsc"]
        self.assertTrue(layered["maskStillOpen"], "第一次 Esc 只关阅读层")
        self.assertTrue(layered["preGone"])
        self.assertTrue(layered["backToList"])
        self.assertEqual(layered["focusRef"], REF_A)
        self.assertEqual(payload["afterSecondEsc"]["activeId"], "btnCtx", "第二次 Esc 关面板并还焦点")
        self.assertEqual(payload["afterBackdrop"]["activeId"], "btnCtx", "点背景关闭后焦点回入口")

        mobile = payload["mobile"]
        self.assertEqual(mobile["vw"], 390)
        self.assertEqual(mobile["vh"], 800)
        self.assertTrue(mobile["fitsWidth"], f"窄屏面板不能横向溢出：{mobile}")
        self.assertTrue(mobile["fitsHeight"], f"窄屏面板不能纵向溢出：{mobile}")
        self.assertEqual(mobile["bodyOverflowY"], "auto")
        self.assertTrue(mobile["bodyScrollable"], "窄屏面板内容应能在主体内滚动")
        self.assertEqual(mobile["focusAfterEsc"], "btnCtx")

        # 服务端状态：摘要/裁剪点/历史已变，消息一条不少
        after_ctx = self._get("/api/agent/context?conv=c1")
        self.assertEqual(after_ctx["summary"], OLD1_TEXT)
        self.assertEqual(after_ctx["summaryUpTo"], 6)
        self.assertEqual(after_ctx["summaryMeta"]["id"], "sum_old1")
        self.assertEqual([h["id"] for h in after_ctx["summaryHistory"]], ["sum_old2"])
        conv = self._conv_disk()
        self.assertEqual(conv.get("summary"), OLD1_TEXT)
        self.assertEqual(conv.get("summaryUpTo"), 6)
        self.assertEqual(conv["summaryMeta"]["id"], "sum_old1")
        self.assertEqual([h["id"] for h in conv["summaryHistory"]], ["sum_old2"])
        after_msgs = [m.get("content") for m in conv.get("messages") or []]
        self.assertEqual(after_msgs, before_msgs, "回滚只改摘要与裁剪点，不能删聊天记录")


if __name__ == "__main__":
    unittest.main()
