# -*- coding: utf-8 -*-
"""每回合免询问次数账本（设计 §13.7）：预留/核销/释放、批量结算与并发安全。"""
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.turn_quota import (QuotaLedgerError, TurnQuotaLedger,  # noqa: E402
                             UNLIMITED, _limit)


class LimitNormalizationTest(unittest.TestCase):
    def test_limits_normalize_and_default_fail_closed(self):
        ledger = TurnQuotaLedger({
            "a": 2, "b": -5, "c": 10000, "d": "bad", "e": True, "f": "3",
        })
        self.assertEqual(ledger.limit("a"), 2)
        self.assertEqual(ledger.limit("b"), UNLIMITED)
        self.assertEqual(ledger.limit("c"), 999)
        self.assertEqual(ledger.limit("d"), 0)
        self.assertEqual(ledger.limit("e"), 0)
        self.assertEqual(ledger.limit("f"), 3)
        self.assertEqual(ledger.limit("missing"), 0)
        self.assertEqual(ledger.remaining("missing"), 0)
        self.assertIsNone(ledger.reserve("missing"))
        self.assertEqual(_limit(-1), UNLIMITED)
        self.assertEqual(_limit(True), 0)

    def test_reserve_exhaust_and_consume(self):
        ledger = TurnQuotaLedger({"read_file": 2})
        r1 = ledger.reserve("read_file")
        r2 = ledger.reserve("read_file")
        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        self.assertIsNone(ledger.reserve("read_file"))
        self.assertEqual(ledger.remaining("read_file"), 0)
        r1.consume()
        self.assertEqual(r1.state, "consumed")
        self.assertTrue(r1.granted)
        r1.release()
        self.assertEqual(ledger.remaining("read_file"), 0,
                         "已开始的调用即使失败/取消也不退还配额")
        r2.release()
        self.assertEqual(r2.state, "released")
        self.assertFalse(r2.granted)
        self.assertEqual(ledger.remaining("read_file"), 1)
        self.assertIsNotNone(ledger.reserve("read_file"))

    def test_release_is_idempotent_and_consume_after_release_fails(self):
        ledger = TurnQuotaLedger({"a": 1})
        r = ledger.reserve("a")
        r.release()
        r.release()
        self.assertEqual(ledger.remaining("a"), 1)
        with self.assertRaises(QuotaLedgerError):
            r.consume()
        r2 = ledger.reserve("a")
        r2.consume()
        r2.consume()
        self.assertEqual(ledger.remaining("a"), 0)

    def test_unlimited_never_exhausts(self):
        ledger = TurnQuotaLedger({"a": -1})
        held = [ledger.reserve("a") for _ in range(50)]
        self.assertTrue(all(r is not None for r in held))
        self.assertTrue(all(r.unlimited for r in held))
        self.assertEqual(ledger.remaining("a"), UNLIMITED)
        held[0].release()
        held[1].consume()
        self.assertEqual(ledger.remaining("a"), UNLIMITED)

    def test_foreign_or_forged_reservation_rejected(self):
        one = TurnQuotaLedger({"a": 1})
        two = TurnQuotaLedger({"a": 1})
        r = one.reserve("a")
        with self.assertRaises(QuotaLedgerError):
            two.consume(r)
        with self.assertRaises(QuotaLedgerError):
            two.release(r)
        with self.assertRaises(QuotaLedgerError):
            one.consume(object())

    def test_snapshot_is_a_copy(self):
        ledger = TurnQuotaLedger({"a": 2, "b": -1})
        snap = ledger.snapshot()
        snap["a"] = 99
        self.assertEqual(ledger.remaining("a"), 2)


class BookingTest(unittest.TestCase):
    def test_book_batch_order_and_non_quota_decisions(self):
        ledger = TurnQuotaLedger({"read_file": 1, "run_command": 0})
        calls = [
            {"name": "read_file"},
            {"name": "read_file"},
            {"name": "write_file"},
            {"name": "read_file", "valid": False},
            {"name": "read_file", "hard_line": True},
            {"name": "run_command", "hard_line": True},
        ]
        out = ledger.book_batch(calls)
        self.assertEqual([b.index for b in out], [0, 1, 2, 3, 4, 5])
        self.assertEqual([b.kind for b in out],
                         ["quota", "approval", "approval", "error",
                          "approval", "approval"])
        self.assertIsNotNone(out[0].reservation)
        self.assertTrue(all(b.reservation is None for b in out[1:]))
        self.assertEqual(ledger.remaining("read_file"), 0)

    def test_hard_line_and_invalid_do_not_consume_quota(self):
        ledger = TurnQuotaLedger({"x": 1})
        out = ledger.book_batch([
            {"name": "x", "hard_line": True},
            {"name": "x", "valid": False},
            {"name": "x"},
        ])
        self.assertEqual([b.kind for b in out], ["approval", "error", "quota"])
        self.assertEqual(ledger.remaining("x"), 0)
        self.assertTrue(out[2].reservation.granted)

    def test_approved_calls_do_not_restore_quota(self):
        ledger = TurnQuotaLedger({"x": 1})
        first = ledger.book_batch([{"name": "x"}])[0]
        first.reservation.consume()
        second = ledger.book_batch([{"name": "x"}])[0]
        self.assertEqual(second.kind, "approval")
        # 审批通过后再次调用仍按剩余额度判断，不因为批准过而增加次数
        third = ledger.book_batch([{"name": "x"}])[0]
        self.assertEqual(third.kind, "approval")
        self.assertEqual(ledger.remaining("x"), 0)

    def test_empty_name_is_error(self):
        ledger = TurnQuotaLedger({"x": 1})
        out = ledger.book_batch([{"name": ""}, {"name": "x"}])
        self.assertEqual([b.kind for b in out], ["error", "quota"])
        self.assertEqual(ledger.remaining("x"), 0)


class ConcurrentLedgerTest(unittest.TestCase):
    def test_concurrent_reserve_never_releases_more_quota_than_limit(self):
        ledger = TurnQuotaLedger({"x": 5})
        got = []
        got_lock = threading.Lock()
        barrier = threading.Barrier(12)

        def worker():
            barrier.wait()
            r = ledger.reserve("x")
            if r is not None:
                with got_lock:
                    got.append(r)

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(got), 5)
        self.assertEqual(ledger.remaining("x"), 0)
        for r in got:
            r.release()
        self.assertEqual(ledger.remaining("x"), 5)

    def test_concurrent_book_batch_exact_quota(self):
        ledger = TurnQuotaLedger({"x": 5})
        counts = {"quota": 0, "approval": 0}
        share_lock = threading.Lock()
        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            booking = ledger.book_batch([{"name": "x"}])[0]
            with share_lock:
                counts[booking.kind] += 1

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(counts, {"quota": 5, "approval": 3})
        self.assertEqual(ledger.remaining("x"), 0)


if __name__ == "__main__":
    unittest.main()
