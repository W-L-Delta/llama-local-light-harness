# -*- coding: utf-8 -*-
"""示例配置的默认值守卫。

这些值会被新用户直接继承，错了就是「装完就踩坑」，所以用静态断言钉住。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))


class ExampleConfTest(unittest.TestCase):
    def setUp(self):
        self.src = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")

    def test_reasoning_budget_default_is_unlimited(self):
        """512 会把 Qwen4 的长思考强制截断（审计 §11.4 / P2 默认值问题）。"""
        # W2-11：默认值由启动器统一发（think_max_tok=0 -> -1），示例 conf 不再重复
        self.assertNotIn("--reasoning-budget", self.src)


    def test_workspace_is_platform_neutral(self):
        """示例配置不能写死 Windows 路径：Linux 首启会提示「配置里是 Windows 路径」
        （审计 Q8）。留空由安装器写入各自平台的路径。"""
        import config
        from unittest import mock

        old = config.CONF
        config.CONF = ROOT / "scripts" / "llama.conf.example.ini"
        try:
            values = config.parse_conf()
        finally:
            config.CONF = old
        self.assertEqual(values["tools"].get("workspace", ""), "")


if __name__ == "__main__":
    unittest.main()
