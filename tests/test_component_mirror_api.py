# -*- coding: utf-8 -*-
"""组件镜像顺序 API：读取、校验、备份持久化、环境变量优先与重置。"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import config  # noqa: E402
from api import post_component_mirrors as api_mirrors  # noqa: E402
from api import post_p0_assets as assets  # noqa: E402
from core import component_mirrors as M  # noqa: E402


class FakeHandler:
    def __init__(self):
        self.payload = None
        self.status = None

    def _json(self, payload, status=200, extra=None):
        self.payload = payload
        self.status = status
        return status

    def _error(self, message, status=400):
        self.payload = {"ok": False, "error": message}
        self.status = status
        return status


class MirrorOrderApiCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-mirror-api-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text("[components]\nmirror_order =\n", encoding="utf-8")
        old_conf, old_backup = config.CONF, config.BACKUP_DIR
        config.CONF = self.conf
        config.BACKUP_DIR = self.tmp / "backups"
        self.addCleanup(setattr, config, "CONF", old_conf)
        self.addCleanup(setattr, config, "BACKUP_DIR", old_backup)
        self.root = self.tmp / "components"
        for name, value in (("COMPONENT_ROOT", str(self.root)), ("COMPONENT_INDEX", None),
                            ("DEFAULT_COMPONENT_INDEX", self.tmp / "no-index.json")):
            patcher = mock.patch.object(assets, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.A = SimpleNamespace(parse_conf=config.parse_conf, update_conf=config.update_conf,
                                 backup_conf=config.backup_conf)
        env = mock.patch.dict("os.environ", {M.MIRROR_ORDER_ENV: ""})
        env.start()
        self.addCleanup(env.stop)
        self.route = api_mirrors.ROUTES["/api/components/mirror-order"]

    def call(self, payload=None):
        handler = FakeHandler()
        self.route(handler, "/api/components/mirror-order",
                   payload if payload is not None else {}, self.A)
        return handler.status, handler.payload

    def test_route_is_registered(self):
        from api import POST_ROUTES
        self.assertIs(POST_ROUTES["/api/components/mirror-order"], self.route)

    def test_status_reads_index_defaults(self):
        with mock.patch.object(assets, "COMPONENT_INDEX",
                               str(ROOT / "panel" / "components.index.json")):
            status, body = self.call()
        self.assertEqual(status, 200, body)
        info = body["mirrorOrder"]
        self.assertEqual(info["source"], "index")
        self.assertEqual(info["effective"],
                         ["gh-proxy.com", "gh-proxy.org", "registry.npmmirror.com"])
        self.assertEqual(info["available"], info["effective"])

    def test_save_persists_order_backup_and_returns_effective(self):
        with mock.patch.object(assets, "COMPONENT_INDEX",
                               str(ROOT / "panel" / "components.index.json")):
            status, body = self.call({"order": "gh-proxy.org, gh-proxy.com"})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["saved"])
        info = body["mirrorOrder"]
        self.assertEqual(info["source"], "config")
        self.assertEqual(info["configured"], ["gh-proxy.org", "gh-proxy.com"])
        self.assertEqual(info["effective"][:2], ["gh-proxy.org", "gh-proxy.com"])
        self.assertEqual(config.parse_conf()["components"]["mirror_order"],
                         "gh-proxy.org,gh-proxy.com")
        self.assertTrue(list((self.tmp / "backups").glob("llama.conf.*.ini")))
        official = "https://github.com/x"
        self.assertEqual(
            M.source_urls(official, ["https://gh-proxy.com/x", "https://gh-proxy.org/x"]),
            [official, "https://gh-proxy.org/x", "https://gh-proxy.com/x"])

    def test_environment_overrides_saved_config_but_save_still_persists(self):
        with mock.patch.object(assets, "COMPONENT_INDEX",
                               str(ROOT / "panel" / "components.index.json")), \
             mock.patch.dict("os.environ", {M.MIRROR_ORDER_ENV: "gh-proxy.org"}):
            status, body = self.call({"order": ["gh-proxy.com"]})
        self.assertEqual(status, 200, body)
        info = body["mirrorOrder"]
        self.assertEqual(info["source"], "env")
        self.assertEqual(info["env"], "gh-proxy.org")
        self.assertEqual(info["configured"], ["gh-proxy.com"])
        self.assertEqual(info["effective"][:2], ["gh-proxy.org", "gh-proxy.com"])
        self.assertEqual(config.parse_conf()["components"]["mirror_order"], "gh-proxy.com")

    def test_unknown_mirror_is_rejected_without_writing(self):
        before = self.conf.read_bytes()
        with mock.patch.object(assets, "COMPONENT_INDEX",
                               str(ROOT / "panel" / "components.index.json")):
            status, body = self.call({"order": "evil.example"})
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])
        self.assertIn("evil.example", body["error"])
        self.assertEqual(self.conf.read_bytes(), before)
        self.assertFalse((self.tmp / "backups").exists())

    def test_reset_clears_saved_order(self):
        with mock.patch.object(assets, "COMPONENT_INDEX",
                               str(ROOT / "panel" / "components.index.json")):
            self.call({"order": "gh-proxy.org"})
            status, body = self.call({"reset": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["mirrorOrder"]["source"], "index")
        self.assertEqual(config.parse_conf()["components"]["mirror_order"], "")


if __name__ == "__main__":
    unittest.main()
