# -*- coding: utf-8 -*-
"""切卡/重启的模型加载准入：旧实例还占着显存时按总量预检，启动器停旧后按可用量复核。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import jobrunner, resource_runtime as rr, resource_shared  # noqa: E402
from core.resource_governor import AcquireTimeout, ResourceGovernor  # noqa: E402

GIB = 1024 ** 3
MIB = 1024 ** 2


def _probe(**over):
    data = {"ram_total": 16 * GIB, "ram_available": 8 * GIB,
            "vram_total": 8 * GIB, "vram_available": 8 * GIB,
            "disk_total": 100 * GIB, "disk_available": 90 * GIB}
    data.update(over)
    return data


def _plan(**over):
    data = {"known": True, "ram_bytes": 1024 * MIB, "vram_bytes": 4 * GIB,
            "role": "base"}
    data.update(over)
    return data


class ModelLoadReplaceCase(unittest.TestCase):
    def setUp(self):
        rr.reset()
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-resource-replace-")
        self.addCleanup(self._tmp.cleanup)
        self._env = mock.patch.dict(os.environ, {"TLH_RESOURCE_STATE_DIR": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(rr.reset)

    def _governor(self, probe):
        gov = ResourceGovernor(probe=probe, capacities={"background": 2}, model_capacity=1,
                               ram_reserve=0, vram_reserve=0)
        rr.set_governor(gov)
        return gov

    def test_replace_uses_total_capacity_while_extra_load_uses_available(self):
        gov = self._governor(lambda: _probe(vram_available=900 * MIB))
        with self.assertRaises(AcquireTimeout):
            rr.acquire_model_load("extra", plan=_plan(role="extra"), timeout_ms=30)
        lease = rr.acquire_model_load("base", plan=_plan(), timeout_ms=200, replace=True)
        self.assertIsNotNone(lease)
        rows = [row for row in gov.snapshot()["leases"] if row["pool"] == "model"]
        self.assertEqual(rows[0]["key"], "load:base")
        self.assertEqual(rows[0]["vram_bytes"], 4 * GIB)
        self.assertEqual(len(resource_shared.snapshot()["leases"]), 1)
        lease.release()
        self.assertEqual(resource_shared.snapshot()["leases"], [])

    def test_jobrunner_apply_passes_replace_and_tracks_target_role(self):
        state = {"avail": 8 * GIB}
        gov = self._governor(lambda: _probe(vram_available=state["avail"]))
        old = rr.acquire_model_load("base", plan=_plan(), timeout_ms=200)
        rr.remember_model_load("base", old)
        state["avail"] = 900 * MIB  # 旧模型已加载，真实可用显存很低
        runner = jobrunner.JobRunner()
        target = {"role": "deepseek", "path": "", "ctx": 4096, "parallel": 1,
                  "ngl": 1, "layers": 1, "size": 2 * GIB}
        values = {"models": {"active": "base"}}
        with mock.patch.object(jobrunner, "parse_conf", return_value=values), \
                mock.patch.object(jobrunner, "build_models", return_value={"base": {}, "deepseek": target}), \
                mock.patch.object(jobrunner.JobRunner, "_active_role", return_value="base"), \
                mock.patch.object(runner, "_exec", return_value=0):
            runner.start("apply", ["deepseek"], steps=[["launcher"]])
            deadline = time.time() + 3
            while runner.running and time.time() < deadline:
                time.sleep(0.01)
        self.assertEqual(runner.code, 0, "\n".join(runner.snapshot()["output"]))
        self.assertTrue(rr.model_load_roles() == ["deepseek"])
        rows = [row for row in gov.snapshot()["leases"] if row["pool"] == "model"]
        self.assertEqual([row["key"] for row in rows], ["load:deepseek"])
        self.assertIn("按资源总量预检", "\n".join(runner.snapshot()["output"]))


if __name__ == "__main__":
    unittest.main()
