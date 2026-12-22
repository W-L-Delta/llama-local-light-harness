# -*- coding: utf-8 -*-
"""守卫：昵称/头像只用于显示，不能进入模型上下文。

- buildSystem 只拼模型提示词、自定义系统提示词、工作区
- 发送/工具模块不引用 userName/userAvatar
- toApiMessage 只取 content/images/tool_calls
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "web" / "assets" / "chat"


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def between(text, start_marker, end_marker):
    a = text.index(start_marker)
    b = text.index(end_marker, a)
    return text[a:b]


class ProfileDisplayOnlyTest(unittest.TestCase):
    def test_send_and_tools_do_not_reference_profile(self):
        for name in ("send.js", "tools.js"):
            text = read(name)
            self.assertNotIn("settings.userName", text, name)
            self.assertNotIn("settings.userAvatar", text, name)

    def test_build_system_has_no_profile(self):
        # 摘要整块已拆到 summarize.js，buildSystem 的结束边界改用下面的 autoTitle
        body = between(read("send.js"), "async function buildSystem(", "function autoTitle")
        self.assertNotIn("settings.userName", body)
        self.assertNotIn("settings.userAvatar", body)
        self.assertIn("state.settings.system", body)

    def test_to_api_message_has_no_profile(self):
        # 渲染已拆成 render-sidebar / render-ctx / render-meta / render-msg；toApiMessage 在 render-meta.js
        body = between(read("render-meta.js"), "function toApiMessage", "// ---- 显式导出")
        self.assertNotIn("userName", body)
        self.assertNotIn("userAvatar", body)
        self.assertIn("m.content", body)

    def test_workspace_path_is_not_embedded(self):
        # 约定：系统提示里不再写工作区绝对路径。文件工具只用相对路径，
        # shell 的 cwd 就是工作区（需要绝对路径时模型可以 Get-Location）。
        body = between(read("send.js"), "async function buildSystem(", "function autoTitle")
        self.assertNotIn("沙箱根", body)
        self.assertNotIn("文件工具的工作区", body)
        self.assertNotIn("复述工作区路径", body)
        self.assertIn('convPerm() !== "off"', body)   # 工具关闭时不注入工作区提示

    def test_listing_hint_still_says_not_to_volunteer(self):
        body = between(read("send.js"), "async function buildSystem(", "function autoTitle")
        self.assertIn("不要主动罗列", body)


if __name__ == "__main__":
    unittest.main()
