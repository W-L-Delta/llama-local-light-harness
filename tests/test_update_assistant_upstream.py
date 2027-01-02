# -*- coding: utf-8 -*-
"""更新检查可选上游查询测试：GitHub/npm 解析、重定向/SSRF、限额、超时、缓存与降级。

全部注入假传输或只调用不联网的 URL 校验；真实 net.http_request 只用于验证
127.0.0.1 在发起连接前被 SSRF 拒绝，不会访问网络。
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "tests"))

from core import net  # noqa: E402
from core.component_index import ComponentIndex  # noqa: E402
from core.update_assistant_upstream import (  # noqa: E402
    DEFAULT_MAX_BYTES, NETWORK_ENV, RemoteSource, UpstreamClient, clear_cache, sources_for,
)
from test_update_assistant import (  # noqa: E402
    VARIANT, TlhUpdateCase, make_index, variant_spec,
)

GITHUB_HOMEPAGE = "https://github.com/W-L-Delta/llama-local-light-harness/releases"
GITHUB_RELEASES = ("https://api.github.com/repos/W-L-Delta/llama-local-light-harness/"
                   "releases?per_page=30")
GITHUB_TAGS = ("https://api.github.com/repos/W-L-Delta/llama-local-light-harness/"
               "tags?per_page=100")


def json_response(obj, *, status=200, headers=None, truncated=False):
    text = json.dumps(obj, ensure_ascii=False)
    return {
        "status": status, "headers": headers or {"Content-Type": "application/json"},
        "text": text, "raw_bytes": len(text.encode("utf-8")),
        "truncated": truncated, "url": "",
    }


def redirect_response(location, status=302):
    return {
        "status": status, "headers": {"Location": location},
        "text": "", "raw_bytes": 0, "truncated": False, "url": "",
    }


class Transport:
    """按调用顺序返回预置响应或抛出预置异常，并记录每次调用。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, timeout, max_bytes):
        self.calls.append({
            "url": url, "headers": dict(headers),
            "timeout": timeout, "max_bytes": max_bytes,
        })
        if not self.responses:
            raise AssertionError("unexpected upstream request: " + url)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def github_source(**overrides):
    values = {
        "kind": "github", "key": "github:W-L-Delta/llama-local-light-harness",
        "label": "GitHub Releases", "url": GITHUB_RELEASES,
        "headers": (("Accept", "application/vnd.github+json"),),
        "allowed_hosts": ("api.github.com", "github.com"),
        "repo": "W-L-Delta/llama-local-light-harness",
    }
    values.update(overrides)
    return RemoteSource(**values)


def npm_source(**overrides):
    values = {
        "kind": "npm", "key": "npm:registry.npmjs.org:@scope/pkg",
        "label": "npm registry", "url": "https://registry.npmjs.org/@scope/pkg",
        "headers": (("Accept", "application/vnd.npm.install-v1+json"),),
        "allowed_hosts": ("registry.npmjs.org",),
        "package": "@scope/pkg", "registry": "https://registry.npmjs.org",
    }
    values.update(overrides)
    return RemoteSource(**values)


class GitHubClientTests(unittest.TestCase):
    def setUp(self):
        clear_cache()
        self.addCleanup(clear_cache)

    def test_releases_parse_latest_stable_and_ignore_non_semver(self):
        transport = Transport([json_response([
            {"tag_name": "v0.6.0-rc.1", "draft": False},
            {"tag_name": "v0.5.0", "draft": False, "assets": [
                {"name": "TLH-v0.5.0-win.zip", "size": 987654,
                 "digest": "sha256:" + "f" * 64},
            ]},
            {"tag_name": "nightly", "draft": False},
            {"tag_name": "v0.7.0", "draft": True},
            {"tag_name": "release-1.2.3", "draft": False},
        ])])
        client = UpstreamClient(fetch=transport, cache={})
        result = client.query_source(github_source())
        self.assertTrue(result["ok"])
        self.assertEqual(result["endpoint"], "releases")
        self.assertEqual(result["versions"], ["0.6.0-rc.1", "0.5.0"])
        self.assertEqual(result["versionCount"], 2)
        self.assertEqual(result["latestVersion"], "0.5.0")
        self.assertEqual(result["latestTag"], "v0.5.0")
        self.assertEqual(result["newestVersion"], "0.6.0-rc.1")
        self.assertEqual(result["ignoredTags"], ["nightly", "release-1.2.3"])
        self.assertEqual(result["requests"], 1)
        self.assertFalse(result["cached"])
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("assets", result)
        self.assertNotIn("987654", serialized)
        self.assertNotIn("f" * 64, serialized)
        call = transport.calls[0]
        self.assertEqual(call["url"], GITHUB_RELEASES)
        self.assertEqual(call["headers"]["Accept"], "application/vnd.github+json")
        self.assertEqual(call["max_bytes"], DEFAULT_MAX_BYTES)
        self.assertGreater(call["timeout"], 0)

    def test_empty_releases_falls_back_to_tags(self):
        transport = Transport([
            json_response([]),
            json_response([
                {"name": "v0.4.0"}, {"name": "0.3.9"}, {"name": "nightly"},
            ]),
        ])
        client = UpstreamClient(fetch=transport, cache={})
        result = client.query_source(github_source())
        self.assertTrue(result["ok"])
        self.assertEqual(result["endpoint"], "tags")
        self.assertEqual(result["latestVersion"], "0.4.0")
        self.assertEqual(result["latestTag"], "v0.4.0")
        self.assertEqual(result["versionCount"], 2)
        self.assertEqual(result["requests"], 2)
        self.assertEqual([call["url"] for call in transport.calls],
                         [GITHUB_RELEASES, GITHUB_TAGS])

    def test_cache_avoids_transport_and_expires_by_ttl(self):
        now = {"value": 100.0}
        transport = Transport([
            json_response([{"tag_name": "v0.5.0", "draft": False}]),
            json_response([{"tag_name": "v0.6.0", "draft": False}]),
        ])
        client = UpstreamClient(fetch=transport, cache={}, cache_ttl=60.0,
                                clock=lambda: now["value"])
        first = client.query_source(github_source())
        self.assertTrue(first["ok"])
        self.assertEqual(first["requests"], 1)
        self.assertFalse(first["cached"])
        second = client.query_source(github_source())
        self.assertEqual(second["latestVersion"], "0.5.0")
        self.assertEqual(second["requests"], 0)
        self.assertTrue(second["cached"])
        self.assertEqual(len(transport.calls), 1)
        now["value"] = 161.0
        third = client.query_source(github_source())
        self.assertEqual(third["latestVersion"], "0.6.0")
        self.assertEqual(third["requests"], 1)
        self.assertFalse(third["cached"])
        self.assertEqual(len(transport.calls), 2)

    def test_failures_are_not_cached_and_degrade(self):
        transport = Transport([
            OSError("connection refused"),
            json_response([{"tag_name": "v0.5.0", "draft": False}]),
        ])
        client = UpstreamClient(fetch=transport, cache={})
        failed = client.query_source(github_source())
        self.assertFalse(failed["ok"])
        self.assertFalse(failed["reachable"])
        self.assertEqual(failed["code"], "network")
        self.assertIn("OSError", failed["error"])
        self.assertEqual(failed["requests"], 1)
        self.assertEqual(failed["versions"], [])
        retry = client.query_source(github_source())
        self.assertTrue(retry["ok"])
        self.assertEqual(retry["requests"], 1)
        self.assertEqual(len(transport.calls), 2)

    def test_timeout_and_http_status_map_to_codes(self):
        cases = [
            (TimeoutError("slow"), "timeout"),
            (net.HTTPTimeout("total limit"), "timeout"),
            (json_response({"message": "rate limited"}, status=403), "http_status"),
            ({"status": 200, "headers": {}, "text": "not-json", "raw_bytes": 8,
              "truncated": False}, "invalid_json"),
        ]
        for response, code in cases:
            with self.subTest(code=code):
                client = UpstreamClient(fetch=Transport([response]), cache={})
                result = client.query_source(github_source())
                self.assertFalse(result["ok"])
                self.assertEqual(result["code"], code)
                self.assertEqual(result["requests"], 1)

    def test_allowed_redirect_is_followed(self):
        target = "https://api.github.com/repos/W-L-Delta/renamed/releases?per_page=30"
        transport = Transport([
            redirect_response(target, status=301),
            json_response([{"tag_name": "v0.5.0", "draft": False}]),
        ])
        client = UpstreamClient(fetch=transport, cache={})
        result = client.query_source(github_source())
        self.assertTrue(result["ok"])
        self.assertEqual(result["requests"], 2)
        self.assertEqual(result["redirects"], 1)
        self.assertEqual(transport.calls[1]["url"], target)

    def test_malicious_redirect_targets_are_blocked_before_following(self):
        targets = [
            "http://169.254.169.254/latest/meta-data",
            "https://evil.example/releases",
            "https://127.0.0.1/releases",
            "https://api.github.com:8443/releases",
            "https://api.github.com@evil.example/releases",
            "file:///C:/Windows/win.ini",
        ]
        for target in targets:
            with self.subTest(target=target):
                transport = Transport([
                    redirect_response(target),
                    json_response([{"tag_name": "v0.5.0", "draft": False}]),
                ])
                client = UpstreamClient(fetch=transport, cache={})
                result = client.query_source(github_source())
                self.assertFalse(result["ok"])
                self.assertEqual(result["code"], "blocked")
                self.assertIn("重定向被拒绝", result["error"])
                self.assertEqual(result["requests"], 1)
                self.assertEqual(len(transport.calls), 1)

    def test_direct_malicious_source_url_never_reaches_transport(self):
        cases = [
            github_source(url="http://127.0.0.1:8090/x", allowed_hosts=("127.0.0.1",)),
            github_source(url="https://127.0.0.1/x", allowed_hosts=("127.0.0.1",)),
            github_source(url="https://localhost/x", allowed_hosts=("localhost",)),
            github_source(url="https://evil.example/x",
                          allowed_hosts=("api.github.com",)),
            github_source(url="https://api.github.com:8443/x"),
            github_source(url="https://api.github.com@evil.example/x",
                          allowed_hosts=("evil.example",)),
        ]
        for source in cases:
            with self.subTest(url=source.url):
                transport = Transport([])
                client = UpstreamClient(fetch=transport, cache={})
                result = client.query_source(source)
                self.assertFalse(result["ok"])
                self.assertEqual(result["code"], "blocked")
                self.assertEqual(result["requests"], 0)
                self.assertEqual(transport.calls, [])

    def test_net_rejects_private_address_before_connect(self):
        with self.assertRaises(net.SSRFBlocked):
            net.http_request("http://127.0.0.1:9/", timeout=0.1)

    def test_response_size_limit_and_missing_location(self):
        big = {"status": 200, "headers": {}, "text": "x" * 200, "raw_bytes": 200,
               "truncated": False}
        client = UpstreamClient(fetch=Transport([big]), max_bytes=64, cache={})
        result = client.query_source(github_source())
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "too_large")
        truncated = {"status": 200, "headers": {}, "text": "{}", "raw_bytes": 2,
                     "truncated": True}
        client = UpstreamClient(fetch=Transport([truncated]), cache={})
        result = client.query_source(github_source())
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "too_large")
        no_location = {"status": 302, "headers": {}, "text": "", "raw_bytes": 0,
                       "truncated": False}
        client = UpstreamClient(fetch=Transport([no_location]), cache={})
        result = client.query_source(github_source())
        self.assertEqual(result["code"], "bad_redirect")

    def test_redirect_loop_stops_after_limit(self):
        responses = [redirect_response(GITHUB_RELEASES)] * 4
        transport = Transport(responses)
        client = UpstreamClient(fetch=transport, cache={})
        result = client.query_source(github_source())
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "too_many_redirects")
        self.assertEqual(result["requests"], 4)
        self.assertEqual(len(transport.calls), 4)


class NpmClientTests(unittest.TestCase):
    def setUp(self):
        clear_cache()
        self.addCleanup(clear_cache)

    def test_dist_tags_and_versions_are_parsed(self):
        packument = {
            "dist-tags": {"latest": "3.1.0", "next": "4.0.0-beta.1", "bad": "nightly"},
            "versions": {
                "3.0.0": {}, "3.1.0": {"dist": {
                    "tarball": "https://registry.npmjs.org/x/-/x-3.1.0.tgz",
                    "integrity": "sha512-" + "b" * 40, "shasum": "c" * 40,
                }}, "4.0.0-beta.1": {}, "not-a-version": {},
            },
        }
        transport = Transport([json_response(packument)])
        client = UpstreamClient(fetch=transport, cache={})
        result = client.query_source(npm_source())
        self.assertTrue(result["ok"])
        self.assertEqual(result["endpoint"], "packument")
        self.assertEqual(result["latestVersion"], "3.1.0")
        self.assertEqual(result["latestTag"], "3.1.0")
        self.assertEqual(result["newestVersion"], "4.0.0-beta.1")
        self.assertEqual(result["versions"], ["4.0.0-beta.1", "3.1.0", "3.0.0"])
        self.assertEqual(result["versionCount"], 3)
        self.assertEqual(result["distTags"]["latest"], "3.1.0")
        self.assertEqual(result["distTags"]["next"], "4.0.0-beta.1")
        self.assertEqual(result["ignoredTags"], ["not-a-version"])
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("tarball", serialized)
        self.assertNotIn("integrity", serialized)
        self.assertNotIn("b" * 40, serialized)
        self.assertNotIn("c" * 40, serialized)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://registry.npmjs.org/@scope/pkg")
        self.assertEqual(call["headers"]["Accept"], "application/vnd.npm.install-v1+json")

    def test_missing_latest_dist_tag_uses_highest_stable(self):
        packument = {"dist-tags": {"next": "2.0.0-rc.1"},
                     "versions": {"1.0.0": {}, "2.0.0-rc.1": {}}}
        client = UpstreamClient(fetch=Transport([json_response(packument)]), cache={})
        result = client.query_source(npm_source())
        self.assertTrue(result["ok"])
        self.assertEqual(result["latestVersion"], "1.0.0")
        self.assertEqual(result["newestVersion"], "2.0.0-rc.1")


class SourceDerivationTests(unittest.TestCase):
    def test_github_repo_from_component_homepage(self):
        index = make_index([{
            "version": "1.0.0",
            "variants": {"win-x64-cpu": {
                "platform": "win32", "arch": "x64", "installType": "link-only",
                "entry": "bin/tlh.exe", "url": "",
            }},
        }])
        index["components"][0]["homepage"] = GITHUB_HOMEPAGE
        spec = ComponentIndex.from_dict(index).component("tlh")
        sources = sources_for(spec)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].kind, "github")
        self.assertEqual(sources[0].url, GITHUB_RELEASES)
        self.assertEqual(sources[0].repo, "W-L-Delta/llama-local-light-harness")
        self.assertIn("api.github.com", sources[0].allowed_hosts)

    def test_npm_registry_source_is_derived_from_index_package(self):
        index = {
            "schemaVersion": 1,
            "components": [{
                "id": "mcp.pkg", "name": "Pkg",
                "versions": [{
                    "version": "2.0.0",
                    "variants": {"win-x64-node": {
                        "platform": "win32", "arch": "x64", "backend": "node",
                        "url": "https://registry.npmjs.org/@scope/pkg/-/pkg-2.0.0.tgz",
                        "size": 10, "sha256": "a" * 64, "installType": "node-package",
                        "entry": "index.js",
                        "package": {"manager": "npm", "name": "@scope/pkg",
                                    "version": "2.0.0",
                                    "registry": "https://registry.npmjs.org/"},
                    }},
                }],
            }],
        }
        spec = ComponentIndex.from_dict(index).component("mcp.pkg")
        sources = sources_for(spec)
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0].kind, "npm")
        self.assertEqual(sources[0].url,
                         "https://registry.npmjs.org/@scope%2Fpkg")
        self.assertEqual(sources[0].package, "@scope/pkg")
        self.assertEqual(sources[0].allowed_hosts, ("registry.npmjs.org",))
        transport = Transport([json_response({
            "dist-tags": {"latest": "2.1.0"},
            "versions": {"2.0.0": {}, "2.1.0": {}},
        })])
        report = UpstreamClient(fetch=transport, cache={}).query(sources)
        self.assertTrue(report["available"])
        self.assertEqual(report["latestVersion"], "2.1.0")
        self.assertFalse(report["degraded"])
        self.assertEqual(report["versionCount"], 2)

    def test_no_upstream_is_reported_without_transport(self):
        index = make_index([{
            "version": "1.0.0",
            "variants": {"win-x64-cpu": {
                "platform": "win32", "arch": "x64", "installType": "link-only",
                "entry": "bin/tlh.exe", "url": "",
            }},
        }])
        index["components"][0]["homepage"] = "https://example.invalid/releases"
        spec = ComponentIndex.from_dict(index).component("tlh")
        self.assertEqual(sources_for(spec), [])
        transport = Transport([])
        report = UpstreamClient(fetch=transport, cache={}).query([])
        self.assertFalse(report["configured"])
        self.assertFalse(report["available"])
        self.assertFalse(report["networkUsed"])
        self.assertEqual(report["errors"][0]["code"], "no_upstream")
        self.assertTrue(report["degraded"])
        self.assertEqual(transport.calls, [])


class CheckIntegrationTests(TlhUpdateCase):
    def setUp(self):
        super().setUp()
        clear_cache()
        self.addCleanup(clear_cache)

    def _index(self, *, with_homepage=True):
        old_archive = self.tlh_archive("tlh-1.0.0.zip", "old")
        new_archive = self.tlh_archive("tlh-1.1.0.zip", "new")
        index = make_index([
            {"version": "1.0.0", "variants": {VARIANT: variant_spec(old_archive)}},
            {"version": "1.1.0", "variants": {VARIANT: variant_spec(new_archive)}},
        ], recommended={"version": "1.1.0", "variant": VARIANT})
        if with_homepage:
            index["components"][0]["homepage"] = GITHUB_HOMEPAGE
        return index, new_archive

    def test_default_check_does_not_touch_network(self):
        index, _archive = self._index()
        self.manager_for(index, {})
        with mock.patch.object(net, "http_request",
                               side_effect=AssertionError("network must stay off")) as fetch:
            result = self.assistant.check("1.0.0", index)
            self.assertFalse(result["networkUsed"])
            self.assertIsNone(result["upstream"])
            self.assertEqual(result["latest"]["version"], "1.1.0")
            self.assertEqual(fetch.call_count, 0)
            explicit_off = self.assistant.check("1.0.0", index, network=False)
            self.assertIsNone(explicit_off["upstream"])
            self.assertEqual(fetch.call_count, 0)

    def test_network_reports_newer_remote_without_inventing_assets(self):
        index, _archive = self._index()
        self.manager_for(index, {})
        releases = [{"tag_name": "v1.2.0", "draft": False}]
        with mock.patch.object(net, "http_request",
                               return_value=json_response(releases)) as fetch:
            result = self.assistant.check("1.0.0", index, network=True)
        self.assertTrue(result["ok"])
        self.assertTrue(result["networkUsed"])
        self.assertEqual(result["latest"]["version"], "1.1.0")
        self.assertEqual(result["bestCompatible"]["version"], "1.1.0")
        self.assertEqual([item["version"] for item in result["candidates"]], ["1.1.0"])
        self.assertNotIn("1.2.0", json.dumps(result["candidates"], ensure_ascii=False))
        upstream = result["upstream"]
        self.assertTrue(upstream["available"])
        self.assertEqual(upstream["latestVersion"], "1.2.0")
        self.assertEqual(upstream["latestTag"], "v1.2.0")
        self.assertEqual(upstream["indexLatestVersion"], "1.1.0")
        self.assertFalse(upstream["inIndex"])
        self.assertTrue(upstream["needsIndexUpdate"])
        self.assertTrue(upstream["updateAvailable"])
        self.assertTrue(upstream["assetMetadataFromIndex"])
        self.assertTrue(upstream["sources"][0]["ok"])
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs["method"], "GET")

    def test_remote_matching_index_keeps_existing_result(self):
        index, _archive = self._index()
        self.manager_for(index, {})
        releases = [{"tag_name": "v1.1.0", "draft": False}]
        with mock.patch.object(net, "http_request",
                               return_value=json_response(releases)):
            result = self.assistant.check("1.0.0", index, network=True)
        self.assertEqual(result["latest"]["version"], "1.1.0")
        self.assertEqual(result["bestCompatible"]["version"], "1.1.0")
        upstream = result["upstream"]
        self.assertTrue(upstream["inIndex"])
        self.assertFalse(upstream["needsIndexUpdate"])
        self.assertTrue(upstream["updateAvailable"])
        self.assertEqual(upstream["latestVersion"], "1.1.0")

    def test_network_failure_and_timeout_degrade_to_local_result(self):
        index, _archive = self._index()
        self.manager_for(index, {})
        cases = [(OSError("connection refused"), "network"),
                 (net.HTTPTimeout("slow"), "timeout")]
        for error, code in cases:
            with self.subTest(code=code):
                clear_cache()
                with mock.patch.object(net, "http_request", side_effect=error):
                    result = self.assistant.check("1.0.0", index, network=True)
                self.assertTrue(result["ok"])
                self.assertEqual(result["latest"]["version"], "1.1.0")
                self.assertTrue(result["networkUsed"])
                upstream = result["upstream"]
                self.assertFalse(upstream["reachable"])
                self.assertTrue(upstream["degraded"])
                self.assertEqual(upstream["errors"][0]["code"], code)
                self.assertFalse(upstream["needsIndexUpdate"])

    def test_redirect_to_metadata_address_is_not_followed(self):
        index, _archive = self._index()
        self.manager_for(index, {})
        response = redirect_response("http://169.254.169.254/latest/meta-data")
        with mock.patch.object(net, "http_request", return_value=response) as fetch:
            result = self.assistant.check("1.0.0", index, network=True)
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(result["ok"])
        upstream = result["upstream"]
        self.assertFalse(upstream["reachable"])
        self.assertEqual(upstream["errors"][0]["code"], "blocked")
        self.assertEqual(result["latest"]["version"], "1.1.0")

    def test_successful_upstream_is_cached_across_checks(self):
        index, _archive = self._index()
        self.manager_for(index, {})
        releases = [{"tag_name": "v1.2.0", "draft": False}]
        with mock.patch.object(net, "http_request",
                               return_value=json_response(releases)) as fetch:
            first = self.assistant.check("1.0.0", index, network=True)
            second = self.assistant.check("1.0.0", index, network=True)
        self.assertEqual(fetch.call_count, 1)
        self.assertTrue(first["networkUsed"])
        self.assertTrue(first["upstream"]["sources"][0]["requests"] >= 1)
        self.assertFalse(second["networkUsed"])
        self.assertTrue(second["upstream"]["cached"])
        self.assertEqual(second["upstream"]["latestVersion"], "1.2.0")
        self.assertEqual(second["latest"]["version"], "1.1.0")

    def test_index_without_upstream_degrades_without_network(self):
        index, _archive = self._index(with_homepage=False)
        self.manager_for(index, {})
        with mock.patch.object(net, "http_request",
                               side_effect=AssertionError("no upstream to query")) as fetch:
            result = self.assistant.check("1.0.0", index, network=True)
        self.assertFalse(result["networkUsed"])
        self.assertTrue(result["ok"])
        upstream = result["upstream"]
        self.assertFalse(upstream["configured"])
        self.assertFalse(upstream["available"])
        self.assertEqual(upstream["errors"][0]["code"], "no_upstream")
        self.assertEqual(fetch.call_count, 0)

    def test_env_constant_name_is_documented_by_value(self):
        self.assertEqual(NETWORK_ENV, "TLH_UPDATE_CHECK_NETWORK")

if __name__ == "__main__":
    unittest.main()
