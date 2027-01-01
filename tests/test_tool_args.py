# -*- coding: utf-8 -*-
"""工具参数静态预检（免询问配额前）的行为级单测。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.tool_args import static_arg_error  # noqa: E402


class StaticArgErrorTest(unittest.TestCase):
    params = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "action": {"type": "string", "enum": ["set", "list"]},
            "limit": {"type": "integer"},
        },
        "required": ["path"],
    }

    def test_required_key_must_exist_and_not_be_none(self):
        self.assertIn("缺少必填参数：path", static_arg_error(self.params, {}))
        self.assertIn("缺少必填参数：path",
                      static_arg_error(self.params, {"path": None}))
        self.assertEqual(static_arg_error(self.params, {"path": "a"}), "")

    def test_enum_value_must_be_allowed(self):
        self.assertEqual(static_arg_error(
            self.params, {"path": "a", "action": "set"}), "")
        self.assertIn("action", static_arg_error(
            self.params, {"path": "a", "action": "bogus"}))

    def test_missing_or_unknown_optional_and_schema_shape(self):
        self.assertEqual(static_arg_error(None, {}), "")
        self.assertEqual(static_arg_error([], {}), "")
        self.assertEqual(static_arg_error({}, {"anything": 1}), "")
        self.assertEqual(static_arg_error(self.params, ["not-a-map"]),
                         "参数必须是对象")
        # 未在 schema 声明的额外键不在这里判错，由工具 handler 决定
        self.assertEqual(static_arg_error(self.params, {"path": "a", "x": 1}), "")
        # 只做顶层检查，不递归校验整数类型（handler 自行处理）
        self.assertEqual(static_arg_error(
            self.params, {"path": "a", "limit": "10"}), "")


if __name__ == "__main__":
    unittest.main()
