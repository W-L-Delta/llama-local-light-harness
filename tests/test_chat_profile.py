# -*- coding: utf-8 -*-
"""守卫：用户名字/头像只用于显示，不能进入模型上下文。

- buildSystem 只拼模型提示词、用户系统提示词、工作区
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
        # 渲染已拆成 render-sidebar / render-ctx / render-msg；toApiMessage 在 render-msg.js
        body = between(read("render-msg.js"), "function toApiMessage", "function renderChat")
        self.assertNotIn("userName", body)
        self.assertNotIn("userAvatar", body)
        self.assertIn("m.content", body)

    def test_workspace_prompt_tells_model_not_to_echo(self):
        # 用户反馈：模型回答前先把工作区路径报一遍。提示词里要明确禁止复述。
        body = between(read("send.js"), "async function buildSystem(", "function autoTitle")
        self.assertIn("不要在回答里主动复述工作区路径", body)
        self.assertNotIn("当前工作区目录（也是文件工具的沙箱根）", body)


if __name__ == "__main__":
    unittest.main()
