# -*- coding: utf-8 -*-
"""更新检查网络开关的 API 测试：默认关闭、payload/环境变量开启、降级与缓存。

全部在 tmp 安装根/组件根里用假传输断言，不访问网络。
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from api import post_update_assistant as routes  # noqa: E402
from core import net  # noqa: E402
from core.update_assistant_upstream import clear_cache  # noqa: E402
from test_update_assistant_api import UpdateApiCase  # noqa: E402
from test_update_assistant_upstream import (  # noqa: E402
    GITHUB_HOMEPAGE, json_response, redirect_response,
)


class UpdateCheckNetworkApiTests(UpdateApiCase):
    def setUp(self):
        super().setUp()
        clear_cache()
        self.addCleanup(clear_cache)

    def _use_github_homepage(self):
        self.index["components"][0]["homepage"] = GITHUB_HOMEPAGE

    @staticmethod
    def _releases(*tags):
        return json_response([{"tag_name": tag, "draft": False} for tag in tags])

    def test_default_check_never_calls_network(self):
        self._use_github_homepage()
        with mock.patch.dict(os.environ, {routes.UPDATE_NETWORK_ENV: "0"}):
            with mock.patch.object(
                    net, "http_request",
                    side_effect=AssertionError("network must stay off")) as fetch:
                status, body = self.call(routes.post_update_check, {})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["networkUsed"])
        self.assertIsNone(body["upstream"])
        self.assertEqual(fetch.call_count, 0)
        self.assertEqual(body["latest"]["version"], "1.1.0")
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch)
        self.assert_install_root_old()

    def test_payload_network_true_queries_github_and_keeps_local_assets(self):
        self._use_github_homepage()
        with mock.patch.object(net, "http_request",
                               return_value=self._releases("v2.0.0")) as fetch:
            status, body = self.call(routes.post_update_check, {"network": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        self.assertTrue(body["networkUsed"])
        self.assertEqual(body["latest"]["version"], "1.1.0")
        self.assertEqual(body["bestCompatible"]["version"], "1.1.0")
        self.assertEqual(body["targetVersion"], "1.1.0")
        self.assertEqual([item["version"] for item in body["candidates"]], ["1.1.0"])
        upstream = body["upstream"]
        self.assertEqual(upstream["latestVersion"], "2.0.0")
        self.assertEqual(upstream["latestTag"], "v2.0.0")
        self.assertFalse(upstream["inIndex"])
        self.assertTrue(upstream["needsIndexUpdate"])
        self.assertTrue(upstream["updateAvailable"])
        self.assertTrue(upstream["assetMetadataFromIndex"])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(len(self.fetch_calls), self.baseline_fetch)
        self.assert_install_root_old()

    def test_env_flag_enables_network_when_payload_absent(self):
        self._use_github_homepage()
        with mock.patch.dict(os.environ, {routes.UPDATE_NETWORK_ENV: "1"}):
            with mock.patch.object(net, "http_request",
                                   return_value=self._releases("v2.0.0")) as fetch:
                status, body = self.call(routes.post_update_check, {})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["networkUsed"])
        self.assertEqual(body["upstream"]["latestVersion"], "2.0.0")
        self.assertTrue(body["upstream"]["needsIndexUpdate"])
        self.assertEqual(fetch.call_count, 1)

    def test_explicit_false_overrides_env_flag(self):
        self._use_github_homepage()
        with mock.patch.dict(os.environ, {routes.UPDATE_NETWORK_ENV: "1"}):
            with mock.patch.object(
                    net, "http_request",
                    side_effect=AssertionError("explicit off must win")) as fetch:
                status, body = self.call(routes.post_update_check, {"network": False})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["networkUsed"])
        self.assertIsNone(body["upstream"])
        self.assertEqual(fetch.call_count, 0)

    def test_network_failure_and_timeout_degrade_with_http_200(self):
        self._use_github_homepage()
        cases = [(OSError("connection refused"), "network"),
                 (net.HTTPTimeout("slow"), "timeout")]
        for error, code in cases:
            with self.subTest(code=code):
                clear_cache()
                with mock.patch.object(net, "http_request", side_effect=error):
                    status, body = self.call(routes.post_update_check, {"network": True})
                self.assertEqual(status, 200, body)
                self.assertTrue(body["ok"])
                self.assertEqual(body["latest"]["version"], "1.1.0")
                self.assertTrue(body["networkUsed"])
                upstream = body["upstream"]
                self.assertFalse(upstream["reachable"])
                self.assertTrue(upstream["degraded"])
                self.assertEqual(upstream["errors"][0]["code"], code)
                self.assertFalse(upstream["needsIndexUpdate"])

    def test_network_redirect_to_metadata_is_blocked(self):
        self._use_github_homepage()
        response = redirect_response("http://169.254.169.254/latest/meta-data")
        with mock.patch.object(net, "http_request", return_value=response) as fetch:
            status, body = self.call(routes.post_update_check, {"network": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(body["upstream"]["errors"][0]["code"], "blocked")
        self.assertEqual(body["latest"]["version"], "1.1.0")

    def test_network_success_is_cached_between_api_calls(self):
        self._use_github_homepage()
        with mock.patch.object(net, "http_request",
                               return_value=self._releases("v2.0.0")) as fetch:
            first_status, first = self.call(
                routes.post_update_check, {"network": True})
            second_status, second = self.call(
                routes.post_update_check, {"network": True})
        self.assertEqual(first_status, 200, first)
        self.assertEqual(second_status, 200, second)
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(first["networkUsed"])
        self.assertFalse(second["networkUsed"])
        self.assertTrue(second["upstream"]["cached"])
        self.assertEqual(second["upstream"]["latestVersion"], "2.0.0")
        self.assertEqual(second["latest"]["version"], "1.1.0")

    def test_status_and_stage_ignore_network_env(self):
        self._use_github_homepage()
        with mock.patch.dict(os.environ, {routes.UPDATE_NETWORK_ENV: "1"}):
            with mock.patch.object(
                    net, "http_request",
                    side_effect=AssertionError("status/stage must stay local")) as fetch:
                status, body = self.call(routes.post_update_status)
                self.assertEqual(status, 200, body)
                self.assertFalse(body["check"]["networkUsed"])
                self.assertIsNone(body["check"]["upstream"])
                stage_status, stage_body = self.call(routes.post_update_stage, {})
        self.assertEqual(stage_status, 200, stage_body)
        self.assertTrue(stage_body["staged"])
        self.assertEqual(stage_body["targetVersion"], "1.1.0")
        self.assertEqual(fetch.call_count, 0)

    def test_remote_only_version_cannot_be_staged_without_index_entry(self):
        self._use_github_homepage()
        with mock.patch.object(net, "http_request",
                               return_value=self._releases("v2.0.0")):
            status, body = self.call(routes.post_update_check, {"network": True})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["upstream"]["latestVersion"], "2.0.0")
        status, body = self.call(routes.post_update_stage, {"version": "2.0.0"})
        self.assertEqual(status, 409, body)
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "version_not_available")
        self.assert_install_root_old()


if __name__ == "__main__":
    unittest.main()
