# -*- coding: utf-8 -*-
"""C 迁移阶段 0：`panel/agent/prompt.py` 与浏览器控制面的**逐字节等价**测试。

golden 来自 `scripts/dev/record_prompt_fixtures.cjs`：它用 node + vm 直接加载
`send.js` / `render-msg.js` / `pure.js` / `tools.js`，把当前行为录进
`tests/fixtures/agent/prompt/*.json`。所以这个测试的意义是：

    「prompt.py 与今天的浏览器控制面，在同样输入下产出同样的字符串」

不是"我觉得应该这样"。要改行为，先改 fixture（重录）并说明为什么。

覆盖：
- `build_system`：模型/提问提示词组合 × 权限四档、工作区备注三种形态、显式接管三种形态（40 例）
- `assemble`：system/摘要/权限提醒/裁剪点/中断/失败/工具轮次/图片/本轮提醒（14 例）
- `permission_signature` + `permission_notice`：权限升降、工具增删、首次为空（12 例）
"""

import ast
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import prompt  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "agent" / "prompt"

# 用例数量写死：fixture 被静默删掉几条时这里必须红（否则"覆盖变少"没人发现）
EXPECTED_COUNTS = {
    "system_prompts.json": 16,
    "system_workspace.json": 12,
    "system_override.json": 12,
    "messages.json": 14,
    "notices.json": 12,
}


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FixtureInventoryCase(unittest.TestCase):
    """fixture 自身的完整性。"""

    def test_files_present(self):
        self.assertTrue(FIXTURES.is_dir(), "tests/fixtures/agent/prompt/ 不见了；先跑录制器")
        found = sorted(p.name for p in FIXTURES.glob("*.json"))
        self.assertEqual(found, sorted(EXPECTED_COUNTS))

    def test_case_counts(self):
        for name, expected in EXPECTED_COUNTS.items():
            data = load(name)
            self.assertEqual(data["version"], 1, f"{name}: version")
            self.assertEqual(len(data["cases"]), expected, f"{name}: 用例数变了")
            names = [c["name"] for c in data["cases"]]
            self.assertEqual(len(names), len(set(names)), f"{name}: 用例名有重复")


class BuildSystemCase(unittest.TestCase):
    """`build_system()` 对 golden 的逐字节复现。"""

    def _check(self, name):
        data = load(name)
        for case in data["cases"]:
            with self.subTest(file=name, case=case["name"]):
                inp = prompt.PromptInput(**case["input"])
                self.assertEqual(prompt.build_system(inp), case["expect"]["system"])

    def test_system_prompts(self):
        self._check("system_prompts.json")

    def test_system_workspace(self):
        self._check("system_workspace.json")

    def test_system_override(self):
        self._check("system_override.json")

    def test_ignore_override_falls_back_to_builtin(self):
        """设置页预览必须忽略接管，否则"填入当前内容"会把接管文本填回自己。"""
        inp = prompt.PromptInput(model_prompt="你是助手。", sys_override=True,
                                 sys_override_text="接管文本")
        self.assertEqual(prompt.build_system(inp), "接管文本")
        self.assertEqual(prompt.build_system(inp, ignore_override=True), "你是助手。")

    def test_empty_system_is_legal(self):
        """read 权限 + 无自定义提示 + 无工作区备注 → 空串，不要为了非空硬塞内容。"""
        self.assertEqual(prompt.build_system(prompt.PromptInput(perm="read")), "")

    def test_write_permissions_add_no_chapter_hint(self):
        """写权限不再追加长文分章提示，system 只保留操作者配置的提示词。"""
        for perm in ("write", "full"):
            with self.subTest(perm=perm):
                inp = prompt.PromptInput(model_prompt=" 你是助手。 ", perm=perm)
                self.assertEqual(inp.model_prompt, " 你是助手。 ")
                self.assertEqual(prompt.build_system(inp), "你是助手。")


class AssembleCase(unittest.TestCase):
    """`assemble()` 对 golden 的逐字节复现。"""

    def test_messages(self):
        for case in load("messages.json")["cases"]:
            with self.subTest(case=case["name"]):
                self.assertEqual(prompt.assemble(**case["input"]), case["expect"]["messages"])

    def test_cut_clamps_bad_values(self):
        hist = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
        self.assertEqual(prompt.ctx_cut(hist, -5), 0)
        self.assertEqual(prompt.ctx_cut(hist, 99), 2)
        self.assertEqual(prompt.ctx_cut(hist, None), 0)
        self.assertEqual(prompt.ctx_cut(hist, "3"), 2)
        # 夹到 len 之后 slice(len) 就是空历史 —— 和 JS 的 slice(ctxCut()) 完全一致
        self.assertEqual(prompt.assemble(history=hist, summary_up_to=99), [])
        self.assertEqual(prompt.assemble(history=hist, summary_up_to=1), [
            {"role": "assistant", "content": "b"},
        ])

    def test_failure_reason_keeps_200_chars(self):
        long_failure = "x" * 300
        out = prompt.to_api_message(
            {"role": "assistant", "content": "", "failed": True, "failure": long_failure})
        self.assertEqual(out["content"], prompt.FAILED_NOTE_PREFIX + "x" * 200 + prompt.FAILED_NOTE_SUFFIX)

    def test_tool_message_keeps_call_id_and_drops_name(self):
        out = prompt.to_api_message({"role": "tool", "tool_call_id": "c1", "name": "read", "content": "ok"})
        self.assertEqual(out, {"role": "tool", "tool_call_id": "c1", "content": "ok"})

    def test_turn_msgs_are_appended_verbatim(self):
        msgs = prompt.assemble(
            system="s", history=[{"role": "user", "content": "q"}],
            turn_msgs=[{"role": "user", "content": "【系统提醒】别再调工具"}],
        )
        self.assertEqual(msgs[-1], {"role": "user", "content": "【系统提醒】别再调工具"})
        self.assertEqual([m["role"] for m in msgs], ["system", "user", "user"])

    def test_only_one_system_message(self):
        msgs = prompt.assemble(system="甲", summary="乙", perm_note="丙",
                               history=[{"role": "user", "content": "q"}])
        self.assertEqual([m["role"] for m in msgs].count("system"), 1)
        self.assertEqual(msgs[0]["content"], "甲\n\n【较早对话的摘要】\n乙\n\n丙")


class PermissionNoticeCase(unittest.TestCase):
    """权限签名与提醒文案。"""

    def test_signatures_and_notices(self):
        for case in load("notices.json")["cases"]:
            with self.subTest(case=case["name"]):
                inp = case["input"]
                prev = inp["prev"]
                next_ = inp["next"]
                prev_sig = "" if prev is None else prompt.permission_signature(prev["perm"], prev["tools"])
                next_sig = prompt.permission_signature(next_["perm"], next_["tools"])
                self.assertEqual(prev_sig, case["expect"]["prev_signature"])
                self.assertEqual(next_sig, case["expect"]["next_signature"])
                self.assertEqual(prompt.permission_notice(prev_sig, next_sig), case["expect"]["notice"])

    def test_signature_sorts_tool_names(self):
        a = prompt.permission_signature("read", ["read", "glob", "list"])
        b = prompt.permission_signature("read", ["list", "read", "glob"])
        self.assertEqual(a, b)
        self.assertEqual(a, '{"perm":"read","tools":["glob","list","read"]}')
        self.assertEqual(
            prompt.permission_signature("read", ["read"], versions={"catalog": "1"}),
            '{"perm":"read","tools":["read"],"versions":{"catalog":"1"}}')

    def test_bad_json_is_silent(self):
        self.assertEqual(prompt.permission_notice("", '{"perm":"read","tools":[]}'), "")
        self.assertEqual(prompt.permission_notice("{not json", "{not json"), "")
        self.assertEqual(prompt.permission_notice("5", "6"), "")

    def test_legacy_array_shape_still_works(self):
        """老版本把 [perm, tools] 数组塞进来过——桥接必须兼容，且只报工具差异。"""
        self.assertEqual(prompt.permission_notice('["read",["read"]]', '["write",["read"]]'), "")
        added = prompt.permission_notice('["read",["read"]]', '["write",["read","write"]]')
        self.assertIn("新增可用工具：write", added)
        self.assertNotIn("权限", added)


class ImageRefCase(unittest.TestCase):
    def test_attachment_ids_are_resolved_only_for_request(self):
        message = {
            "role": "user", "content": "看图",
            "attachment_ids": ["a" * 16],
            "images": ["/api/agent/attachment?id=" + "a" * 16],
        }
        out = prompt.to_api_message(message, lambda ident: "data:image/png;base64,AA")
        self.assertEqual(out["content"][0], {"type": "text", "text": "看图"})
        self.assertEqual(out["content"][1]["image_url"]["url"], "data:image/png;base64,AA")

    def test_legacy_data_url_still_works(self):
        out = prompt.to_api_message({"role": "user", "content": None, "images": ["data:image/png;base64,AA"]})
        self.assertEqual(out["content"], [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}])

    def test_assemble_keeps_only_recent_two_images(self):
        ids = ["a" * 16, "b" * 16, "c" * 16]
        history = [{"role": "user", "content": f"图{i}", "attachment_ids": [ident]}
                   for i, ident in enumerate(ids)]
        out = prompt.assemble(history=history, image_resolver=lambda x: "data:image/png;base64,AA")
        self.assertEqual([m["role"] for m in out], ["user", "user", "user"])
        self.assertTrue(all("image_url" not in str(p) for p in out[0]["content"]))
        self.assertIn("图片已省略", str(out[0]["content"]))
        self.assertEqual(sum(1 for m in out for p in (m["content"] if isinstance(m["content"], list) else [])
                             if p.get("type") == "image_url"), 2)
        self.assertIn("attachment_ids", history[0])

    def test_assemble_does_not_slim_without_resolver(self):
        history = [{"role": "user", "content": f"图{i}", "attachment_ids": [chr(97 + i) * 16]}
                   for i in range(3)]
        out = prompt.assemble(history=history)
        self.assertEqual([m["content"] for m in out], [f"图{i}" for i in range(3)])

    def test_assemble_clears_legacy_images_when_attachment_ids_omitted(self):
        ids = ["a" * 16, "b" * 16, "c" * 16]
        history = [{"role": "user", "content": f"图{i}", "attachment_ids": [ident],
                    "images": ["/api/agent/attachment?id=" + ident]}
                   for i, ident in enumerate(ids)]
        out = prompt.assemble(
            history=history, image_resolver=lambda ident: "data:image/png;base64,AA")
        self.assertIsInstance(out[0]["content"], str)
        self.assertIn("图片已省略", out[0]["content"])
        self.assertNotIn("attachment?id=", str(out[0]))
        self.assertEqual(
            sum(1 for m in out
                for p in (m["content"] if isinstance(m["content"], list) else [])
                if p.get("type") == "image_url"), 2)

    def test_assemble_slims_legacy_images_keep_latest_two(self):
        urls = ["data:image/png;base64,AA", "data:image/png;base64,BB",
                "data:image/png;base64,CC"]
        history = [{"role": "user", "content": f"图{i}", "images": [url]}
                   for i, url in enumerate(urls)]
        out = prompt.assemble(history=history, image_resolver=lambda ident: ident)
        self.assertIn("图片已省略", str(out[0]["content"]))
        self.assertEqual(
            sum(1 for m in out
                for p in (m["content"] if isinstance(m["content"], list) else [])
                if p.get("type") == "image_url"), 2)
        self.assertEqual(history[0]["images"], [urls[0]])

    def test_assemble_duplicate_attachment_ids_count_rows_not_set(self):
        history = [
            {"role": "user", "content": "图0", "attachment_ids": ["a" * 16]},
            {"role": "user", "content": "图1", "attachment_ids": ["a" * 16]},
            {"role": "user", "content": "图2", "attachment_ids": ["b" * 16]},
        ]
        out = prompt.assemble(
            history=history, image_resolver=lambda ident: "data:image/png;base64,AA")
        self.assertIn("图片已省略", str(out[0]["content"]))
        self.assertNotIn("图片已省略", str(out[1]["content"]))
        self.assertEqual(
            sum(1 for m in out
                for p in (m["content"] if isinstance(m["content"], list) else [])
                if p.get("type") == "image_url"), 2)


class TextShapeCase(unittest.TestCase):
    """`sanitize_answer` / `cap_reasoning`：与旧 pure.js 的文本整形一致（前端旧函数已删，现以本实现为准）。"""

    def test_sanitize_strips_leading_think(self):
        self.assertEqual(prompt.sanitize_answer("</think> 答案"), "答案")
        self.assertEqual(prompt.sanitize_answer("<think>"), "")
        self.assertEqual(prompt.sanitize_answer("<THINK>大写也能剥"), "大写也能剥")

    def test_sanitize_only_strips_leading_tags(self):
        # 只处理开头，正文里的 think 标签不动（JS 的正则锚在 ^）
        self.assertEqual(prompt.sanitize_answer("<think>想</think>答案"), "想</think>答案")
        self.assertEqual(prompt.sanitize_answer("答案</think>"), "答案</think>")

    def test_sanitize_strips_leading_whitespace(self):
        self.assertEqual(prompt.sanitize_answer("   答案"), "答案")

    def test_cap_reasoning(self):
        self.assertEqual(prompt.cap_reasoning("短"), "短")
        long_text = "x" * (prompt.MAX_REASONING + 5)
        out = prompt.cap_reasoning(long_text)
        self.assertEqual(len(out), prompt.MAX_REASONING + len(prompt.REASONING_TRUNCATE_NOTE))
        self.assertTrue(out.endswith(prompt.REASONING_TRUNCATE_NOTE))


class AttachFilesCase(unittest.TestCase):
    """文本附件拼装必须与旧 `events-input.js` 的 fence()/CODE_LANG 逐字一致（前端旧表已删）。"""

    def test_format_matches_old_path(self):
        out = prompt.attach_files("看这个", [{"name": "a.py", "text": "print(1)\n"}])
        self.assertEqual(out, "看这个\n\n【附件：a.py】\n```python\nprint(1)\n```")

    def test_unknown_ext_has_no_lang(self):
        # 空正文时仍然先拼 "\n\n"（旧路径就是 content += …，不特殊处理空串）
        out = prompt.attach_files("", [{"name": "a.xyz", "text": "x"}])
        self.assertEqual(out, "\n\n【附件：a.xyz】\n```\nx\n```")

    def test_no_ext_has_no_lang(self):
        out = prompt.attach_files("", [{"name": "README", "text": "x"}])
        self.assertIn("```\nx\n```", out)

    def test_trailing_newlines_trimmed(self):
        # 旧 JS 是 body.replace(/\n$/, "")：只去掉**一个**末尾换行。
        out = prompt.attach_files("", [{"name": "a.txt", "text": "x\n\n\n"}])
        self.assertTrue(out.endswith("```\nx\n\n\n```"), out)

    def test_backticks_are_neutralised(self):
        out = prompt.attach_files("", [{"name": "a.txt", "text": "x```y"}])
        self.assertIn(prompt.FENCE_REPLACEMENT, out)
        self.assertEqual(out.count("```"), 2, "正文里的围栏要换掉，否则会提前闭合")

    def test_multiple_files_keep_order(self):
        out = prompt.attach_files("", [{"name": "1.py", "text": "a"},
                                       {"name": "2.py", "text": "b"}])
        self.assertLess(out.index("1.py"), out.index("2.py"))

    def test_too_many_files_truncated(self):
        files = [{"name": f"{i}.txt", "text": "x"} for i in range(prompt.MAX_FILES + 3)]
        out = prompt.attach_files("", files)
        self.assertEqual(out.count("【附件："), prompt.MAX_FILES)

    def test_oversize_file_raises(self):
        with self.assertRaises(ValueError):
            prompt.attach_files("", [{"name": "big.txt",
                                      "text": "x" * (prompt.MAX_FILE_BYTES + 1)}])

    def test_non_string_text_is_ignored(self):
        out = prompt.attach_files("hi", [{"name": "a.txt", "text": None}])
        self.assertTrue(out.startswith("hi"))
        self.assertIn("```", out)


class PurityCase(unittest.TestCase):
    """prompt.py 是纯函数模块：不 IO，也不 import 面板其它模块。"""

    def test_imports_are_minimal(self):
        tree = ast.parse((ROOT / "panel" / "agent" / "prompt.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertLessEqual(imported, {"json", "dataclasses", "typing", "__future__"})

    def test_no_io_calls(self):
        src = (ROOT / "panel" / "agent" / "prompt.py").read_text(encoding="utf-8")
        for bad in ("open(", "urlopen", "requests.", "socket.", "Path(", "os.environ"):
            self.assertNotIn(bad, src, f"prompt.py 不该出现 {bad}")


if __name__ == "__main__":
    unittest.main()
