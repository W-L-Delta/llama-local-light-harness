# -*- coding: utf-8 -*-
"""组件断点续传、进度与验签接线测试（默认下载器 + 管理器）。

全部使用 tmp 目录与内存响应，不联网、不启动进程。
"""
import hashlib
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import component_errors as E  # noqa: E402
from core import component_fetch as F  # noqa: E402
from core import components as C  # noqa: E402

ID = "mcp.demo"
WIN = "win-x64-cpu"
URL = "https://example.invalid/tool.bin"
MIRROR = "https://mirror.invalid/tool.bin"
CONTENT = b"0123456789abcdef"
SHA = hashlib.sha256(CONTENT).hexdigest()
MESSAGE = b"tlh-component-signature-test-vector-v1\n"
SIGNATURE = (
    "bA7Y0l+rLEg7yIMEepVEsRqZ2UfLUFhhjkiVH6Fqllp/G4FxEOJbIjLZLXLrYqEoP4RDkUpKg+k0k3vlik0oOV"
    "wc/3p9iGnl2FDSq3gpden84das446h+w/JcR+NNX3VwZwYK8YnoPzihKqZpeVvtFvYtI4ijQN76CJ9tAguvs0r"
    "tKnBJrrXpBqEjRI+K/WpBIX+eR+/bt8FQULmsnLL86JqroyH68rmDvg363Jkm5KZZhrap9U8m9Hag//fhu88AB"
    "bQWRcbviMRL9bErTHNFE4F5Pnq70HqUvkh0wCExt+hP5zvAmukcN+nprq/BW4Y6n8lIYxQ9aDU+1tlsk2JcQ=="
)
PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA7Gl1HxS6/UGo4iNMsG7t
Oo/nsidnecAKBbCaNeHQejzJPPcpxXNRK8SFA3l6JLKsHl76Q17Xi5iuR20AaUbK
Ly7neFbEkJ/vVJtmyz7vA4ah9Xq873CGl54+OwLjDPPENXlUAQats/FPR05SgVRe
xKzfdG571NbUPdWqqG0E7I5CVc203YMIB7dRh57r/w8JBSp7lXkknVHEZImB6hO/
hLq4bOeiU2GvW6zD7yaqtW5GvhGk/ErL2FQUskkeLWjhH/kZBY9zWuy2zXin3EAu
Jv+pK6pfazsH+Q4Vdk6wK5O4IsbS4JD9K1AzmQsjJJGIiwdIUpLsJRDy5LvC0jUY
QQIDAQAB
-----END PUBLIC KEY-----
"""


class Response:
    def __init__(self, data=b"", headers=None, status=200, chunks=None, on_read=None):
        self.chunks = list(chunks) if chunks is not None else ([data] if data else [])
        self.headers = headers or {}
        self.status = status
        self.closed = False
        self.on_read = on_read
        self.reads = 0

    def read(self, size=-1):
        self.reads += 1
        if self.on_read:
            self.on_read(self.reads)
        if not self.chunks:
            return b""
        chunk = self.chunks.pop(0)
        if size is not None and size > 0 and len(chunk) > size:
            self.chunks.insert(0, chunk[size:])
            chunk = chunk[:size]
        return chunk

    def close(self):
        self.closed = True


class Opener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def meta_for(total=None, etag='"v1"', modified=""):
    if total is None:
        total = len(CONTENT)
    return {"etag": etag, "lastModified": modified, "total": total,
            "expectedSize": total}


class FetchResumeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-resume-")
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def part(self, prefix, meta):
        dest = self.tmp / "a.part"
        dest.write_bytes(prefix)
        if meta is not None:
            (self.tmp / "a.part.json").write_text(json.dumps(meta), encoding="utf-8")
        return dest

    def test_resume_with_strong_etag_via_206(self):
        dest = self.part(CONTENT[:6], meta_for())
        response = Response(headers={
            "Content-Length": "10", "Content-Range": "bytes 6-15/16", "ETag": '"v1"',
        }, status=206, chunks=[CONTENT[6:10], CONTENT[10:]])
        opener = Opener([response])
        written = F.default_download(URL, dest, max_bytes=100, opener=opener,
                                     expected_size=16)
        self.assertEqual(written, 16)
        self.assertEqual(dest.read_bytes(), CONTENT)
        request = opener.requests[0]
        self.assertEqual(request.get_header("Range"), "bytes=6-")
        self.assertEqual(request.get_header("If-range"), '"v1"')
        self.assertTrue(response.closed)
        meta = json.loads((self.tmp / "a.part.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["total"], 16)
        self.assertEqual(meta["etag"], '"v1"')

    def test_resume_with_last_modified_when_no_strong_etag(self):
        dest = self.part(CONTENT[:4], meta_for(etag="", modified="Wed, 21 Oct 2015 07:28:00 GMT"))
        response = Response(headers={
            "Content-Range": "bytes 4-15/16", "Last-Modified": "Wed, 21 Oct 2015 07:28:00 GMT",
        }, status=206, data=CONTENT[4:])
        opener = Opener([response])
        self.assertEqual(F.default_download(URL, dest, max_bytes=100, opener=opener,
                                            expected_size=16), 16)
        self.assertEqual(opener.requests[0].get_header("If-range"),
                         "Wed, 21 Oct 2015 07:28:00 GMT")
        self.assertEqual(dest.read_bytes(), CONTENT)

    def test_weak_etag_or_missing_meta_restarts_from_zero(self):
        dest = self.part(CONTENT[:6], meta_for(etag='W/"weak"'))
        opener = Opener([Response(CONTENT, {"Content-Length": "16", "ETag": '"v2"'})])
        self.assertEqual(F.default_download(URL, dest, max_bytes=100, opener=opener,
                                            expected_size=16), 16)
        self.assertIsNone(opener.requests[0].get_header("Range"))
        self.assertEqual(dest.read_bytes(), CONTENT)
        dest2 = self.tmp / "b.part"
        dest2.write_bytes(b"old-prefix")
        opener2 = Opener([Response(CONTENT, {"Content-Length": "16"})])
        self.assertEqual(F.default_download(URL, dest2, max_bytes=100, opener=opener2,
                                            expected_size=16), 16)
        self.assertIsNone(opener2.requests[0].get_header("Range"))
        self.assertEqual(dest2.read_bytes(), CONTENT)

    def test_200_fallback_when_server_ignores_range(self):
        dest = self.part(CONTENT[:6], meta_for(etag='"v1"'))
        response = Response(CONTENT, {"Content-Length": "16", "ETag": '"v2"'})
        opener = Opener([response])
        self.assertEqual(F.default_download(URL, dest, max_bytes=100, opener=opener,
                                            expected_size=16), 16)
        self.assertEqual(opener.requests[0].get_header("Range"), "bytes=6-")
        self.assertEqual(dest.read_bytes(), CONTENT)
        meta = json.loads((self.tmp / "a.part.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["etag"], '"v2"')

    def test_bad_206_content_range_and_total_mismatch_clean_up(self):
        dest = self.part(CONTENT[:6], meta_for())
        bad = Response(headers={"Content-Range": "bytes 4-15/16"}, status=206, data=CONTENT[4:])
        with self.assertRaises(E.DownloadError):
            F.default_download(URL, dest, max_bytes=100, opener=Opener([bad]),
                               expected_size=16)
        self.assertFalse(dest.exists())
        self.assertFalse((self.tmp / "a.part.json").exists())
        dest = self.part(CONTENT[:6], meta_for())
        wrong_total = Response(headers={"Content-Range": "bytes 6-15/32"}, status=206,
                               data=CONTENT[6:])
        with self.assertRaises(E.SizeMismatch):
            F.default_download(URL, dest, max_bytes=100, opener=Opener([wrong_total]),
                               expected_size=16)
        self.assertFalse(dest.exists())
        self.assertFalse((self.tmp / "a.part.json").exists())

    def test_416_discards_prefix_and_retries_once(self):
        dest = self.part(CONTENT[:6], meta_for())
        error = HTTPError(URL, 416, "Range Not Satisfiable", None, None)
        opener = Opener([error, Response(CONTENT, {"Content-Length": "16"})])
        self.assertEqual(F.default_download(URL, dest, max_bytes=100, opener=opener,
                                            expected_size=16), 16)
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(opener.requests[0].get_header("Range"), "bytes=6-")
        self.assertIsNone(opener.requests[1].get_header("Range"))
        self.assertEqual(dest.read_bytes(), CONTENT)
        error.close()

    def test_complete_prefix_skips_network(self):
        dest = self.part(CONTENT, meta_for())

        class Never:
            def open(self, request, timeout=None):
                raise AssertionError("complete prefix must not hit the network")

        self.assertEqual(F.default_download(URL, dest, max_bytes=100, opener=Never(),
                                            expected_size=16), 16)
        self.assertEqual(dest.read_bytes(), CONTENT)

    def test_cancel_mid_stream_and_limit_clean_up(self):
        dest = self.part(CONTENT[:6], meta_for())
        event = threading.Event()

        def on_read(count):
            if count == 1:
                event.set()

        response = Response(headers={"Content-Range": "bytes 6-15/16"}, status=206,
                            chunks=[CONTENT[6:10], CONTENT[10:]], on_read=on_read)
        with self.assertRaises(E.InstallCancelled):
            F.default_download(URL, dest, max_bytes=100, cancel=event, opener=Opener([response]),
                               expected_size=16)
        self.assertFalse(dest.exists())
        self.assertFalse((self.tmp / "a.part.json").exists())
        dest2 = self.tmp / "b.part"
        dest2.write_bytes(CONTENT[:6])
        (self.tmp / "b.part.json").write_text(json.dumps(meta_for()), encoding="utf-8")
        with self.assertRaises(E.DownloadTooLarge):
            F.default_download(URL, dest2, max_bytes=100,
                               opener=Opener([Response(CONTENT, {"Content-Length": "200"})]),
                               expected_size=None)
        self.assertFalse((self.tmp / "b.part.json").exists())

    def test_file_source_overwrites_existing_prefix_without_range(self):
        source = self.tmp / "local.bin"
        source.write_bytes(CONTENT)
        dest = self.tmp / "out.part"
        dest.write_bytes(b"stale")
        self.assertEqual(F.default_download(source.as_uri(), dest, max_bytes=100), 16)
        self.assertEqual(dest.read_bytes(), CONTENT)
        self.assertFalse((self.tmp / "out.part.json").exists())

    def test_progress_reports_resumed_offsets(self):
        dest = self.part(CONTENT[:6], meta_for())
        seen = []
        response = Response(headers={"Content-Range": "bytes 6-15/16"}, status=206,
                            chunks=[CONTENT[6:10], CONTENT[10:]])
        F.default_download(URL, dest, max_bytes=100, opener=Opener([response]),
                           expected_size=16, progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen, [(6, 16), (10, 16), (16, 16)])


class ManagerResumeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tlh-resume-mgr-")
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "components"
        self.addCleanup(self._tmp.cleanup)

    def index(self, content, *, mirrors=(), url=URL, signature=None, version="1.0.0"):
        spec = {
            "url": url, "mirrors": list(mirrors), "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(), "installType": "single-binary",
            "entry": "bin/tool.bin", "files": ["bin/tool.bin"], "command": ["{entry}"],
            "platform": "win32", "arch": "x64",
        }
        if signature is not None:
            spec["signature"] = signature
        return {"schemaVersion": 1, "components": [{
            "id": ID, "name": "Demo", "category": "mcp",
            "recommended": {"version": version, "variant": WIN},
            "versions": [{"version": version, "variants": {WIN: spec}}],
        }]}

    def manager(self, index, **over):
        kwargs = {"root": self.root, "index": index, "platform": "win32", "arch": "x64",
                  "lock_timeout": 5.0}
        kwargs.update(over)
        return C.ComponentManager(**kwargs)

    def tests_clean(self):
        parts = self.root / "cache" / "parts"
        if parts.is_dir():
            self.assertEqual(sorted(p.name for p in parts.iterdir()), [])

    def leftover(self, content):
        part = self.root / "cache" / "parts" / f"{ID}-{hashlib.sha256(content).hexdigest()}.part"
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(content[:6])
        (part.parent / (part.name + ".json")).write_text(
            json.dumps(meta_for(total=len(content))), encoding="utf-8")
        return part

    def test_manager_resumes_leftover_part_and_reports_progress(self):
        part = self.leftover(CONTENT)
        response = Response(headers={"Content-Range": "bytes 6-15/16", "ETag": '"v1"'},
                            status=206, chunks=[CONTENT[6:10], CONTENT[10:]])
        opener = Opener([response])
        events = []
        mgr = self.manager(self.index(CONTENT), opener=opener)
        result = mgr.install(ID, "1.0.0", WIN, progress=events.append)
        self.assertTrue(result.installed)
        self.assertEqual(opener.requests[0].get_header("Range"), "bytes=6-")
        self.assertFalse(part.exists())
        blob = self.root / "cache" / "blobs" / SHA
        self.assertEqual(blob.read_bytes(), CONTENT)
        self.tests_clean()
        stages = [event["stage"] for event in events]
        for stage in ("starting", "download", "verify", "extract", "install", "done"):
            self.assertIn(stage, stages)
        download = [e for e in events if e["stage"] == "download" and e["downloaded"] == 16]
        self.assertTrue(download and download[-1]["total"] == 16)
        self.assertEqual(result.source["signature"], {
            "declared": False, "status": "unverified", "algorithm": "", "keyId": "",
        })
        self.assertEqual(Path(mgr.resolve(ID).entry),
                         (self.root / ID / "versions" / "1.0.0" / WIN / "bin" / "tool.bin").resolve())

    def test_manager_checksum_mismatch_cleans_and_falls_back(self):
        wrong = bytes(len(CONTENT))
        opener = Opener([Response(wrong, {"Content-Length": "16"}),
                         Response(CONTENT, {"Content-Length": "16"})])
        mgr = self.manager(self.index(CONTENT, mirrors=[MIRROR]), opener=opener)
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertEqual(result.source["url"], MIRROR)
        self.assertEqual(len(opener.requests), 2)
        self.assertIsNone(opener.requests[1].get_header("Range"))
        self.tests_clean()

    def test_manager_resumes_across_mirrors_with_200_fallback(self):
        short = Response(CONTENT[:6], {"Content-Length": "16", "ETag": '"v1"'})
        mirror = Response(CONTENT, {"Content-Length": "16", "ETag": '"v2"'})
        opener = Opener([short, mirror])
        mgr = self.manager(self.index(CONTENT, mirrors=[MIRROR]), opener=opener)
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertTrue(result.installed)
        self.assertEqual(result.source["url"], MIRROR)
        self.assertEqual(opener.requests[1].get_header("Range"), "bytes=6-")
        self.assertEqual(opener.requests[1].get_header("If-range"), '"v1"')
        self.assertEqual((self.root / "cache" / "blobs" / SHA).read_bytes(), CONTENT)
        self.tests_clean()

    def test_manager_checksum_failure_cleans_part_and_meta(self):
        bad_index = self.index(CONTENT, version="1.0.0")
        bad_index["components"][0]["versions"][0]["variants"][WIN]["sha256"] = "0" * 64
        mgr = self.manager(bad_index, opener=Opener([Response(CONTENT, {"Content-Length": "16"})]))
        with self.assertRaises(E.ChecksumMismatch):
            mgr.install(ID, "1.0.0", WIN)
        self.tests_clean()

    def test_manager_cancel_cleans_part_and_meta(self):
        event = threading.Event()

        def on_read(count):
            if count == 1:
                event.set()

        response = Response(CONTENT, {"Content-Length": "16"},
                            chunks=[CONTENT[:6], CONTENT[6:]], on_read=on_read)
        mgr = self.manager(self.index(CONTENT), opener=Opener([response]))
        with self.assertRaises(E.InstallCancelled):
            mgr.install(ID, "1.0.0", WIN, cancel=event)
        self.tests_clean()
        self.assertFalse((self.root / "cache" / "blobs" / SHA).exists())
        self.assertNotIn(ID, mgr.snapshot()["components"])

    def test_injected_fetch_still_works_and_reports_stages(self):
        def fetch(url, dest, *, max_bytes, cancel):
            Path(dest).write_bytes(CONTENT)
            return len(CONTENT)

        events = []
        mgr = self.manager(self.index(CONTENT), fetch=fetch)
        result = mgr.install(ID, "1.0.0", WIN, progress=events.append)
        self.assertTrue(result.installed)
        stages = [event["stage"] for event in events]
        self.assertEqual(stages[0], "starting")
        self.assertIn("download", stages)
        self.assertIn("done", stages)
        self.assertEqual(events[-1]["downloaded"], 16)
        self.tests_clean()

    def test_valid_signature_is_verified_and_tampered_is_rejected(self):
        declaration = {"algorithm": "rsa-sha256", "publicKey": PUBLIC_KEY,
                       "signature": SIGNATURE, "keyId": "vector"}
        mgr = self.manager(self.index(MESSAGE, signature=declaration),
                           opener=Opener([Response(MESSAGE, {"Content-Length": "39"})]))
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertEqual(result.source["signature"]["status"], "verified")
        self.assertEqual(result.source["signature"]["algorithm"], "rsa-sha256")
        other = self.tmp / "tampered-root"
        tampered = MESSAGE + b"x"
        mgr2 = C.ComponentManager(
            root=other, index=self.index(tampered, signature=declaration), platform="win32",
            arch="x64", lock_timeout=5.0,
            opener=Opener([Response(tampered, {"Content-Length": "40"})]))
        with self.assertRaises(E.SignatureMismatch):
            mgr2.install(ID, "1.0.0", WIN)
        parts = other / "cache" / "parts"
        self.assertEqual(list(parts.iterdir()) if parts.is_dir() else [], [])
        self.assertFalse((other / "cache" / "blobs" / hashlib.sha256(tampered).hexdigest()).exists())
        self.assertNotIn(ID, mgr2.snapshot()["components"])

    def test_reported_signature_signature_does_not_claim_verified_when_unsigned(self):
        mgr = self.manager(self.index(MESSAGE),
                           opener=Opener([Response(MESSAGE, {"Content-Length": "39"})]))
        result = mgr.install(ID, "1.0.0", WIN)
        self.assertEqual(result.source["signature"]["status"], "unverified")
        self.assertFalse(result.source["signature"]["declared"])


if __name__ == "__main__":
    unittest.main()
