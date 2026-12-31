#!/usr/bin/env python3
"""Offline tests for Endpoint's download → unpack → preview building blocks."""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import archive_safe  # noqa: E402
import bypass_external  # noqa: E402
import endpoint_jobs  # noqa: E402
import generic_resolver  # noqa: E402
import resolve as resolve_registry  # noqa: E402
import shortxlinks_resolver  # noqa: E402
import vplink_resolver  # noqa: E402
import mediafire  # noqa: E402
import pixeldrain  # noqa: E402

import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("endpoint_server", ROOT / "endpoint-server.py")
endpoint_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(endpoint_server)

# A tiny 1x1 PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d49444154789c6360f8cfc0f01f00050001ff89993d1d0000000049"
    "454e44ae426082"
)


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buf.getvalue()


class MediaFireUrlTests(unittest.TestCase):
    def test_quick_key_from_premium_page(self):
        url = (
            "https://www.mediafire.com/file_premium/xebv08zs64xy1pb/"
            "Bambolina_%2528UNCENSORED_HD%2529.rar/file?action=check"
        )
        self.assertEqual(mediafire.quick_key(url), "xebv08zs64xy1pb")

    def test_host_checks(self):
        self.assertTrue(mediafire.is_mediafire_host("www.mediafire.com"))
        self.assertTrue(mediafire.is_mediafire_host("download2284.mediafire.com"))
        self.assertFalse(mediafire.is_mediafire_host("mediafire.com.evil.example"))


class PixeldrainUrlTests(unittest.TestCase):
    def test_file_id_from_page_url(self):
        self.assertEqual(
            pixeldrain.file_id("https://pixeldrain.com/u/n6qjMo5V"), "n6qjMo5V"
        )

    def test_file_id_from_api_url(self):
        self.assertEqual(
            pixeldrain.file_id("https://pixeldrain.com/api/file/n6qjMo5V"), "n6qjMo5V"
        )

    def test_list_url_is_not_a_file_id(self):
        self.assertIsNone(pixeldrain.file_id("https://pixeldrain.com/l/abc"))

    def test_host_check(self):
        self.assertTrue(pixeldrain.is_pixeldrain_host("pixeldrain.com"))
        self.assertFalse(pixeldrain.is_pixeldrain_host("pixeldrain.com.evil.example"))


class ArchiveSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_extracts_zip_and_manifest_kinds(self):
        archive = self.tmp / "sample.zip"
        archive.write_bytes(make_zip({
            "folder/cover.png": PNG,
            "folder/clip.mp4": b"not really a video",
            "folder/readme.txt": b"hello",
        }))
        out = self.tmp / "out"
        count, total = archive_safe.safe_extract(archive, out)
        self.assertEqual(count, 3)
        self.assertGreater(total, 0)
        self.assertTrue((out / "folder" / "cover.png").exists())

    def test_zip_slip_is_rejected(self):
        archive = self.tmp / "evil.zip"
        archive.write_bytes(make_zip({"../escape.txt": b"nope"}))
        with self.assertRaises(archive_safe.ArchiveError):
            archive_safe.safe_extract(archive, self.tmp / "out")
        self.assertFalse((self.tmp / "escape.txt").exists())

    def test_absolute_path_is_rejected(self):
        archive = self.tmp / "abs.zip"
        archive.write_bytes(make_zip({"/tmp/endpoint-abs-test.txt": b"nope"}))
        with self.assertRaises(archive_safe.ArchiveError):
            archive_safe.safe_extract(archive, self.tmp / "out")

    @unittest.skipUnless(shutil.which("zip"), "zip command not available")
    def test_encrypted_zip_needs_the_right_password(self):
        src = self.tmp / "cover.png"
        src.write_bytes(PNG)
        archive = self.tmp / "enc.zip"
        subprocess.run(
            ["zip", "-q", "-j", "-P", "secret123", str(archive), str(src)],
            check=True,
        )
        out = self.tmp / "enc-out"
        with self.assertRaises(archive_safe.PasswordRequired):
            archive_safe.safe_extract(archive, out)
        with self.assertRaises(archive_safe.WrongPassword):
            archive_safe.safe_extract(archive, out, password="wrong")
        archive_safe.safe_extract(archive, out, password="secret123")
        self.assertTrue((out / "cover.png").exists())

    @unittest.skipUnless(shutil.which("zip"), "zip command not available")
    def test_password_precheck_single_entry(self):
        src = self.tmp / "cover.png"
        src.write_bytes(PNG)
        archive = self.tmp / "enc.zip"
        subprocess.run(
            ["zip", "-q", "-j", "-P", "secret123", str(archive), str(src)],
            check=True,
        )
        self.assertFalse(archive_safe._verify_password(str(archive), "cover.png", "wrong"))
        self.assertTrue(archive_safe._verify_password(str(archive), "cover.png", "secret123"))

    def test_kind_classification(self):
        self.assertEqual(endpoint_jobs._kind_for("a/b.JPG"), "image")
        self.assertEqual(endpoint_jobs._kind_for("clip.mp4"), "video")
        self.assertEqual(endpoint_jobs._kind_for("readme.txt"), "other")


class _FixtureHandler(BaseHTTPRequestHandler):
    zip_bytes = make_zip({"cover.png": PNG, "notes.txt": b"hi"})

    def log_message(self, *args):
        pass

    enc_zip_bytes = b""

    def do_GET(self):
        if self.path == "/redir-private":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return
        if self.path == "/cover.png":
            body, ctype, name = PNG, "image/png", "cover.png"
        elif self.path == "/enc.zip":
            body, ctype, name = self.enc_zip_bytes, "application/zip", "enc.zip"
        else:
            body, ctype, name = self.zip_bytes, "application/zip", "sample.zip"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        self.wfile.write(body)


class JobFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        port = cls.server.server_address[1]
        cls.download_url = f"http://127.0.0.1:{port}/sample.zip"
        cls.enc_download_url = f"http://127.0.0.1:{port}/enc.zip"
        cls.png_url = f"http://127.0.0.1:{port}/cover.png"
        if shutil.which("zip"):
            with tempfile.TemporaryDirectory() as td:
                src = Path(td) / "cover.png"
                src.write_bytes(PNG)
                enc = Path(td) / "enc.zip"
                subprocess.run(["zip", "-q", "-j", "-P", "secret123", str(enc), str(src)], check=True)
                _FixtureHandler.enc_zip_bytes = enc.read_bytes()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old_root = endpoint_jobs.WORK_ROOT
        endpoint_jobs.WORK_ROOT = self.tmp
        # The fixture server is on loopback; let the SSRF guard allow it.
        self.old_allow = endpoint_jobs.ALLOW_PRIVATE_HOSTS
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = True

    def tearDown(self):
        endpoint_jobs.WORK_ROOT = self.old_root
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = self.old_allow
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_direct_link_any_host_downloads(self):
        # 127.0.0.1 is neither MediaFire nor Pixeldrain nor Gofile, so this
        # exercises the generic direct-link branch end to end (no mock).
        job = endpoint_jobs.create_job(self.download_url)
        snap = self._wait_for(job, ("ready", "error"))
        self.assertEqual(snap["phase"], "ready", snap.get("error"))
        names = {f["name"] for f in snap["files"]}
        self.assertIn("cover.png", names)
        endpoint_jobs.delete_job(job.id)

    def test_direct_link_single_non_archive_file(self):
        job = endpoint_jobs.create_job(self.png_url)
        snap = self._wait_for(job, ("ready", "error"))
        self.assertEqual(snap["phase"], "ready", snap.get("error"))
        self.assertEqual(len(snap["files"]), 1)
        self.assertEqual(snap["files"][0]["kind"], "image")
        endpoint_jobs.delete_job(job.id)

    def test_download_unpack_manifest(self):
        resolved = {
            "download_url": self.download_url,
            "filename": "sample.zip",
            "size": len(_FixtureHandler.zip_bytes),
            "quick_key": "abc",
        }
        with mock.patch.object(endpoint_jobs.mediafire, "resolve", return_value=resolved):
            job = endpoint_jobs.create_job(
                "https://www.mediafire.com/file/abc/sample.zip/file"
            )
            deadline = time.time() + 20
            snapshot = job.snapshot()
            while snapshot["phase"] not in ("ready", "error") and time.time() < deadline:
                time.sleep(0.05)
                snapshot = job.snapshot()

        self.assertEqual(snapshot["phase"], "ready", snapshot.get("error"))
        self.assertEqual(snapshot["name"], "sample.zip")
        self.assertEqual(snapshot["downloaded"], len(_FixtureHandler.zip_bytes))
        kinds = {item["name"]: item["kind"] for item in snapshot["files"]}
        self.assertEqual(kinds.get("cover.png"), "image")
        self.assertEqual(kinds.get("notes.txt"), "other")
        first = snapshot["files"][0]
        self.assertIn("/api/jobs/", first["url"])
        self.assertTrue(endpoint_jobs.get_file(job.id, first["index"]))

        self.assertTrue(endpoint_jobs.delete_job(job.id))
        self.assertIsNone(endpoint_jobs.get_job(job.id))
        self.assertFalse(job.dir.exists())

    def _wait_for(self, job, phases):
        deadline = time.time() + 20
        snapshot = job.snapshot()
        while snapshot["phase"] not in phases and time.time() < deadline:
            time.sleep(0.05)
            snapshot = job.snapshot()
        return snapshot

    def test_job_waits_for_password_and_unlocks(self):
        if not _FixtureHandler.enc_zip_bytes:
            self.skipTest("zip command not available")
        resolved = {
            "download_url": self.enc_download_url,
            "filename": "enc.zip",
            "size": len(_FixtureHandler.enc_zip_bytes),
            "quick_key": "enc",
        }
        with mock.patch.object(endpoint_jobs.mediafire, "resolve", return_value=resolved):
            job = endpoint_jobs.create_job(
                "https://www.mediafire.com/file/enc/enc.zip/file"
            )
            snapshot = self._wait_for(job, ("needs_password", "error", "ready"))
            self.assertEqual(snapshot["phase"], "needs_password", snapshot.get("error"))
            self.assertTrue(endpoint_jobs.submit_password(job.id, "wrong"))
            deadline = time.time() + 20
            while time.time() < deadline:
                snapshot = job.snapshot()
                if snapshot["phase"] == "needs_password" and "Wrong" in snapshot["message"]:
                    break
                time.sleep(0.05)
            self.assertIn("Wrong", snapshot["message"])
            self.assertTrue(endpoint_jobs.submit_password(job.id, "secret123"))
            snapshot = self._wait_for(job, ("ready", "error"))
            self.assertEqual(snapshot["phase"], "ready", snapshot.get("error"))
            self.assertTrue(any(f["name"] == "cover.png" for f in snapshot["files"]))
            endpoint_jobs.delete_job(job.id)

    def test_queued_passwords_are_not_lost(self):
        # Regression: a wrong then correct password submitted back-to-back (before
        # the worker re-prompts) must both be delivered in order — the old Event
        # flow could discard one, forcing the user to re-send ("spam") the right one.
        if not _FixtureHandler.enc_zip_bytes:
            self.skipTest("zip command not available")
        resolved = {
            "download_url": self.enc_download_url,
            "filename": "enc.zip",
            "size": len(_FixtureHandler.enc_zip_bytes),
            "quick_key": "enc",
        }
        with mock.patch.object(endpoint_jobs.mediafire, "resolve", return_value=resolved):
            job = endpoint_jobs.create_job(
                "https://www.mediafire.com/file/enc/enc.zip/file"
            )
            snapshot = self._wait_for(job, ("needs_password", "error", "ready"))
            self.assertEqual(snapshot["phase"], "needs_password", snapshot.get("error"))
            self.assertTrue(endpoint_jobs.submit_password(job.id, "wrong"))
            self.assertTrue(endpoint_jobs.submit_password(job.id, "secret123"))
            snapshot = self._wait_for(job, ("ready", "error"))
            self.assertEqual(snapshot["phase"], "ready", snapshot.get("error"))
            self.assertTrue(any(f["name"] == "cover.png" for f in snapshot["files"]))
            endpoint_jobs.delete_job(job.id)


class DiskSafeguardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old_root = endpoint_jobs.WORK_ROOT
        endpoint_jobs.WORK_ROOT = self.tmp
        self.old_cap = endpoint_jobs.MAX_TOTAL_BYTES
        self.old_margin = endpoint_jobs.DISK_MARGIN_BYTES
        self.saved_jobs = dict(endpoint_jobs._jobs)
        endpoint_jobs._jobs.clear()

    def tearDown(self):
        endpoint_jobs._jobs.clear()
        endpoint_jobs._jobs.update(self.saved_jobs)
        endpoint_jobs.WORK_ROOT = self.old_root
        endpoint_jobs.MAX_TOTAL_BYTES = self.old_cap
        endpoint_jobs.DISK_MARGIN_BYTES = self.old_margin
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_job(self, size, phase="ready", created=0.0):
        job = endpoint_jobs.Job("https://example.com/x")
        job.created = created
        job.phase = phase
        job.dir.mkdir(parents=True, exist_ok=True)
        with open(job.dir / "download.bin", "wb") as fh:
            fh.write(b"\0" * size)
        endpoint_jobs._jobs[job.id] = job
        return job

    # --- free-space preflight ---
    def test_assert_space_refuses_when_insufficient(self):
        endpoint_jobs.DISK_MARGIN_BYTES = 1000
        with mock.patch.object(endpoint_jobs, "_free_bytes", return_value=1500):
            with self.assertRaises(endpoint_jobs.mediafire.ResolveError):
                endpoint_jobs._assert_space_for(1000)  # needs 1000+1000 > 1500

    def test_assert_space_allows_when_enough(self):
        endpoint_jobs.DISK_MARGIN_BYTES = 1000
        with mock.patch.object(endpoint_jobs, "_free_bytes", return_value=5000):
            endpoint_jobs._assert_space_for(1000)  # needs 2000 <= 5000

    def test_assert_space_noop_when_size_unknown(self):
        with mock.patch.object(endpoint_jobs, "_free_bytes", return_value=0):
            endpoint_jobs._assert_space_for(0)  # unknown size -> never raises

    # --- total-staging cap ---
    def test_total_cap_evicts_oldest_finished_first(self):
        endpoint_jobs.MAX_TOTAL_BYTES = 2500
        old = self._make_job(2000, phase="ready", created=100)
        new = self._make_job(2000, phase="ready", created=200)
        endpoint_jobs._enforce_total_cap()
        self.assertIsNone(endpoint_jobs.get_job(old.id))      # oldest evicted
        self.assertIsNotNone(endpoint_jobs.get_job(new.id))   # newest kept

    def test_total_cap_never_evicts_active_job(self):
        endpoint_jobs.MAX_TOTAL_BYTES = 1000
        active = self._make_job(5000, phase="downloading", created=100)
        endpoint_jobs._enforce_total_cap()
        self.assertIsNotNone(endpoint_jobs.get_job(active.id))

    def test_total_cap_disabled_is_noop(self):
        endpoint_jobs.MAX_TOTAL_BYTES = 0
        job = self._make_job(5000, phase="ready", created=100)
        endpoint_jobs._enforce_total_cap()
        self.assertIsNotNone(endpoint_jobs.get_job(job.id))


class SsrfGuardTests(unittest.TestCase):
    def setUp(self):
        self.old = endpoint_jobs.ALLOW_PRIVATE_HOSTS
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = False

    def tearDown(self):
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = self.old

    def test_blocks_non_public(self):
        for host in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"):
            with self.assertRaises(OSError):
                endpoint_jobs.assert_public_host(host)

    def test_allows_public_literal_ip(self):
        endpoint_jobs.assert_public_host("93.184.216.34")  # no raise

    def test_toggle_disables_guard(self):
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = True
        endpoint_jobs.assert_public_host("127.0.0.1")  # no raise


class SsrfJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old_root = endpoint_jobs.WORK_ROOT
        endpoint_jobs.WORK_ROOT = self.tmp
        self.old_allow = endpoint_jobs.ALLOW_PRIVATE_HOSTS
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = False

    def tearDown(self):
        endpoint_jobs.WORK_ROOT = self.old_root
        endpoint_jobs.ALLOW_PRIVATE_HOSTS = self.old_allow
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_private_host_job_errors(self):
        job = endpoint_jobs.create_job("http://127.0.0.1:9/whatever.bin")
        deadline = time.time() + 10
        snap = job.snapshot()
        while snap["phase"] not in ("ready", "error") and time.time() < deadline:
            time.sleep(0.05)
            snap = job.snapshot()
        self.assertEqual(snap["phase"], "error")
        endpoint_jobs.delete_job(job.id)


class NormalizeUrlTests(unittest.TestCase):
    def test_accepts_any_http_host(self):
        self.assertEqual(
            endpoint_server.normalize_url("https://example.com/a.zip"),
            "https://example.com/a.zip",
        )

    def test_adds_scheme(self):
        self.assertTrue(
            endpoint_server.normalize_url("example.com/a.zip").startswith("https://")
        )

    def test_rejects_blank(self):
        with self.assertRaises(ValueError):
            endpoint_server.normalize_url("   ")

    def test_rejects_non_http_scheme(self):
        with self.assertRaises(ValueError):
            endpoint_server.normalize_url("ftp://example.com/a")


class BypassTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("ENDPOINT_BYPASS_API", None)

    def test_registry_pick_known_and_fallback(self):
        self.assertIs(resolve_registry.pick_resolver("shortxlinks.in"),
                      shortxlinks_resolver.resolve)
        self.assertIs(resolve_registry.pick_resolver("unknown.example"),
                      generic_resolver.resolve)
        self.assertIs(resolve_registry.pick_resolver("vplink.in"),
                      vplink_resolver.resolve)
        self.assertIs(resolve_registry.pick_resolver("pipefitter.in"),
                      vplink_resolver.resolve)

    def test_generic_js_redirect_unescapes_json_slashes(self):
        body = b'<script>window.location.href = "https:\\/\\/pipefitter.in\\/x";</script>'
        self.assertEqual(
            generic_resolver._find_client_redirect(body, "https://vplink.in/abc"),
            "https://pipefitter.in/x",
        )

    def test_vplink_challenge_detector(self):
        self.assertTrue(vplink_resolver._is_challenge(
            403, {"cf-mitigated": "challenge"}, b"blocked"))
        self.assertTrue(vplink_resolver._is_challenge(
            403, {}, b"<html><title>Just a moment...</title></html>"))
        # A normal Cloudflare page also loads challenge-platform scripts.
        self.assertFalse(vplink_resolver._is_challenge(
            200, {}, b'<html><script src="/cdn-cgi/challenge-platform/x.js"></script></html>'))

    def test_external_unconfigured_returns_none(self):
        os.environ.pop("ENDPOINT_BYPASS_API", None)
        self.assertFalse(bypass_external.is_configured())
        self.assertIsNone(bypass_external.resolve("https://x.test/a"))

    def test_external_dig_finds_destination(self):
        self.assertEqual(
            bypass_external._dig({"status": "ok", "data": {"destination": "https://final.test/f"}}),
            "https://final.test/f",
        )


if __name__ == "__main__":
    unittest.main()
