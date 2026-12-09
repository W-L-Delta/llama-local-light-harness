# -*- coding: utf-8 -*-
"""审计写入器（v0.3 / 审计 S4）：写成功、轮转、失败可见、状态恢复。

以前 approval / shellguard 各自吞异常，审计失效没有任何出口；这里盯住三件事：
1. 正常路径写 JSONL + 中文不转义；
2. 超限轮转成 `.1`（删掉等于丢历史）；
3. 失败时**不抛**、返回值 ok=False、`status()`/`warning()` 能报出来，且能恢复。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import auditlog  # noqa: E402


class AuditLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="auditlog-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        auditlog._STATUS.clear()
        self.addCleanup(auditlog._STATUS.clear)
        # 失败路径会往 stderr/panel.log 报到；测试里不要污染真实 panel.log，也不要刷屏
        stubs = [
            mock.patch.object(auditlog, "log", lambda *a, **k: None),
            mock.patch.object(auditlog, "_complain", lambda *a, **k: None),
        ]
        for p in stubs:
            p.start()
            self.addCleanup(p.stop)

    def _rows(self, path):
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_write_appends_jsonl_with_timestamp(self):
        target = self.tmp / "a.log"
        result = auditlog.write(target, {"event": "x", "n": 1})
        self.assertTrue(result["ok"])
        auditlog.write(target, {"event": "y"})
        rows = self._rows(target)
        self.assertEqual([r["event"] for r in rows], ["x", "y"])
        self.assertIn("ts", rows[0])
        self.assertIn("at", rows[0])

    def test_chinese_is_utf8_not_escaped(self):
        target = self.tmp / "cn.log"
        auditlog.write(target, {"event": "x", "msg": "中文"})
        self.assertIn("中文", target.read_text(encoding="utf-8"))

    def test_rotate_keeps_history(self):
        target = self.tmp / "r.log"
        target.write_text("old\n" * 50, encoding="utf-8")
        auditlog.write(target, {"event": "new"}, max_bytes=10)
        self.assertTrue((self.tmp / "r.log.1").exists(), "超限要改名保留，不能直接删")
        self.assertEqual([r["event"] for r in self._rows(target)], ["new"])

    def test_failure_is_reported_and_never_raises(self):
        blocker = self.tmp / "blocked"
        blocker.write_text("x", encoding="utf-8")     # 父路径是普通文件 → 必然写失败
        result = auditlog.write(blocker / "a.log", {"event": "x"})
        self.assertFalse(result["ok"])
        self.assertTrue(result["error"])
        info = auditlog.status()
        self.assertFalse(info["ok"])
        self.assertIn("blocked", info["path"])
        self.assertTrue(auditlog.warning())

    def test_status_clears_after_path_becomes_writable(self):
        blocker = self.tmp / "later"
        blocker.write_text("x", encoding="utf-8")
        target = blocker / "a.log"
        self.assertFalse(auditlog.write(target, {"event": "x"})["ok"])
        blocker.unlink()
        blocker.mkdir()                               # 同名路径变成目录 → 能写了
        self.assertTrue(auditlog.write(target, {"event": "y"})["ok"])
        self.assertTrue(auditlog.status()["ok"])
        self.assertEqual(auditlog.warning(), "")

    def test_status_is_per_path(self):
        blocker = self.tmp / "b"
        blocker.write_text("x", encoding="utf-8")
        self.assertFalse(auditlog.write(blocker / "a.log", {"event": "x"})["ok"])
        self.assertTrue(auditlog.write(self.tmp / "good.log", {"event": "y"})["ok"])
        # 另一个路径写成功，不能把失败那条冲掉
        self.assertFalse(auditlog.status()["ok"])


class ExposureTest(unittest.TestCase):
    """两处「本该可见却可能被别人改回去」的接线，用静态守卫钉住。"""

    def test_state_exposes_audit_warning(self):
        src = (ROOT / "panel" / "ctl.py").read_text(encoding="utf-8")
        self.assertIn('"audit_warning": auditlog.warning()', src)

    def test_high_risk_tools_are_gated_before_run(self):
        src = (ROOT / "panel" / "ctl.py").read_text(encoding="utf-8")
        self.assertIn('"event": "tool-start"', src)
        self.assertIn("审计日志不可写，已拒绝执行", src)


if __name__ == "__main__":
    unittest.main()
