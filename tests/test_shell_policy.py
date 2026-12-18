# -*- coding: utf-8 -*-
"""D 尾巴的回归：shell 命令/目录白名单（默认不启用，配了才拦）。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import shellguard  # noqa: E402


class ParseAllowTest(unittest.TestCase):
    def test_empty_means_no_limit(self):
        self.assertEqual(shellguard.parse_allow(""), [])
        self.assertEqual(shellguard.parse_allow(None), [])
        self.assertEqual(shellguard.parse_allow("   "), [])

    def test_comma_and_semicolon(self):
        self.assertEqual(shellguard.parse_allow("git, ls;python"), ["git", "ls", "python"])

    def test_quotes_stripped(self):
        self.assertEqual(shellguard.parse_allow('"git", \'ls\''), ["git", "ls"])

    def test_paths_with_spaces_survive(self):
        # Windows 路径带空格：不能按空白拆
        got = shellguard.parse_allow(r"C:\Program Files\Git, D:\work dir")
        self.assertEqual(got, [r"C:\Program Files\Git", r"D:\work dir"])


class CommandProgramsTest(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(shellguard.command_programs("git status"), ["git"])

    def test_full_path_and_suffix(self):
        self.assertEqual(
            shellguard.command_programs(r'"C:\Program Files\Git\git.exe" status'),
            ["git"],
        )
        self.assertEqual(shellguard.command_programs("/usr/bin/python3 x.py"), ["python3"])

    def test_each_segment_is_checked(self):
        # 关键：`git status; rm -rf /` 不能因为第一个词是 git 就放行
        self.assertEqual(shellguard.command_programs("git status; rm -rf /"), ["git", "rm"])
        self.assertEqual(shellguard.command_programs("git a && curl b"), ["git", "curl"])
        self.assertEqual(shellguard.command_programs("ls | grep x"), ["ls", "grep"])
        self.assertEqual(shellguard.command_programs("ls\nrm x"), ["ls", "rm"])

    def test_empty(self):
        self.assertEqual(shellguard.command_programs(""), [])
        self.assertEqual(shellguard.command_programs("   "), [])


class CheckPolicyTest(unittest.TestCase):
    def test_both_empty_allows_everything(self):
        self.assertIsNone(shellguard.check_policy("rm -rf /", "C:/tmp", [], []))

    def test_command_allow_list(self):
        allow = ["git", "ls"]
        self.assertIsNone(shellguard.check_policy("git status", "C:/tmp", allow, []))
        blocked = shellguard.check_policy("curl http://x", "C:/tmp", allow, [])
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked["reason"], "command-not-allowed")
        self.assertIn("curl", blocked["error"])

    def test_second_segment_blocks(self):
        allow = ["git"]
        blocked = shellguard.check_policy("git status; curl http://x", "C:/tmp", allow, [])
        self.assertIsNotNone(blocked)
        self.assertIn("curl", blocked["error"])

    def test_case_insensitive_and_suffix(self):
        allow = ["git"]
        self.assertIsNone(shellguard.check_policy("GIT status", "C:/tmp", allow, []))
        self.assertIsNone(shellguard.check_policy("git.exe status", "C:/tmp", allow, []))

    def test_cwd_allow_list(self):
        tmp = Path(tempfile.mkdtemp(prefix="shell-allow-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        inside_dir = tmp / "work"
        inside_dir.mkdir()
        outside = Path(tempfile.mkdtemp(prefix="shell-outside-"))
        self.addCleanup(lambda: shutil.rmtree(outside, ignore_errors=True))

        self.assertIsNone(shellguard.check_policy("ls", str(inside_dir), [], [str(tmp)]))
        blocked = shellguard.check_policy("ls", str(outside), [], [str(tmp)])
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked["reason"], "dir-not-allowed")

    def test_hint_mentions_config_keys(self):
        blocked = shellguard.check_policy("curl x", "C:/tmp", ["git"], [])
        self.assertIn("allow_commands", blocked["hint"])
        blocked = shellguard.check_policy("ls", "C:/outside", [], ["C:/inside"])
        self.assertIn("allow_cwd", blocked["hint"])
        self.assertIn("allow_dirs", blocked["hint"], "hint 要告诉老用户旧键名仍兼容")


class CwdOnlySemanticsTest(unittest.TestCase):
    """allow_cwd 只限工作目录，不限制命令参数里的路径（审计 2026-12-14 收口）。"""

    def test_prefix_paths_are_not_restricted(self):
        tmp = Path(tempfile.mkdtemp(prefix="shell-cwd-only-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        # 明确钉住：工作目录在允许范围内时，命令参数里引用外部路径不会被子目录白名单拦
        self.assertIsNone(
            shellguard.check_policy("cat /etc/passwd", str(tmp), [], [str(tmp)]))

    def test_error_and_hint_spell_out_the_boundary(self):
        blocked = shellguard.check_policy("ls", "C:/outside", [], ["C:/inside"])
        self.assertIn("工作目录", blocked["error"])
        self.assertIn("不限制命令参数", blocked["error"])
        self.assertIn("不是路径白名单", blocked["error"])
        self.assertIn("allow_cwd", blocked["hint"])


class UnsafeAllowListTest(unittest.TestCase):
    """示例与提示必须点明：解释器类程序放进白名单 ≈ 放开执行。"""

    def test_unsafe_programs_detected(self):
        self.assertEqual(shellguard.unsafe_allowed(["git", "ls", "python"]), ["git", "python"])
        self.assertEqual(shellguard.unsafe_allowed(["ls", "grep"]), [])
        self.assertEqual(shellguard.unsafe_allowed(None), [])

    def test_blocked_hint_warns_when_interpreter_is_allowed(self):
        blocked = shellguard.check_policy("curl x", "C:/tmp", ["git", "python"], [])
        self.assertIn("不是沙箱", blocked["hint"])
        self.assertIn("python", blocked["hint"])

    def test_substitution_hint_also_warns(self):
        blocked = shellguard.check_policy("git status $(curl x)", "C:/tmp", ["python"], [])
        self.assertEqual(blocked["reason"], "command-substitution")
        self.assertIn("不是沙箱", blocked["hint"])

    def test_safe_hint_has_no_warning(self):
        blocked = shellguard.check_policy("curl x", "C:/tmp", ["ls"], [])
        self.assertNotIn("不是沙箱", blocked["hint"])


class WhitelistExampleSafetyTest(unittest.TestCase):
    """示例配置/文件头不能再把 python、git 当白名单样例。"""

    def test_example_ini_has_safe_example_and_warning(self):
        src = (ROOT / "scripts" / "llama.conf.example.ini").read_text(encoding="utf-8")
        self.assertNotIn("allow_commands = git, ls, python", src)
        example = [ln for ln in src.splitlines() if "例：allow_commands" in ln]
        self.assertTrue(example, "示例配置里应有 allow_commands 示例行")
        self.assertNotIn("python", example[0])
        self.assertNotIn("git", example[0])
        for word in ("不是沙箱", "allow_cwd", "allow_dirs", "只限制程序名", "不限制命令参数"):
            self.assertIn(word, src, f"示例配置缺少边界说明：{word}")

    def test_shellguard_header_has_safe_example_and_warning(self):
        src = (ROOT / "panel" / "core" / "shellguard.py").read_text(encoding="utf-8")
        self.assertNotIn("allow_commands = git, ls, python", src)
        self.assertIn("allow_commands = ls", src)
        self.assertIn("不是沙箱", src)
        self.assertIn("不是路径白名单", src)

    def test_docs_state_the_boundary(self):
        conf = (ROOT / "docs" / "CONFIG.md").read_text(encoding="utf-8")
        self.assertIn("allow_cwd", conf)
        self.assertIn("不是沙箱", conf)
        usage = (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8")
        self.assertIn("shell 白名单不是沙箱", usage)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/USAGE.md", readme)
        readme_en = (ROOT / "README.en.md").read_text(encoding="utf-8")
        self.assertIn("docs/USAGE.md", readme_en)


class WhitelistBypassTest(unittest.TestCase):
    """以前只按 ; && || | 拆段，单个 & 和 $() 能绕过白名单。"""

    def test_single_ampersand_splits(self):
        self.assertEqual(shellguard.command_programs("git status & curl x"), ["git", "curl"])

    def test_single_ampersand_blocks(self):
        blocked = shellguard.check_policy("git status & curl x", "C:/tmp", ["git"], [])
        self.assertIsNotNone(blocked)
        self.assertIn("curl", blocked["error"])

    def test_command_substitution_fails_closed(self):
        for cmd in ("git status $(curl x)", "git status `curl x`"):
            blocked = shellguard.check_policy(cmd, "C:/tmp", ["git"], [])
            self.assertIsNotNone(blocked, cmd)
            self.assertEqual(blocked["reason"], "command-substitution")


if __name__ == "__main__":
    unittest.main()
