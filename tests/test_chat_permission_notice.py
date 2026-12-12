# -*- coding: utf-8 -*-
"""权限变更提醒（W2 权限提醒）的回归守卫。

历史 bug：`tools.js` 把签名数组 `[perm, tools]` 直接传给 `permissionNotice()`，
函数按对象读 `prev.perm` / `prev.tools`，两边都是 undefined → 永远判成「无变化」，
模型收不到权限变更。现在签名是 `{perm, tools}`，并且经过
`permissionNoticeFromSignatures` 归一化（兼容旧数组格式）。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "permission_notice.test.cjs"
PURE = ROOT / "web" / "assets" / "chat" / "pure.js"
TOOLS = ROOT / "web" / "assets" / "chat" / "tools.js"


class PermissionNoticeTest(unittest.TestCase):
    def test_files_exist(self):
        self.assertTrue(PURE.exists())
        self.assertTrue(TOOLS.exists())
        self.assertTrue(SCRIPT.exists())

    def test_notice_checks(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过权限提醒测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(proc.returncode, 0,
                         f"权限提醒测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)

    def test_tools_go_through_the_signature_bridge(self):
        # 阶段 4：权限提醒的判定与文案都在服务端（prompt.permission_notice）
        tools = TOOLS.read_text(encoding="utf-8")
        self.assertNotIn("permissionSignature", tools, "浏览器不该再算签名")
        prompt = (ROOT / "panel" / "agent" / "prompt.py").read_text(encoding="utf-8")
        self.assertIn("def permission_signature(", prompt)
        self.assertIn("def permission_notice(", prompt)

    def test_pure_exports_the_bridge(self):
        pure = PURE.read_text(encoding="utf-8")
        self.assertIn("function permissionNoticeFromSignatures(prevSig, nextSig)", pure)
        self.assertIn("window.permissionNoticeFromSignatures = permissionNoticeFromSignatures;", pure)


if __name__ == "__main__":
    unittest.main()
