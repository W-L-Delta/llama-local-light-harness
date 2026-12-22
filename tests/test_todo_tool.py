# -*- coding: utf-8 -*-
"""todo 工具：按会话隔离、set/list、非法输入拒绝。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
from core import todo  # noqa: E402


class TodoStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="todos-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        p = mock.patch.object(todo, "_DIR", self.tmp)
        p.start(); self.addCleanup(p.stop)

    def test_set_then_list(self):
        todo.apply_action("c1", "set", [{"text": "读文档", "done": True}, {"text": "改代码"}])
        out = todo.apply_action("c1", "list")
        self.assertIn("[x] 读文档", out["output"])
        self.assertIn("[ ] 改代码", out["output"])
        self.assertIn("1/2 完成", out["output"])

    def test_repeating_the_same_list_does_not_look_like_progress(self):
        """同一份清单再 set 一次要明确说"没变化"，否则弱模型会以为没写进去、反复调用。

        实测过：一个回合里模型连续 set 了三遍同一项，白吃工具步数。
        """
        first = todo.apply_action("c1", "set", [{"text": "配置 SSH 转发"}])
        again = todo.apply_action("c1", "set", [{"text": "配置 SSH 转发"}])
        self.assertEqual(again["version"], first["version"], "内容没变就不该涨版本")
        self.assertIn("未变化", again["output"])
        self.assertIn("不用重复设置", again["output"])
        self.assertNotIn("已更新", again["output"])
        # 真改了还是要更新
        changed = todo.apply_action("c1", "set", [{"text": "配置 SSH 转发", "done": True}])
        self.assertIn("已更新", changed["output"])
        self.assertGreater(changed["version"], first["version"])

    def test_conversations_are_isolated(self):
        todo.apply_action("c1", "set", [{"text": "A"}])
        todo.apply_action("c2", "set", [{"text": "B"}])
        self.assertIn("A", todo.apply_action("c1", "list")["output"])
        self.assertIn("B", todo.apply_action("c2", "list")["output"])
        self.assertNotIn("B", todo.apply_action("c1", "list")["output"])

    def test_invalid_inputs_rejected(self):
        for bad in (None, "x", [{"done": True}], [{"text": "x" * 400}],
                    [{"text": "ok"}] * (todo.MAX_ITEMS + 1)):
            with self.assertRaises(todo.TodoError):
                todo.apply_action("c", "set", bad)
        with self.assertRaises(todo.TodoError):
            todo.apply_action("c", "clear")

    def test_tool_level_and_registry(self):
        self.assertEqual(tools.TOOL_KIND.get("todo_write"), "read")
        self.assertIn("todo_write", [t["name"] for t in tools.TOOLS])
        self.assertFalse(next(t for t in tools.TOOLS if t["name"] == "todo_write")["approval"])

    def test_run_uses_conv(self):
        with mock.patch.object(todo, "_DIR", self.tmp):
            r1 = tools.run("todo_write", {"action": "set", "items": [{"text": "x"}], "_conv": "conv-a"},
                           "read", str(self.tmp))
            r2 = tools.run("todo_write", {"action": "list", "_conv": "conv-b"}, "read", str(self.tmp))
        self.assertTrue(r1["ok"])
        self.assertIn("清单为空", r2["output"])

    def test_path_traversal_is_neutralised(self):
        raw = "../../etc/passwd"
        p = todo.path_of(raw)
        self.assertEqual(p.parent, self.tmp, "不能跑出数据目录")
        self.assertNotIn("/", p.name)
        self.assertNotIn("\\", p.name)
        self.assertTrue(p.name.endswith(".json"))

    def test_empty_conversation_is_rejected(self):
        with self.assertRaises(todo.TodoError):
            todo.apply_action("", "set", [{"text": "x"}])

    def test_corrupt_file_is_backed_up_and_reported(self):
        todo.path_of("c9").parent.mkdir(parents=True, exist_ok=True)
        todo.path_of("c9").write_text("{not json", encoding="utf-8")
        with self.assertRaises(todo.TodoError) as ctx:
            todo.apply_action("c9", "list")
        self.assertIn("损坏", str(ctx.exception))
        self.assertTrue(list(self.tmp.glob("*.bad-*")), "应留下 .bad 备份")

    def test_version_conflict_is_rejected(self):
        first = todo.apply_action("c1", "set", [{"text": "a"}])
        self.assertEqual(first["version"], 1)
        with self.assertRaises(todo.TodoError):
            todo.apply_action("c1", "set", [{"text": "b"}], base_version=0)
        ok = todo.apply_action("c1", "set", [{"text": "b"}], base_version=1)
        self.assertEqual(ok["version"], 2)


if __name__ == "__main__":
    unittest.main()
