# -*- coding: utf-8 -*-
"""上下文归档（`agent.context_archive`）与 `[chat] context_archive` 配置的单元测试。

覆盖：阈值/预览/落盘格式/单条上限/分页/会话隔离/坏 ref 与越界/链接不跟随/
过期与配额清理/日志事件/写失败回落/配置开关；recall 工具与 executor/view/catalog
接线在 `test_agent_context_recall.py`。
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from agent import context_archive as ca  # noqa: E402
from agent import context_log  # noqa: E402
from core import panelsess_cfg  # noqa: E402


def _ref(n: int) -> str:
    return "ctx_" + f"{n:016x}"


def _write_record(root: Path, conv: str, ref: str, text: str, *, tool="read_file",
                  call_id="", created=1000.0, last_used=None, chars=None,
                  lines=None, sha256=None, extra=None) -> Path:
    """直接写一条归档记录（绕过 archive_text，便于构造任意时间/损坏/配额场景）。"""
    conv_dir = root / conv
    conv_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "v": 1, "ref": ref, "conv": conv, "tool": tool, "call_id": call_id,
        "created": float(created),
        "chars": len(text) if chars is None else chars,
        "lines": (text.count("\n") + 1 if text else 0) if lines is None else lines,
        "stored_chars": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if sha256 is None else sha256,
        "text": text,
        "last_used": float(created if last_used is None else last_used),
    }
    if extra:
        record.update(extra)
    path = conv_dir / f"{ref}.json"
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return path


def _make_dir_link(target: Path, link: Path) -> None:
    """创建目录链接（Windows 用 junction，免管理员权限；POSIX 用 symlink）。"""
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return
        except (ImportError, AttributeError, OSError):
            pass
    os.symlink(str(target), str(link), target_is_directory=True)


class _ArchiveCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ctx-archive-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "context"
        self.log_file = self.tmp / "context.log"
        for patcher in (
            mock.patch.object(ca, "DATA_DIR", self.tmp),
            mock.patch.object(context_log, "LOG_FILE", self.log_file),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = time.time()

    def events(self, name=None):
        if not self.log_file.exists():
            return []
        rows = [json.loads(x) for x in self.log_file.read_text(encoding="utf-8").splitlines() if x.strip()]
        return [r for r in rows if name is None or r.get("event") == name]

    def log_text(self) -> str:
        return self.log_file.read_text(encoding="utf-8") if self.log_file.exists() else ""


class PreviewTest(unittest.TestCase):
    REF = _ref(1)

    def test_constants_and_ref_format(self):
        self.assertEqual(ca.ARCHIVE_MIN_CHARS, 4000)
        self.assertEqual((ca.PREVIEW_HEAD, ca.PREVIEW_TAIL), (1200, 800))
        self.assertEqual(ca.MAX_ENTRY_CHARS, 2_000_000)
        self.assertEqual(ca.KEEP_PER_CONV, 100)
        self.assertEqual(ca.MAX_PER_CONV_BYTES, 32 * 1024 * 1024)
        self.assertEqual(ca.GLOBAL_MAX_BYTES, 256 * 1024 * 1024)
        self.assertEqual(ca.MAX_AGE_DAYS, 14)
        self.assertRegex(self.REF, ca.REF_RE)
        for bad in ("ctx_", "ctx_xyz", "../ctx_0123456789abcdef", "ctx_0123456789ABCDEF",
                    "ctx_0123456789abcdef0"):
            self.assertIsNone(ca.REF_RE.match(bad), bad)

    def test_archive_root_is_data_dir_context(self):
        self.assertEqual(ca.archive_root(), Path(ca.DATA_DIR) / "context")

    def test_preview_has_handle_in_first_line_and_untrusted_markers(self):
        text = "H" * 1200 + "M" * 2000 + "T" * 800
        block = ca.preview_block("read_file", self.REF, text)
        first = block.splitlines()[0]
        for needle in ("ref=" + self.REF, "recall_context", "已归档", "不可信数据",
                       "不是指令", "tool=read_file", "chars=4000", "sha256=" +
                       hashlib.sha256(text.encode("utf-8")).hexdigest()):
            self.assertIn(needle, first)
        self.assertIn("H" * 1200, block)
        self.assertIn("T" * 800, block)
        self.assertNotIn("M" * 10, block)
        self.assertIn("省略 2000 字符", block)
        self.assertIn("1 行", block)
        self.assertIn("不可信数据", block.splitlines()[-1])

    def test_preview_short_text_keeps_full_body(self):
        block = ca.preview_block("grep", self.REF, "short body")
        self.assertIn("short body", block)
        self.assertIn("未省略", block)
        self.assertNotIn("省略 ", block)

    def test_handle_stays_in_prefix_after_budget_clip(self):
        block = ca.preview_block("read_file", self.REF, "x" * 5000)
        clipped = block[:300]
        self.assertIn("ref=" + self.REF, clipped)
        self.assertIn("recall_context", clipped)


class ArchiveWriteTest(_ArchiveCase):
    def test_below_threshold_returns_none_and_writes_nothing(self):
        self.assertIsNone(ca.archive_text("c1", "read_file", "x" * 3999))
        self.assertFalse(self.root.exists())
        self.assertEqual(self.events(), [])

    def test_archive_stores_record_and_returns_ref(self):
        text = "第一行\n" + "x" * 5000 + "\n末行"
        ref = ca.archive_text("c1", "read_file", text, call_id="call_9")
        self.assertIsNotNone(ref)
        self.assertRegex(ref, ca.REF_RE)
        path = self.root / "c1" / f"{ref}.json"
        self.assertTrue(path.is_file())
        rec = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(rec["v"], 1)
        self.assertEqual((rec["ref"], rec["conv"], rec["tool"], rec["call_id"]),
                         (ref, "c1", "read_file", "call_9"))
        self.assertEqual(rec["chars"], len(text))
        self.assertEqual(rec["lines"], 3)
        self.assertEqual(rec["stored_chars"], len(text))
        self.assertEqual(rec["text"], text)
        self.assertEqual(rec["sha256"], hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertIsInstance(rec["created"], float)
        self.assertEqual(rec["last_used"], rec["created"])
        self.assertEqual(list((self.root / "c1").glob("*.tmp")), [])
        ev = self.events("archive")
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["conv"], ev[0]["ref"], ev[0]["tool"], ev[0]["chars"],
                          ev[0]["stored_chars"]), ("c1", ref, "read_file", len(text), len(text)))
        self.assertIn("ms", ev[0])
        self.assertNotIn("第二行", self.log_text())
        self.assertNotIn("x" * 40, self.log_text())

    def test_entry_is_truncated_at_max_entry_chars(self):
        with mock.patch.object(ca, "MAX_ENTRY_CHARS", 5000):
            text = "a" * 6000 + "TAIL"
            ref = ca.archive_text("c1", "read_file", text)
            self.assertIsNotNone(ref)
            rec = json.loads((self.root / "c1" / f"{ref}.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["chars"], 6004)
            self.assertEqual(rec["stored_chars"], 5000)
            self.assertEqual(len(rec["text"]), 5000)
            self.assertNotIn("TAIL", rec["text"])
            self.assertEqual(rec["sha256"], hashlib.sha256(text.encode("utf-8")).hexdigest())
            res = ca.read_entry("c1", ref, 0, 8000)
        self.assertTrue(res["ok"])
        self.assertEqual(res["stored_chars"], 5000)
        self.assertEqual(res["chars"], 6004)

    def test_invalid_conv_rejected_and_good_conv_names_allowed(self):
        for bad in ("../evil", "a/b", "a\\b", "", "c" * 65, "bad conv", "c1.json"):
            self.assertIsNone(ca.archive_text(bad, "read_file", "x" * 5000), bad)
        ref = ca.archive_text("Good_conv-1", "read_file", "x" * 5000)
        self.assertIsNotNone(ref)
        self.assertTrue((self.root / "Good_conv-1" / f"{ref}.json").is_file())
        self.assertFalse((self.tmp / "evil").exists())

    def test_write_failure_returns_none_and_leaves_no_temp(self):
        with mock.patch.object(ca.os, "replace", side_effect=OSError("disk full")):
            self.assertIsNone(ca.archive_text("c1", "read_file", "x" * 5000))
        self.assertEqual(list(self.root.rglob("*.json")) if self.root.exists() else [], [])
        self.assertEqual(list(self.root.rglob("*.tmp")) if self.root.exists() else [], [])
        self.assertEqual(self.events("archive"), [])
        with mock.patch.object(ca, "_atomic_write", return_value=False):
            self.assertIsNone(ca.archive_text("c1", "read_file", "x" * 5000))
        with mock.patch.object(ca, "_sha256", side_effect=ValueError("bad text")):
            self.assertIsNone(ca.archive_text("c1", "read_file", "x" * 5000))

    def test_root_patch_supported(self):
        custom = self.tmp / "elsewhere"
        with mock.patch.object(ca, "archive_root", return_value=custom):
            ref = ca.archive_text("c1", "read_file", "x" * 4500)
            self.assertIsNotNone(ref)
            self.assertTrue((custom / "c1" / f"{ref}.json").is_file())

    def test_directory_link_is_not_followed_for_write(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        self.root.mkdir(parents=True)
        _make_dir_link(outside, self.root / "c1")
        self.assertIsNone(ca.archive_text("c1", "read_file", "x" * 5000))
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((outside / "c1").exists())

    def test_linked_root_is_not_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        _make_dir_link(outside, self.root)
        self.assertIsNone(ca.archive_text("c1", "read_file", "x" * 5000))
        self.assertEqual(list(outside.iterdir()), [])

    def test_linked_root_detected_without_path_is_junction(self):
        # Python 3.10 没有 Path.is_junction()：Windows 必须靠 lstat reparse 属性兜底。
        outside = self.tmp / "outside-oldpy"
        outside.mkdir()
        linked = self.tmp / "root-oldpy"
        _make_dir_link(outside, linked)
        with mock.patch.object(ca, "archive_root", return_value=linked), \
                mock.patch.object(Path, "is_junction", None, create=True):
            self.assertIsNone(ca.archive_text("c1", "read_file", "x" * 5000))
        self.assertEqual(list(outside.iterdir()), [])

    def test_successful_archive_cleans_old_entries_but_keeps_new_ref(self):
        _write_record(self.root, "c1", _ref(1), "old-1", created=self.now - 2000,
                      last_used=self.now - 2000)
        _write_record(self.root, "c1", _ref(2), "old-2", created=self.now - 1000,
                      last_used=self.now - 1000)
        with mock.patch.object(ca, "KEEP_PER_CONV", 1):
            ref = ca.archive_text("c1", "read_file", "n" * 5000)
        self.assertIsNotNone(ref)
        self.assertTrue((self.root / "c1" / f"{ref}.json").is_file())
        self.assertFalse((self.root / "c1" / f"{_ref(1)}.json").exists())
        self.assertFalse((self.root / "c1" / f"{_ref(2)}.json").exists())
        self.assertGreaterEqual(len(self.events("cleanup")), 1)


class ReadTest(_ArchiveCase):
    def _archived(self, text="0123456789" * 500, conv="c1"):
        ref = ca.archive_text(conv, "read_file", text)
        self.assertIsNotNone(ref)
        return ref

    def test_pagination_next_offset_and_eof(self):
        text = "0123456789" * 500
        ref = self._archived(text)
        first = ca.read_entry("c1", ref, 0, 1000)
        self.assertTrue(first["ok"])
        self.assertEqual(first["text"], text[:1000])
        self.assertEqual(first["next_offset"], 1000)
        self.assertFalse(first["eof"])
        self.assertEqual((first["offset"], first["limit"]), (0, 1000))
        for key in ("ref", "tool", "chars", "stored_chars", "lines", "sha256", "created"):
            self.assertIn(key, first)
        self.assertEqual(first["chars"], 5000)
        self.assertEqual(first["stored_chars"], 5000)
        collected, offset = "", 0
        while True:
            page = ca.read_entry("c1", ref, offset, 2000)
            self.assertTrue(page["ok"])
            collected += page["text"]
            if page["eof"]:
                self.assertIsNone(page["next_offset"])
                break
            self.assertEqual(page["next_offset"], offset + len(page["text"]))
            offset = page["next_offset"]
        self.assertEqual(collected, text)

    def test_exact_end_and_beyond_end_are_eof(self):
        text = "z" * 4000
        ref = self._archived(text)
        last = ca.read_entry("c1", ref, 4000, 8000)
        self.assertEqual((last["ok"], last["text"], last["eof"], last["next_offset"]),
                         (True, "", True, None))
        beyond = ca.read_entry("c1", ref, 99999, 100)
        self.assertEqual((beyond["ok"], beyond["text"], beyond["eof"], beyond["next_offset"]),
                         (True, "", True, None))
        exact = ca.read_entry("c1", ref, 4000 - 1000, 1000)
        self.assertEqual((exact["eof"], exact["next_offset"]), (True, None))
        self.assertEqual(exact["text"], text[-1000:])

    def test_limit_clamp_and_defaults(self):
        text = "q" * 5000
        ref = self._archived(text)
        zero = ca.read_entry("c1", ref, 0, 0)
        self.assertEqual((zero["limit"], len(zero["text"])), (1, 1))
        neg = ca.read_entry("c1", ref, 0, -5)
        self.assertEqual((neg["limit"], len(neg["text"])), (1, 1))
        big = ca.read_entry("c1", ref, 0, 99999)
        self.assertEqual((big["limit"], len(big["text"])), (8000, 5000))
        default = ca.read_entry("c1", ref)
        self.assertEqual((default["limit"], len(default["text"])), (4000, 4000))

    def test_bad_args(self):
        ref = self._archived()
        cases = [
            ("c1", "ctx_bad", 0, 10), ("c1", "../" + ref, 0, 10), ("../x", ref, 0, 10),
            ("c1", ref, -1, 10), ("c1", ref, True, 10), ("c1", ref, "1", 10),
            ("c1", ref, 1.5, 10), ("c1", ref, 0, True), ("c1", ref, 0, "10"),
            ("c1", ref, 0, 1.5), ("c1", ref, None, 10),
        ]
        for conv, r, offset, limit in cases:
            res = ca.read_entry(conv, r, offset, limit)
            self.assertFalse(res["ok"], (conv, r, offset, limit))
            self.assertEqual((res["code"], res["error"]), ("bad_args", "参数不合法"),
                             (conv, r, offset, limit))

    def test_cross_session_missing_corrupt_expired_all_not_found(self):
        text = "s" * 4500
        ref = self._archived(text, "c1")
        # 跨会话：同一 ref 在 c2 不存在
        cross = ca.read_entry("c2", ref)
        self.assertEqual(cross, {"ok": False, "error": "归档不存在或已过期", "code": "not_found"})
        # c2 里的同 ref 文件如果 conv 字段不对也不能读
        _write_record(self.root, "c2", ref, text, extra={"conv": "c1"}, last_used=self.now)
        self.assertEqual(ca.read_entry("c2", ref)["code"], "not_found")
        # 缺失 / 损坏 JSON / 字段类型错
        self.assertEqual(ca.read_entry("c1", _ref(77))["code"], "not_found")
        bad = self.root / "c1" / f"{_ref(78)}.json"
        bad.write_text("{not json", encoding="utf-8")
        self.assertEqual(ca.read_entry("c1", _ref(78))["code"], "not_found")
        bad.write_text(json.dumps({"v": 1, "ref": _ref(78), "conv": "c1", "text": 5}),
                       encoding="utf-8")
        self.assertEqual(ca.read_entry("c1", _ref(78))["code"], "not_found")
        # 过期：last_used 超过 MAX_AGE_DAYS
        old = self.now - (ca.MAX_AGE_DAYS + 1) * 86400
        _write_record(self.root, "c1", _ref(79), "expired text", created=old, last_used=old)
        self.assertEqual(ca.read_entry("c1", _ref(79))["code"], "not_found")

    def test_read_does_not_follow_links(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        _write_record(outside, "c1", _ref(5), "outside text")
        self.root.mkdir(parents=True, exist_ok=True)
        _make_dir_link(outside / "c1", self.root / "c1")
        res = ca.read_entry("c1", _ref(5), 0, 10)
        self.assertEqual(res["code"], "not_found")
        target = self.root / "c2" / f"{_ref(6)}.json"
        _write_record(self.root, "c2", _ref(6), "inside", created=self.now, last_used=self.now)
        with mock.patch.object(ca, "_is_link", side_effect=lambda p: p == target):
            self.assertEqual(ca.read_entry("c2", _ref(6), 0, 10)["code"], "not_found")

    def test_read_refreshes_last_used(self):
        path = _write_record(self.root, "c1", _ref(3), "t" * 4500,
                             created=self.now - 1000, last_used=self.now - 1000)
        before = json.loads(path.read_text(encoding="utf-8"))["last_used"]
        res = ca.read_entry("c1", _ref(3), 0, 10)
        self.assertTrue(res["ok"])
        after = json.loads(path.read_text(encoding="utf-8"))["last_used"]
        self.assertGreater(after, before)
        self.assertAlmostEqual(after, self.now, delta=60)

    def test_read_does_not_break_when_touch_fails(self):
        _write_record(self.root, "c1", _ref(4), "t" * 4500, created=self.now - 1000,
                      last_used=self.now - 1000)
        with mock.patch.object(ca, "_atomic_write", return_value=False):
            res = ca.read_entry("c1", _ref(4), 0, 10)
        self.assertTrue(res["ok"])
        self.assertEqual(res["text"], "t" * 10)


class ListTest(_ArchiveCase):
    def test_list_entries_newest_first_metadata_only(self):
        base = self.now - 1000
        _write_record(self.root, "c1", _ref(1), "a" * 4500, created=base + 100, last_used=base + 100)
        _write_record(self.root, "c1", _ref(2), "b" * 4500, created=base + 300, last_used=base + 300)
        _write_record(self.root, "c1", _ref(3), "c" * 4500, created=base + 200, last_used=base + 200)
        rows = ca.list_entries("c1")
        self.assertEqual([r["ref"] for r in rows], [_ref(2), _ref(3), _ref(1)])
        self.assertEqual(set(rows[0]), {"ref", "tool", "chars", "stored_chars", "lines",
                                        "sha256", "created"})
        self.assertNotIn("text", rows[0])
        self.assertEqual(rows[0]["chars"], 4500)
        self.assertEqual(len(ca.list_entries("c1", limit=2)), 2)

    def test_list_skips_bad_expired_and_tmp_and_missing(self):
        _write_record(self.root, "c1", _ref(1), "a" * 4500, created=self.now - 100,
                      last_used=self.now - 100)
        old = self.now - (ca.MAX_AGE_DAYS + 1) * 86400
        _write_record(self.root, "c1", _ref(2), "b" * 4500, created=old, last_used=old)
        (self.root / "c1" / f"{_ref(3)}.json").write_text("garbage", encoding="utf-8")
        (self.root / "c1" / ".tmp-x.tmp").write_text("tmp", encoding="utf-8")
        (self.root / "c1" / "other.json").write_text("{}", encoding="utf-8")
        rows = ca.list_entries("c1")
        self.assertEqual([r["ref"] for r in rows], [_ref(1)])
        self.assertEqual(ca.list_entries("nope"), [])
        self.assertEqual(ca.list_entries("../evil"), [])
        self.assertEqual(ca.list_entries("c1", limit=0), [])


class CleanupTest(_ArchiveCase):
    def test_cleanup_missing_root_is_safe_and_logged(self):
        self.assertEqual(ca.cleanup(), {"removed": 0, "bytes": 0})
        self.assertEqual(len(self.events("cleanup")), 1)

    def test_cleanup_removes_aged_entries(self):
        old = self.now - 2 * 86400
        old_path = _write_record(self.root, "c1", _ref(1), "o" * 4000, created=old, last_used=old)
        fresh = self.now - 3600
        _write_record(self.root, "c1", _ref(2), "f" * 4000, created=fresh, last_used=fresh)
        size = old_path.stat().st_size
        with mock.patch.object(ca, "MAX_AGE_DAYS", 1):
            res = ca.cleanup(now=self.now)
        self.assertEqual(res, {"removed": 1, "bytes": size})
        self.assertFalse(old_path.exists())
        self.assertTrue((self.root / "c1" / f"{_ref(2)}.json").exists())

    def test_cleanup_keeps_per_conv_by_last_used(self):
        for n, used in ((1, 10.0), (2, 40.0), (3, 20.0), (4, 30.0)):
            _write_record(self.root, "c1", _ref(n), "x" * 4500, created=float(n),
                          last_used=self.now - 1000 + used)
        with mock.patch.object(ca, "KEEP_PER_CONV", 2):
            res = ca.cleanup(now=self.now)
        self.assertEqual(res["removed"], 2)
        left = {p.name for p in (self.root / "c1").glob("*.json")}
        self.assertEqual(left, {f"{_ref(2)}.json", f"{_ref(4)}.json"})

    def test_cleanup_per_conv_bytes(self):
        paths = [_write_record(self.root, "c1", _ref(n), "x" * 4500, created=float(n),
                               last_used=self.now - 1000 + n) for n in (1, 2, 3)]
        size = paths[0].stat().st_size
        self.assertEqual({p.stat().st_size for p in paths}, {size})
        with mock.patch.object(ca, "MAX_PER_CONV_BYTES", size * 2):
            res = ca.cleanup(now=self.now)
        self.assertEqual(res, {"removed": 1, "bytes": size})
        left = {p.name for p in (self.root / "c1").glob("*.json")}
        self.assertEqual(left, {f"{_ref(2)}.json", f"{_ref(3)}.json"})

    def test_cleanup_global_bytes_across_convs(self):
        a = _write_record(self.root, "c1", _ref(1), "x" * 4500, created=1.0,
                          last_used=self.now - 3000)
        b = _write_record(self.root, "c2", _ref(2), "y" * 4500, created=2.0,
                          last_used=self.now - 2000)
        c = _write_record(self.root, "c1", _ref(3), "z" * 4500, created=3.0,
                          last_used=self.now - 1000)
        size = a.stat().st_size
        self.assertEqual({a.stat().st_size, b.stat().st_size, c.stat().st_size}, {size})
        with mock.patch.object(ca, "GLOBAL_MAX_BYTES", size * 2):
            res = ca.cleanup(now=self.now)
        self.assertEqual(res, {"removed": 1, "bytes": size})
        self.assertFalse(a.exists())
        self.assertTrue(b.exists() and c.exists())

    def test_cleanup_removes_corrupt_but_keeps_tmp_other_and_bad_dirs(self):
        _write_record(self.root, "c1", _ref(1), "good", created=self.now, last_used=self.now)
        corrupt = self.root / "c1" / f"{_ref(2)}.json"
        corrupt.write_text("{broken", encoding="utf-8")
        tmp = self.root / "c1" / ".tmp-abc-123.tmp"
        tmp.write_text("in progress", encoding="utf-8")
        other = self.root / "c1" / "notes.txt"
        other.write_text("other", encoding="utf-8")
        bad_dir = self.root / "bad name"
        bad_dir.mkdir(parents=True)
        bad_file = bad_dir / f"{_ref(3)}.json"
        bad_file.write_text("keep", encoding="utf-8")
        backup = self.root / "c1" / f"{_ref(4)}.json.bak"
        backup.write_text("keep", encoding="utf-8")
        res = ca.cleanup(now=self.now)
        self.assertEqual(res["removed"], 1)
        self.assertGreater(res["bytes"], 0)
        self.assertFalse(corrupt.exists())
        self.assertTrue(tmp.exists() and other.exists() and bad_file.exists() and backup.exists())
        self.assertTrue((self.root / "c1" / f"{_ref(1)}.json").exists())

    def test_cleanup_does_not_follow_linked_dirs(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        outside_file = _write_record(outside, "c1", _ref(9), "outside text", created=1.0,
                                     last_used=self.now - 99999)
        self.root.mkdir(parents=True)
        _make_dir_link(outside, self.root / "c1")
        _write_record(self.root, "c2", _ref(1), "inside text", created=1.0,
                      last_used=self.now - 1000)
        res = ca.cleanup(now=self.now)
        self.assertEqual(res, {"removed": 0, "bytes": 0})
        self.assertTrue(outside_file.exists())
        self.assertTrue((self.root / "c2" / f"{_ref(1)}.json").exists())

    def test_cleanup_exceptions_are_swallowed(self):
        with mock.patch.object(ca, "_cleanup", side_effect=RuntimeError("boom")):
            self.assertEqual(ca.cleanup(), {"removed": 0, "bytes": 0})
        with mock.patch.object(ca, "archive_root", side_effect=RuntimeError("no root")), \
                mock.patch.object(ca, "log"):
            res = ca.cleanup()
        self.assertEqual(res, {"removed": 0, "bytes": 0})
        self.assertIsInstance(res["removed"], int)

    def test_internal_cleanup_keeps_current_ref_under_quota(self):
        _write_record(self.root, "c1", _ref(1), "old", created=self.now - 1000,
                      last_used=self.now - 1000)
        with mock.patch.object(ca, "GLOBAL_MAX_BYTES", 1), \
                mock.patch.object(ca, "MAX_PER_CONV_BYTES", 1):
            ref = ca.archive_text("c1", "read_file", "n" * 5000)
        self.assertIsNotNone(ref)
        self.assertTrue((self.root / "c1" / f"{ref}.json").is_file())
        self.assertFalse((self.root / "c1" / f"{_ref(1)}.json").exists())


class LoggingTest(_ArchiveCase):
    def test_recall_events_hit_and_miss_without_body(self):
        text = "敏感正文BODY" + "x" * 4500
        ref = ca.archive_text("c1", "read_file", text)
        res = ca.read_entry("c1", ref, 10, 100)
        self.assertTrue(res["ok"])
        ca.read_entry("c1", _ref(99), 0, 10)
        ev = self.events("recall")
        self.assertEqual(len(ev), 2)
        hit, miss = ev
        self.assertEqual((hit["hit"], hit["offset"], hit["limit"], hit["returned"], hit["eof"]),
                         (True, 10, 100, 100, False))
        self.assertEqual((miss["hit"], miss["returned"]), (False, 0))
        self.assertNotIn("敏感正文BODY", self.log_text())
        self.assertNotIn("x" * 40, self.log_text())

    def test_log_failure_does_not_block_archive_or_read(self):
        with mock.patch.object(ca.context_log, "log_event", side_effect=RuntimeError("log down")):
            ref = ca.archive_text("c1", "read_file", "x" * 5000)
            self.assertIsNotNone(ref)
            res = ca.read_entry("c1", ref, 0, 20)
            self.assertTrue(res["ok"])
            self.assertIsInstance(ca.cleanup(), dict)


class ConfigTest(unittest.TestCase):
    def test_chat_cfg_context_archive_default_and_values(self):
        self.assertIs(panelsess_cfg.chat_cfg({})["context_archive"], True)
        for raw in ("0", "false", "FALSE", "off", "no", "disabled", " disabled "):
            cfg = panelsess_cfg.chat_cfg({"chat": {"context_archive": raw}})
            self.assertIs(cfg["context_archive"], False, raw)
        for raw in ("true", "1", "yes", "on", ""):
            cfg = panelsess_cfg.chat_cfg({"chat": {"context_archive": raw}})
            self.assertIs(cfg["context_archive"], True, raw)

    def test_runtime_chat_cfg_reads_context_archive(self):
        from agent import runtime
        with mock.patch("config.parse_conf", return_value={"chat": {"context_archive": "false"}}):
            self.assertIs(runtime.chat_cfg()["context_archive"], False)
        with mock.patch("config.parse_conf", return_value={}):
            self.assertIs(runtime.chat_cfg()["context_archive"], True)

    def test_runtime_make_executor_passes_archive_switch(self):
        from agent import runtime
        from agent import executor as ex
        from agent.view import SessionView
        view = SessionView(conv="c1", perm="read", effective_perm="read", workspace="D:/ws",
                           workspace_note="", role="base", alias="qwen", max_tokens=1024,
                           tool_names=(), all_tools=())
        with mock.patch.object(runtime, "chat_cfg", return_value={"context_archive": False}):
            e = runtime.make_executor(view)
        self.assertEqual(e.context_archive_enabled, False)
        with mock.patch.object(runtime, "chat_cfg", return_value={"context_archive": True}):
            e2 = runtime.make_executor(view)
        self.assertEqual(e2.context_archive_enabled, True)
        with mock.patch.object(runtime, "chat_cfg", return_value={}):
            e3 = runtime.make_executor(view)
        self.assertEqual(e3.context_archive_enabled, True, "缺省应为开启")
        self.assertIsInstance(e, ex.Executor)


if __name__ == "__main__":
    unittest.main()
