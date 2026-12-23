# -*- coding: utf-8 -*-
"""move_file 越界判定：源或 destination 越界都按高危、必须逐次确认，并显示真实落点。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import approval  # noqa: E402


class MoveOutsideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="move-outside-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        self.victim = self.outside / "victim.txt"
        self.victim.write_text("secret", encoding="utf-8")
        self.src = self.ws / "src.txt"
        self.src.write_text("x", encoding="utf-8")
        self.ask = "never"
        patches = [
            mock.patch.object(approval, "STATE_FILE", self.tmp / "approval-state.json"),
            mock.patch.object(approval, "AUDIT_FILE", self.tmp / "approval.log"),
            mock.patch.object(approval, "_ask_mode", lambda role: self.ask),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self._reset()
        self.addCleanup(self._reset)

    @staticmethod
    def _reset():
        approval._STATE = None
        approval._TICKETS.clear()

    def _check(self, args, ask="never"):
        self.ask = ask
        return approval.check("c1", "move_file", args, "full", "", str(self.ws))

    def test_outside_target_detects_move_source_and_destination(self):
        self.assertTrue(approval._outside_target(
            "move_file", {"path": str(self.victim), "destination": "inside.txt"}, str(self.ws)))
        self.assertTrue(approval._outside_target(
            "move_file", {"path": "src.txt", "destination": str(self.outside / "out.txt")}, str(self.ws)))
        # source 作为兼容别名也要覆盖（目录里现行参数名是 path）。
        self.assertTrue(approval._outside_target(
            "move_file", {"source": str(self.victim), "destination": "inside.txt"}, str(self.ws)))
        self.assertTrue(approval._outside_target(
            "move_file", {"source": "src.txt", "destination": str(self.outside / "out.txt")}, str(self.ws)))
        # 既有 write / delete 的判定不回退。
        self.assertTrue(approval._outside_target("write_file", {"path": str(self.victim)}, str(self.ws)))
        self.assertTrue(approval._outside_target(
            "delete_file", {"path": "src.txt", "rel": "../victim.txt"}, str(self.ws)))

    def test_inside_move_is_not_outside(self):
        self.assertFalse(approval._outside_target(
            "move_file", {"path": "src.txt", "destination": "sub/renamed.txt"}, str(self.ws)))
        self.assertEqual(approval._outside_paths(
            "move_file", {"path": "src.txt", "destination": "sub/renamed.txt"}, str(self.ws)), [])

    def test_outside_paths_include_destination_real_path(self):
        dst = self.outside / "moved.txt"
        paths = approval._outside_paths(
            "move_file", {"path": "src.txt", "destination": str(dst)}, str(self.ws))
        self.assertEqual([Path(p).resolve() for p in paths], [dst.resolve()])
        paths = approval._outside_paths(
            "move_file", {"path": "src.txt", "destination": "../outside/../outside/rel.txt"}, str(self.ws))
        self.assertEqual([Path(p).resolve() for p in paths], [(self.outside / "rel.txt").resolve()])
        self.assertNotIn("..", paths[0])

    def test_never_mode_outside_move_always_requires_confirmation(self):
        for args, expect in (
            ({"path": str(self.victim), "destination": "inside.txt"},
             [self.victim.resolve()]),
            ({"path": "src.txt", "destination": str(self.outside / "moved.txt")},
             [(self.outside / "moved.txt").resolve()]),
            ({"path": str(self.victim), "destination": str(self.outside / "moved.txt")},
             [self.victim.resolve(), (self.outside / "moved.txt").resolve()]),
            ({"source": str(self.victim), "destination": "inside.txt"}, [self.victim.resolve()]),
        ):
            for ask in ("never", "kind", "risk", "always"):
                verdict = self._check(args, ask)
                self.assertTrue(verdict["outside"], (ask, args, verdict))
                self.assertTrue(verdict["needs_confirm"], (ask, args, verdict))
                self.assertEqual(verdict["risk"], "high")
                self.assertEqual(verdict["kind"], "move")
                got = [Path(p).resolve() for p in verdict["outside_paths"]]
                self.assertEqual(got, expect, (ask, args, verdict))
                self.assertIn("越出工作区", verdict["reason"])

    def test_grant_does_not_cover_outside_move(self):
        approval.grant("c1", "move_file")
        inside = self._check({"path": "src.txt", "destination": "renamed.txt"}, "always")
        self.assertFalse(inside["outside"])
        self.assertFalse(inside["needs_confirm"], "本会话已始终允许时，工作区内移动照旧放行")
        outside = self._check({"path": "src.txt", "destination": str(self.outside / "moved.txt")}, "always")
        self.assertTrue(outside["outside"])
        self.assertTrue(outside["needs_confirm"], "始终允许不能覆盖越界落点")

    def test_never_mode_inside_move_unchanged(self):
        verdict = self._check({"path": "src.txt", "destination": "renamed.txt"}, "never")
        self.assertFalse(verdict["outside"])
        self.assertFalse(verdict["needs_confirm"])
        self.assertEqual(verdict["risk"], "high")

    def test_outside_move_request_carries_ticket_and_paths(self):
        self.ask = "never"
        dst = self.outside / "moved.txt"
        req = approval.request("c1", "move_file", {"path": "src.txt", "destination": str(dst)},
                               "full", "", str(self.ws))
        self.assertTrue(req.get("ticket"), req)
        self.assertTrue(req.get("outside"), req)
        self.assertTrue(req.get("needs_confirm"), req)
        self.assertEqual(req["risk"], "high")
        self.assertEqual([Path(p).resolve() for p in req["outside_paths"]], [dst.resolve()])

    def test_runtime_still_rejects_outside_move(self):
        import tools as local_tools
        dst = self.outside / "moved.txt"
        res = local_tools.run("move_file", {"path": "src.txt", "destination": str(dst)},
                              "full", str(self.ws))
        self.assertFalse(res["ok"])
        self.assertTrue(self.src.exists())
        self.assertFalse(dst.exists())
        res = local_tools.run("move_file", {"path": str(self.victim), "destination": "stolen.txt"},
                              "full", str(self.ws))
        self.assertFalse(res["ok"])
        self.assertTrue(self.victim.exists())
        self.assertFalse((self.ws / "stolen.txt").exists())


if __name__ == "__main__":
    unittest.main()
