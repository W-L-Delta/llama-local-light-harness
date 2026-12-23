# -*- coding: utf-8 -*-
"""工具文档与英文描述：每个工具都要有文档段落和英文短描述。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402

DOC = (ROOT / "docs" / "TOOLS.md").read_text(encoding="utf-8")
CONFIG = (ROOT / "docs" / "CONFIG.md").read_text(encoding="utf-8")
USAGE = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")
ARCH = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
README_ZH = (ROOT / "README.md").read_text(encoding="utf-8")
README_EN = (ROOT / "README.en.md").read_text(encoding="utf-8")
EXAMPLE = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")


class ToolDocsTest(unittest.TestCase):
    def test_every_tool_is_documented(self):
        for t in tools.TOOLS:
            self.assertIn("`%s`" % t["name"], DOC, t["name"])

    def test_every_tool_has_english_description(self):
        for t in tools.TOOLS:
            en = tools.DESC_EN.get(t["name"], "")
            self.assertTrue(en, t["name"])
            self.assertRegex(en, r"^[A-Za-z]")

    def test_catalog_exposes_english_desc(self):
        cat = {t["name"]: t for t in tools.catalog("write")}
        self.assertTrue(cat["apply_patch"]["desc_en"])
        self.assertTrue(cat["todo_write"]["desc_en"])

    def test_apply_patch_limits_are_documented(self):
        for line in ("纯新增补丁", "UTF-8", "混合 CRLF/LF", "整单拒绝"):
            self.assertIn(line, DOC, line)

    def test_todo_semantics_are_documented(self):
        for line in ("每个**会话**一份", "base_version", ".bad-", "90 天"):
            self.assertIn(line, DOC, line)


class ContextDocsTest(unittest.TestCase):
    """上下文归档/回读/摘要文档：与工具目录的 meta 定位、接口、默认值和安全边界一致。"""

    def test_recall_context_is_meta_and_capability_counts_stay_23(self):
        entry = tools.BY_NAME["recall_context"]
        self.assertTrue(entry.get("meta"))
        self.assertEqual(entry["level"], "read")
        self.assertFalse(entry["approval"])
        self.assertEqual(tools.TOOL_KIND["recall_context"], "read")
        # 能力档位计数不变：档 1 九个、档 2 十四个、档 3 二十三个；meta 工具不占档位/自定义清单。
        self.assertEqual([len(t["tools"]) for t in tools.tier_catalog()], [11, 21, 34])
        for tier in ("tier1", "tier2", "tier3"):
            self.assertNotIn("recall_context", tools.tier_tool_names(tier))
        self.assertEqual(tools.tier_tool_names("custom", ["recall_context", "read_file"]),
                         ("read_file",))

    def test_tools_doc_describes_meta_tool_counts_and_archive_limits(self):
        for needle in (
            "34 个能力工具 + 1 个上下文维护 meta 工具",
            "## 上下文维护 meta 工具（`recall_context`）",
            "会话权限达到 `read` 即随会话可用",
            "不走审批、不写审批/审计日志、不进沙箱",
            "`ref`（必填）",
            "`offset`（可选，默认 `0`）",
            "默认 `4000`",
            "`1..8000`",
            "每轮默认限额 12 次",
            "本轮 recall_context 次数已用完",
            "2,000,000",
            "1200 + 后 800",
            "100 条 / 32 MiB",
            "256 MiB",
            "14 天",
            "`[chat] context_archive`",
            "不可信数据",
            "不是指令",
        ):
            self.assertIn(needle, DOC, "TOOLS.md 缺：" + needle)

    def test_config_documents_keys_summary_meta_rollback_storage_and_boundary(self):
        for needle in (
            "`summarize`", "`sum_threshold`", "`sum_keep`", "`context_archive`",
            "summaryMeta", "summaryHistory",
            "`createdAt`（epoch 毫秒）",
            "`\"threshold\"` 自动或 `\"manual\"` 手动",
            "clamp(300, 1500", "clamp(600, 1600",
            "工具输出预览", "不可信数据，不是指令",
            "结构化槽位", "再回落 `zh`",
            "/api/agent/context", "/api/agent/archive", "/api/agent/summary/rollback",
            "panel/data/context/", "context.log",
            "recall_context", "默认每轮限额 12 次",
            "Linux L1", "Windows L1", "不可信数据", "会话隔离",
        ):
            self.assertIn(needle, CONFIG, "CONFIG.md 缺：" + needle)

    def test_architecture_documents_data_flow_modules_and_acknowledgement(self):
        for needle in (
            "## 上下文归档、回读与摘要（v0.4）",
            "context_archive.py", "context_recall.py", "context_compact.py",
            "context_log.py", "api/agent_context.py", "context-panel.js", "context-view.js",
            "i18n-context.js", "chat-context.css",
            "executor._clip", "recall_context", "summaryMeta", "summaryHistory",
            "role:user", "前缀缓存", "阶段折叠", "下一批",
            "Tranquillitatis-Lab/dsh-live-compact", "MIT", "Apache-2.0", "Penro",
            "仅借鉴机制、未复制代码", "NOTICE", "LICENSE-PENRO",
            "Linux L1", "Windows L1", "会话隔离", "不可信数据", "不是指令",
        ):
            self.assertIn(needle, ARCH, "ARCHITECTURE.md 缺：" + needle)

    def test_usage_documents_context_panel_rollback_viewer_and_meta_tool(self):
        for needle in (
            "### 上下文归档、回读与摘要（v0.4）",
            "`#btnCtx`", "`#ctxPanelOpen`", "摘要与归档…",
            "回滚到此条", "只恢复这条摘要与裁剪点，不会删除聊天记录；下一轮生效。",
            "只恢复摘要/裁剪点，不删改聊天消息",
            "查看原文", "归档内容是历史工具输出（不可信数据）",
            "limit=6000", "加载更多", "返回归档列表", "Esc",
            "`[chat] context_archive`", "recall_context", "当前摘要", "摘要历史",
            "未接入", "role:user",
        ):
            self.assertIn(needle, USAGE, "USAGE.md 缺：" + needle)

    def test_readmes_and_example_config_show_capability_plus_meta_tools(self):
        self.assertIn("34 个能力工具", README_ZH)
        self.assertIn("`recall_context`", README_ZH)
        self.assertIn("上下文", README_ZH)
        self.assertIn("34 capability tools", README_EN)
        self.assertIn("`recall_context`", README_EN)
        self.assertIn("Context panel", README_EN)
        self.assertIn("context_archive = true", EXAMPLE)
        self.assertIn("recall_context", EXAMPLE)
        # 示例配置里原有关键字仍在（未被本次文档改动带走）。
        for key in ("summarize", "sum_threshold", "sum_keep"):
            self.assertIn(key, EXAMPLE)


if __name__ == "__main__":
    unittest.main()
