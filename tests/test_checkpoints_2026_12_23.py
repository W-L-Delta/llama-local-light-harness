# -*- coding: utf-8 -*-
"""checkpoint / undo（2026-12-23 新工具批次 A 节）单元测试。

覆盖：自动快照只备份工作区内已存在普通文件（write/append/edit/apply/delete/move）；
undo 只恢复快照文件、不删新建文件；每会话 20 份 / 128MB / 14 天 / 单文件 16MB 跳过；
跨会话、跨工作区隔离；manifest 路径穿越防护；list_checkpoints 文本与 limit 夹取；
快照失败不抛异常。全部用临时目录 + patch panelpaths.DATA_DIR，不碰真实数据/网络。
"""
import hashlib
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import checkpoints, panelpaths  # noqa: E402
import tools_checkpoint  # noqa: E402
import tools_fs  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cp-2026-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.tmp / "data"
        self.ws = self.tmp / "ws"
        self.ws.mkdir(parents=True)
        patcher = mock.patch.object(panelpaths, "DATA_DIR", self.data)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._seed_n = 0

    def make(self, rel, content, ws=None):
        root = self.ws if ws is None else Path(ws)
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def snap(self, tool, args, conv="conv-a", ws=None, level="write"):
        return checkpoints.snapshot_before(tool, args, str(ws or self.ws), level, conv)

    def undo(self, checkpoint_id=None, conv="conv-a", ws=None, **extra):
        args = {"_conv": conv}
        if checkpoint_id is not None:
            args["checkpoint_id"] = checkpoint_id
        args.update(extra)
        return tools_checkpoint._tool_undo(args, str(ws or self.ws), "write")

    def list_tool(self, conv="conv-a", ws=None, **extra):
        args = {"_conv": conv}
        args.update(extra)
        return tools_checkpoint._tool_list_checkpoints(args, str(ws or self.ws), "read")

    def seed(self, conv="conv-a", ws=None, created_at=None, files=None, tool="write_file", cp_id=None):
        """直接落盘一个快照（可控 created_at / 文件内容 / 路径），用于清理与穿越测试。"""
        self._seed_n += 1
        workspace = str(ws or self.ws)
        created_at = time.time() if created_at is None else created_at
        files = {"seed.txt": b"seed"} if files is None else files
        cp_id = cp_id or f"cp-seed-{self._seed_n:04d}-{secrets.token_hex(2)}"
        directory = checkpoints.checkpoints_dir() / cp_id
        (directory / "files").mkdir(parents=True, exist_ok=True)
        entries = []
        for rel, content in files.items():
            data = content if isinstance(content, bytes) else str(content).encode("utf-8")
            digest = hashlib.sha256(data).hexdigest()
            (directory / "files" / digest).write_bytes(data)
            entries.append({"path": rel, "existed": True, "sha256": digest,
                            "size": len(data), "mode": 0o644})
        manifest = {"v": 1, "id": cp_id, "conv": conv, "workspace": workspace,
                    "tool": tool, "created_at": float(created_at), "files": entries}
        (directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        return cp_id


class CheckpointStorageTest(_Base):
    def test_dir_follows_panelpaths_data_dir_dynamically(self):
        self.assertEqual(checkpoints.checkpoints_dir(), self.data / "checkpoints")
        other = self.tmp / "other-data"
        with mock.patch.object(panelpaths, "DATA_DIR", other):
            self.assertEqual(checkpoints.checkpoints_dir(), other / "checkpoints")
        self.assertFalse((other / "checkpoints").exists())

    def test_manifest_and_blob_layout(self):
        self.make("sub/hello.txt", b"hello")
        res = self.snap("write_file", {"path": "sub/hello.txt"})
        self.assertTrue(res["ok"], res)
        cp_id = res["id"]
        self.assertRegex(cp_id, r"^cp-\d{8}-\d{6}-[0-9a-f]{4}$")
        cdir = checkpoints.checkpoints_dir() / cp_id
        manifest = json.loads((cdir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["v"], 1)
        self.assertEqual(manifest["id"], cp_id)
        self.assertEqual(manifest["conv"], "conv-a")
        self.assertEqual(manifest["workspace"], str(self.ws.resolve()))
        self.assertEqual(manifest["tool"], "write_file")
        self.assertIsInstance(manifest["created_at"], float)
        entry = manifest["files"][0]
        self.assertEqual(entry["path"], "sub/hello.txt")
        self.assertIs(entry["existed"], True)
        self.assertEqual(entry["sha256"], hashlib.sha256(b"hello").hexdigest())
        self.assertEqual(entry["size"], 5)
        self.assertIsInstance(entry["mode"], int)
        self.assertEqual((cdir / "files" / entry["sha256"]).read_bytes(), b"hello")

    def test_new_missing_dir_and_empty_dir_produce_no_snapshot(self):
        self.make("d/keep.txt", "x")
        self.assertIsNone(self.snap("write_file", {"path": "new.txt"}))
        self.assertIsNone(self.snap("edit_file", {"path": "new.txt"}))
        self.assertIsNone(self.snap("apply_patch", {"path": "new.txt", "patch": ""}))
        self.assertIsNone(self.snap("delete_file", {"path": "d"}))
        (self.ws / "empty").mkdir()
        self.assertIsNone(self.snap("delete_file", {"path": "empty"}))
        self.assertIsNone(self.snap("move_file", {"path": "missing", "destination": "dst"}))
        self.assertFalse(checkpoints.checkpoints_dir().exists())
        self.assertEqual(checkpoints.list_checkpoints(self.ws, "conv-a", limit=None), [])

    def test_unsupported_tool_and_missing_conv_or_workspace(self):
        self.make("a.txt", "a")
        self.assertIsNone(self.snap("run_command", {"command": "echo hi"}))
        self.assertIsNone(self.snap("read_file", {"path": "a.txt"}))
        self.assertIsNone(self.snap("write_file", {"path": "a.txt"}, conv=""))
        self.assertIsNone(self.snap("write_file", {"path": "a.txt"}, conv="   "))
        self.assertIsNone(checkpoints.snapshot_before("write_file", {"path": "a.txt"}, "", "write", "conv-a"))
        self.assertFalse(checkpoints.checkpoints_dir().exists())

    def test_append_and_apply_patch_snapshot_existing_file(self):
        self.make("a.txt", "old\n")
        r1 = self.snap("write_file", {"path": "a.txt", "append": True, "content": "more"})
        self.assertTrue(r1["ok"])
        r2 = self.snap("apply_patch", {"path": "a.txt", "patch": "@@ -1,1 +1,1 @@\n-old\n+new\n"})
        self.assertTrue(r2["ok"])
        self.assertEqual(len(checkpoints.list_checkpoints(self.ws, "conv-a", limit=None)), 2)

    def test_oversize_single_file_is_skipped(self):
        self.make("big.bin", b"x" * 9)
        self.make("ok.txt", b"ok")
        self.make("only-big.bin", b"y" * 9)
        with mock.patch.object(checkpoints, "MAX_FILE_BYTES", 8):
            self.assertIsNone(self.snap("write_file", {"path": "big.bin"}))
            self.assertIsNone(self.snap("write_file", {"path": "only-big.bin"}))
            res = self.snap("write_file", {"path": "ok.txt"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["files"], ["ok.txt"])

    def test_empty_file_is_snapshotted_and_restored(self):
        self.make("empty.txt", b"")
        res = self.snap("write_file", {"path": "empty.txt"})
        self.assertTrue(res["ok"])
        self.make("empty.txt", b"now has data")
        out = self.undo(res["id"])
        self.assertIn("已从检查点", out)
        self.assertEqual((self.ws / "empty.txt").read_bytes(), b"")

    def test_outside_workspace_paths_are_skipped_even_for_full(self):
        outside = self.make("outside.txt", "OUT", ws=self.tmp)
        self.assertIsNone(self.snap("write_file", {"path": str(outside)}, level="full"))
        self.assertIsNone(self.snap("write_file", {"path": "../outside.txt"}, level="full"))
        self.assertIsNone(self.snap("delete_file", {"path": "../outside.txt"}, level="full"))
        self.assertIsNone(self.snap("move_file", {"path": str(outside), "destination": "inside.txt"},
                                    level="full"))
        self.assertEqual(checkpoints.list_checkpoints(self.ws, "conv-a", limit=None), [])

    def test_snapshot_larger_than_total_cap_is_skipped(self):
        self.make("six.bin", b"123456")
        with mock.patch.object(checkpoints, "MAX_TOTAL_BYTES", 5):
            res = self.snap("write_file", {"path": "six.bin"})
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertEqual(checkpoints.list_checkpoints(self.ws, "conv-a", limit=None), [])

    def test_snapshot_failure_is_swallowed_and_cleans_staging(self):
        self.make("a.txt", "a")
        with mock.patch.object(checkpoints, "_write_snapshot", side_effect=OSError("disk full")):
            res = self.snap("write_file", {"path": "a.txt"})
        self.assertIsInstance(res, dict)
        self.assertFalse(res["ok"])
        self.assertIn("disk full", res["error"])
        root = checkpoints.checkpoints_dir()
        self.assertEqual(list(root.iterdir()) if root.exists() else [], [])

    def test_same_second_snapshots_get_unique_ids(self):
        self.make("a.txt", "a")
        r1 = self.snap("write_file", {"path": "a.txt"})
        r2 = self.snap("write_file", {"path": "a.txt"})
        self.assertNotEqual(r1["id"], r2["id"])
        self.assertTrue(r1["id"].startswith("cp-"))
        self.assertEqual(len(checkpoints.list_checkpoints(self.ws, "conv-a", limit=None)), 2)

    def test_move_file_destination_existing_is_also_snapshotted(self):
        self.make("src.txt", "SRC")
        self.make("dst.txt", "DST")
        res = self.snap("move_file", {"path": "src.txt", "destination": "dst.txt"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["files"], ["src.txt", "dst.txt"])
        self.make("movedir/inside.txt", "x")
        self.assertIsNone(self.snap("move_file", {"path": "movedir", "destination": "newdir"}))


class AutoSnapshotUndoTest(_Base):
    def test_write_file_overwrite_undo_restores_old_content(self):
        self.make("a.txt", "old content\n")
        res = self.snap("write_file", {"path": "a.txt"})
        out = tools_fs._tool_write_file({"path": "a.txt", "content": "new content\n"}, str(self.ws), "write")
        self.assertTrue(out.startswith("已写入"), out)
        text = self.undo("latest")
        self.assertIn(res["id"], text)
        self.assertIn("a.txt", text)
        self.assertIn("恢复 1 个文件", text)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "old content\n")

    def test_append_undo_restores_original(self):
        self.make("a.txt", "line1\n")
        self.snap("write_file", {"path": "a.txt", "append": True})
        tools_fs._tool_write_file({"path": "a.txt", "content": "line2", "append": True}, str(self.ws), "write")
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "line1\nline2")
        self.undo()
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "line1\n")

    def test_edit_file_crlf_bytes_are_restored_exactly(self):
        original = b"alpha\r\nbeta\r\ngamma\r\n"
        self.make("a.txt", original)
        res = self.snap("edit_file", {"path": "a.txt"})
        out = tools_fs._tool_edit_file({"path": "a.txt", "old": "beta", "new": "BETA"}, str(self.ws), "write")
        self.assertTrue(out.startswith("已修改"), out)
        self.assertNotEqual((self.ws / "a.txt").read_bytes(), original)
        self.undo(res["id"])
        self.assertEqual((self.ws / "a.txt").read_bytes(), original)

    def test_apply_patch_undo(self):
        self.make("a.txt", b"alpha\nbeta\n")
        res = self.snap("apply_patch", {"path": "a.txt"})
        out = tools_fs._tool_apply_patch(
            {"path": "a.txt", "patch": "@@ -1,2 +1,2 @@\n alpha\n-beta\n+BETA\n"}, str(self.ws), "write")
        self.assertTrue(out.startswith("已应用补丁"), out)
        self.undo(res["id"])
        self.assertEqual((self.ws / "a.txt").read_bytes(), b"alpha\nbeta\n")

    def test_delete_file_undo_recreates_file(self):
        self.make("sub/gone.txt", "keep me")
        res = self.snap("delete_file", {"path": "sub/gone.txt"})
        out = tools_fs._tool_delete_file({"path": "sub/gone.txt"}, str(self.ws), "write")
        self.assertTrue(out.startswith("已删除"), out)
        self.assertFalse((self.ws / "sub/gone.txt").exists())
        text = self.undo(res["id"])
        self.assertIn("sub/gone.txt", text)
        self.assertEqual((self.ws / "sub/gone.txt").read_text(encoding="utf-8"), "keep me")

    def test_new_file_survives_undo(self):
        self.make("a.txt", "v1")
        self.snap("write_file", {"path": "a.txt"})
        tools_fs._tool_write_file({"path": "a.txt", "content": "v2"}, str(self.ws), "write")
        newp = self.ws / "new.txt"
        self.assertIsNone(self.snap("write_file", {"path": "new.txt"}))
        tools_fs._tool_write_file({"path": "new.txt", "content": "brand new"}, str(self.ws), "write")
        self.undo()
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "v1")
        self.assertTrue(newp.is_file())
        self.assertEqual(newp.read_text(encoding="utf-8"), "brand new")

    def test_move_file_restores_source_and_keeps_new_destination(self):
        self.make("src.txt", "MOVE ME")
        res = self.snap("move_file", {"path": "src.txt", "destination": "dst.txt"})
        tools_fs._tool_move_file({"path": "src.txt", "destination": "dst.txt"}, str(self.ws), "write")
        self.assertFalse((self.ws / "src.txt").exists())
        text = self.undo(res["id"])
        self.assertIn("src.txt", text)
        self.assertEqual((self.ws / "src.txt").read_text(encoding="utf-8"), "MOVE ME")
        # 目标文件是快照之后才有的：undo 不删除它
        self.assertTrue((self.ws / "dst.txt").is_file())
        self.assertEqual((self.ws / "dst.txt").read_text(encoding="utf-8"), "MOVE ME")

    def test_move_file_destination_existing_restored_too(self):
        self.make("src.txt", "SRC")
        self.make("dst.txt", "OLD DST")
        res = self.snap("move_file", {"path": "src.txt", "destination": "dst.txt"})
        (self.ws / "dst.txt").unlink()  # 模拟目标先被移走，工具才允许移动
        tools_fs._tool_move_file({"path": "src.txt", "destination": "dst.txt"}, str(self.ws), "write")
        self.undo(res["id"])
        self.assertEqual((self.ws / "src.txt").read_text(encoding="utf-8"), "SRC")
        self.assertEqual((self.ws / "dst.txt").read_text(encoding="utf-8"), "OLD DST")

    def test_latest_and_explicit_checkpoint_selection(self):
        self.make("a.txt", "v1")
        r1 = self.snap("write_file", {"path": "a.txt"})
        tools_fs._tool_write_file({"path": "a.txt", "content": "v2"}, str(self.ws), "write")
        r2 = self.snap("write_file", {"path": "a.txt"})
        tools_fs._tool_write_file({"path": "a.txt", "content": "v3"}, str(self.ws), "write")
        out1 = self.undo("latest")
        self.assertIn(r2["id"], out1)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "v2")
        out2 = self.undo(r1["id"])
        self.assertIn(r1["id"], out2)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "v1")

    def test_same_timestamp_snapshots_latest_is_newest(self):
        # 快 Linux/CI 上两次快照可能同毫秒；created_at 必须严格递增，latest 才是后一份（不能靠随机 id 破平局）。
        # 关键回归：两次 time.time() 都在递增但四舍五入到毫秒后相同（.0009 / .0014 → 都 round 成 .001）。
        self.make("a.txt", "v1")
        base = float(int(time.time()))
        old_last = checkpoints._LAST_CREATED_AT
        current = [base + 0.0009]
        try:
            checkpoints._LAST_CREATED_AT = 0.0
            with mock.patch.object(checkpoints.time, "time", side_effect=lambda: current[0]):
                r1 = self.snap("write_file", {"path": "a.txt"})
                tools_fs._tool_write_file({"path": "a.txt", "content": "v2"}, str(self.ws), "write")
                current[0] = base + 0.0014
                r2 = self.snap("write_file", {"path": "a.txt"})
        finally:
            checkpoints._LAST_CREATED_AT = old_last
        self.assertEqual(r1["created_at"], round(base + 0.0009, 3))
        self.assertGreater(r2["created_at"], r1["created_at"])
        self.assertEqual(checkpoints.list_checkpoints(str(self.ws), "conv-a")[0]["id"], r2["id"])
        out = self.undo("latest")
        self.assertIn(r2["id"], out)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "v2")

    def test_binary_content_restored_byte_exact(self):
        raw = bytes(range(256)) * 4
        self.make("blob.bin", raw)
        res = self.snap("write_file", {"path": "blob.bin"})
        (self.ws / "blob.bin").write_bytes(b"changed")
        self.undo(res["id"])
        self.assertEqual((self.ws / "blob.bin").read_bytes(), raw)

    def test_missing_conv_is_rejected_and_snapshot_skipped_without_conv(self):
        self.make("a.txt", "a")
        self.snap("write_file", {"path": "a.txt"})
        results = [
            tools_checkpoint._tool_list_checkpoints({}, str(self.ws), "read"),
            tools_checkpoint._tool_undo({}, str(self.ws), "write"),
            tools_checkpoint._tool_undo({"checkpoint_id": "latest"}, str(self.ws), "write"),
        ]
        for result in results:
            self.assertIsInstance(result, dict)
            self.assertFalse(result["ok"])
            self.assertIn("_conv", result["error"])

    def test_undo_unknown_or_missing_snapshot_is_error(self):
        bad = self.undo("cp-does-not-exist")
        self.assertIsInstance(bad, dict)
        self.assertFalse(bad["ok"])
        self.assertIn("检查点", bad["error"])
        none = self.undo("latest")
        self.assertIsInstance(none, dict)
        self.assertFalse(none["ok"])
        self.assertIn("没有可恢复", none["error"])


class IsolationAndManifestSafetyTest(_Base):
    def test_cross_conversation_isolation(self):
        self.make("a.txt", "old")
        cp_id = self.snap("write_file", {"path": "a.txt"})["id"]
        text = self.list_tool(conv="conv-b")
        self.assertNotIn(cp_id, text)
        self.assertIn("还没有检查点", text)
        self.assertIn(cp_id, self.list_tool())
        tools_fs._tool_write_file({"path": "a.txt", "content": "changed"}, str(self.ws), "write")
        for bad in (self.undo(cp_id, conv="conv-b"), self.undo("latest", conv="conv-b")):
            self.assertIsInstance(bad, dict)
            self.assertFalse(bad["ok"])
            self.assertNotIn(cp_id, bad["error"])
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "changed")

    def test_cross_workspace_isolation(self):
        ws2 = self.tmp / "ws2"
        ws2.mkdir()
        self.make("a.txt", "old")
        cp_id = self.snap("write_file", {"path": "a.txt"})["id"]
        self.assertIn("还没有检查点", self.list_tool(ws=ws2))
        self.assertFalse(self.undo("latest", ws=ws2)["ok"])
        self.assertFalse(self.undo(cp_id, ws=ws2)["ok"])
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "old")
        # 同一会话在两个工作区各自快照，列表互不串
        self.make("b.txt", "ws2 old", ws=ws2)
        r2 = self.snap("write_file", {"path": "b.txt"}, ws=ws2)
        text1 = self.list_tool()
        self.assertIn(cp_id, text1)
        self.assertNotIn(r2["id"], text1)
        text2 = self.list_tool(ws=ws2)
        self.assertIn(r2["id"], text2)
        self.assertNotIn(cp_id, text2)

    def test_traversal_and_absolute_manifest_paths_are_rejected(self):
        outside = self.tmp / "evil.txt"
        outside.write_text("SAFE", encoding="utf-8")
        bad_paths = {
            "../evil.txt": b"HACK1",
            "..\\evil.txt": b"HACK2",
            str(outside): b"HACK3",
            "sub/../../evil.txt": b"HACK4",
            "/abs/evil.txt": b"HACK5",
            "C:\\Windows\\evil.txt": b"HACK6",
        }
        bad = self.undo(self.seed(files=bad_paths))
        self.assertIsInstance(bad, dict)
        self.assertFalse(bad["ok"])
        self.assertIn("跳过", bad["error"])
        self.assertEqual(outside.read_text(encoding="utf-8"), "SAFE")
        self.assertFalse((self.tmp / "abs").exists())
        # 混合：越界项被拒，工作区内的合法项照常恢复
        mixed = self.seed(files={"safe/ok.txt": b"GOOD", "../evil2.txt": b"HACK7"})
        out = self.undo(mixed)
        self.assertIn("恢复 1 个文件", out)
        self.assertIn("警告", out)
        self.assertIn("跳过 ../evil2.txt", out)
        self.assertEqual((self.ws / "safe" / "ok.txt").read_bytes(), b"GOOD")
        self.assertFalse((self.tmp / "evil2.txt").exists())

    def test_safe_relative_unit(self):
        for bad in ("../x", "a/../../x", "/etc/passwd", "C:\\Windows\\x", "..\\x", "",
                    None, "a\x00b"):
            self.assertIsNone(checkpoints._safe_relative(bad), bad)
        self.assertEqual(checkpoints._safe_relative("./a//b/./c.txt"), "a/b/c.txt")
        self.assertEqual(checkpoints._safe_relative("dir\\file.txt"), "dir/file.txt")

    def test_corrupt_or_missing_blob_is_reported_not_written(self):
        self.make("a.txt", "current")
        corrupt = self.seed(files={"a.txt": b"old"})
        for blob in (checkpoints.checkpoints_dir() / corrupt / "files").iterdir():
            blob.write_bytes(b"tampered")
        res = self.undo(corrupt)
        self.assertFalse(res["ok"])
        self.assertIn("校验失败", res["error"])
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "current")
        missing = self.seed(files={"a.txt": b"older"})
        for blob in (checkpoints.checkpoints_dir() / missing / "files").iterdir():
            blob.unlink()
        res2 = self.undo(missing)
        self.assertFalse(res2["ok"])
        self.assertIn("缺失", res2["error"])
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "current")

    def test_invalid_checkpoint_ids_are_rejected(self):
        self.make("a.txt", "a")
        self.seed(files={"a.txt": b"old"})
        for bad_id in ("../x", "a/b", "..", ".hidden", "cp id", "x\\y"):
            out = self.undo(bad_id)
            self.assertIsInstance(out, dict, bad_id)
            self.assertFalse(out["ok"], bad_id)
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"), "a")

    def test_invalid_manifest_dir_and_junk_files_are_ignored(self):
        self.make("a.txt", "a")
        good = self.seed(files={"a.txt": b"old"})
        bad_dir = checkpoints.checkpoints_dir() / "cp-broken"
        bad_dir.mkdir(parents=True)
        (bad_dir / "manifest.json").write_text("{not json", encoding="utf-8")
        (checkpoints.checkpoints_dir() / "not-a-checkpoint.txt").write_text("x", encoding="utf-8")
        text = self.list_tool()
        self.assertIn(good, text)
        self.assertNotIn("cp-broken", text)
        self.assertFalse(self.undo("cp-broken")["ok"])

    def test_symlink_escape_is_not_snapshotted(self):
        outside = self.make("outside-secret.txt", "SECRET", ws=self.tmp)
        try:
            (self.ws / "link.txt").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不能创建符号链接")
        self.assertIsNone(self.snap("write_file", {"path": "link.txt"}, level="full"))
        self.assertEqual(checkpoints.list_checkpoints(self.ws, "conv-a", limit=None), [])


class RetentionTest(_Base):
    def test_limits_match_spec(self):
        self.assertEqual(checkpoints.MAX_PER_CONV, 20)
        self.assertEqual(checkpoints.MAX_TOTAL_BYTES, 128 * 1024 * 1024)
        self.assertEqual(checkpoints.MAX_AGE_SECONDS, 14 * 24 * 3600)
        self.assertEqual(checkpoints.MAX_FILE_BYTES, 16 * 1024 * 1024)

    def test_prune_keeps_newest_20_per_conversation(self):
        now = 1_800_000_000.0
        ids_a = [self.seed(conv="conv-a", created_at=now - 1000 + i, files={"f.txt": f"a{i}"})
                 for i in range(21)]
        ids_b = [self.seed(conv="conv-b", created_at=now - 1000 + i, files={"f.txt": f"b{i}"})
                 for i in range(21)]
        result = checkpoints.prune(now=now)
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 40)
        self.assertEqual(set(result["removed"]), {ids_a[0], ids_b[0]})
        listed_a = {s["id"] for s in checkpoints.list_checkpoints(self.ws, "conv-a", limit=None)}
        self.assertEqual(listed_a, set(ids_a[1:]))
        self.assertFalse((checkpoints.checkpoints_dir() / ids_a[0]).exists())

    def test_prune_expires_older_than_14_days(self):
        now = 1_800_000_000.0
        old = self.seed(created_at=now - 14 * 86400 - 10, files={"f.txt": "old"})
        edge = self.seed(created_at=now - 14 * 86400 + 10, files={"f.txt": "edge"})
        fresh = self.seed(created_at=now - 60, files={"f.txt": "fresh"})
        result = checkpoints.prune(now=now)
        self.assertEqual(result["removed"], [old])
        self.assertEqual(set(result["kept"]), {edge, fresh})
        self.assertFalse((checkpoints.checkpoints_dir() / old).exists())

    def test_prune_enforces_total_byte_cap_across_conversations(self):
        now = 1_800_000_000.0
        old = self.seed(conv="conv-a", created_at=now - 30, files={"f.bin": b"a" * 100})
        mid = self.seed(conv="conv-b", created_at=now - 20, files={"f.bin": b"b" * 100})
        new = self.seed(conv="conv-a", created_at=now - 10, files={"f.bin": b"c" * 100})
        with mock.patch.object(checkpoints, "MAX_TOTAL_BYTES", 250):
            result = checkpoints.prune(now=now)
        self.assertTrue(result["ok"])
        self.assertEqual(result["removed"], [old])
        self.assertEqual(set(result["kept"]), {mid, new})
        self.assertEqual(result["bytes"], 200)
        self.assertFalse((checkpoints.checkpoints_dir() / old).exists())

    def test_snapshot_before_triggers_prune(self):
        now = time.time()
        seeded = [self.seed(created_at=now - 500 + i, files={"old.txt": f"old{i}"}) for i in range(20)]
        self.make("a.txt", "before")
        res = self.snap("write_file", {"path": "a.txt"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["pruned"], [seeded[0]])
        items = checkpoints.list_checkpoints(self.ws, "conv-a", limit=None)
        self.assertEqual(len(items), 20)
        self.assertEqual(items[0]["id"], res["id"])
        self.assertNotIn(seeded[0], {item["id"] for item in items})

    def test_prune_on_missing_dir_and_stale_staging(self):
        self.assertTrue(checkpoints.prune()["ok"])
        root = checkpoints.checkpoints_dir()
        root.mkdir(parents=True)
        stale = root / ".tmp-cp-old-dead"
        stale.mkdir()
        (stale / "x").write_bytes(b"x")
        fresh = root / ".tmp-cp-new-live"
        fresh.mkdir()
        now = time.time()
        os.utime(stale, (now - 7200, now - 7200))
        result = checkpoints.prune(now=now)
        self.assertIn(stale.name, result["removed"])
        self.assertTrue(fresh.exists())


class ListCheckpointToolTest(_Base):
    def test_empty_list_text(self):
        text = self.list_tool()
        self.assertIsInstance(text, str)
        self.assertIn("还没有检查点", text)

    def test_list_text_has_id_time_tool_files_and_sizes(self):
        self.make("a.txt", "12345")
        self.make("dir/b.txt", "1234567")
        first = self.snap("write_file", {"path": "a.txt"})
        time.sleep(0.02)  # manifest created_at 只到毫秒；Linux 快机上两次同毫秒时列表顺序由随机 id 决定（会 flaky）
        second = self.snap("delete_file", {"path": "dir/b.txt"})
        text = self.list_tool()
        for expected in (first["id"], second["id"], "write_file", "delete_file", "a.txt",
                         "dir/b.txt", "5 B", "7 B", "undo checkpoint_id="):
            self.assertIn(expected, text)
        self.assertLess(text.index(second["id"]), text.index(first["id"]))
        self.assertIn("共有 2 个检查点", text)

    def test_limit_clamped_and_total_reported(self):
        for i in range(12):
            self.seed(created_at=1_800_000_000.0 + i, files={"f.txt": f"v{i}"})
        default_text = self.list_tool()
        self.assertIn("共有 12 个检查点", default_text)
        self.assertIn("显示前 10 个", default_text)
        self.assertEqual(default_text.count("cp-seed-"), 10)
        one = self.list_tool(limit=1)
        self.assertIn("显示前 1 个", one)
        self.assertEqual(one.count("cp-seed-"), 1)
        self.assertEqual(self.list_tool(limit=0).count("cp-seed-"), 1)
        self.assertEqual(self.list_tool(limit=999).count("cp-seed-"), 12)
        self.assertEqual(self.list_tool(limit="abc").count("cp-seed-"), 10)


if __name__ == "__main__":
    unittest.main()
