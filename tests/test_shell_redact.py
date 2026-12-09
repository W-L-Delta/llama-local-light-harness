# -*- coding: utf-8 -*-
"""shell 审计脱敏（审计 B-#3）：命令原文要留，但明显是凭据的片段不落盘。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import auditlog, shellguard  # noqa: E402


class RedactTest(unittest.TestCase):
    def test_common_secret_forms_are_masked(self):
        cases = [
            ("curl -H 'Authorization: Bearer abc.def.ghi' https://x", "Bearer ***",
             ["abc.def.ghi"]),
            ("python app.py --token=abcd1234", "--token=***", ["abcd1234"]),
            # 环境变量赋值整段被抹成 ***（比只抹 sk- 更彻底）
            ("export OPENAI_API_KEY=sk-1234567890abcdef", "OPENAI_API_KEY=***",
             ["sk-1234567890abcdef"]),
            ("mysql -p --password hunter2", "--password ***", ["hunter2"]),
        ]
        for text, expected, leaks in cases:
            out = shellguard.redact_secrets(text)
            self.assertIn(expected, out, text)
            for leak in leaks:
                self.assertNotIn(leak, out, text)

    def test_plain_commands_are_untouched(self):
        for text in ("git status", "rm -rf /tmp/build", "python -m unittest",
                     "ls -la --color=auto"):
            self.assertEqual(shellguard.redact_secrets(text), text)


class AuditWritesRedactedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shell-redact-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.audit_file = self.tmp / "shell-audit.log"
        patches = [
            mock.patch.object(shellguard, "AUDIT_FILE", self.audit_file),
            mock.patch.object(auditlog, "_complain", lambda *a, **k: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_command_is_redacted_on_disk(self):
        shellguard.audit({"event": "shell-run", "command": "tool --token=secret123"})
        raw = self.audit_file.read_text(encoding="utf-8")
        self.assertIn("--token=***", raw)
        self.assertNotIn("secret123", raw)
        self.assertEqual(json.loads(raw.splitlines()[0])["event"], "shell-run")


if __name__ == "__main__":
    unittest.main()
