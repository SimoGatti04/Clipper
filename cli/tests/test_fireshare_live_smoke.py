import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from tools import fireshare_live_smoke as runner


class Response:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body
    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, owner):
        self.owner = owner
        self.details = None
        self.get_sequence = []
        self.delete_status = 204
        self.chunk_posts = 0
    def get(self, url, timeout=10):
        if url.endswith("/api/loggedin"):
            return Response(self.owner.auth_status, self.owner.auth_body)
        if "/api/video/details/" in url:
            if self.get_sequence:
                value = self.get_sequence.pop(0)
                if isinstance(value, Exception):
                    raise value
                if value == "current":
                    value = self.details
                return value if isinstance(value, Response) else (Response(200, value) if value else Response(404))
            return Response(200, self.details) if self.details else Response(404)
        raise AssertionError("unexpected read-only route")
    def post(self, url, *args, **kwargs):
        if url.endswith("/api/uploadChunked"):
            self.chunk_posts += 1
            return Response(201)
        raise AssertionError("unexpected POST route")
    def delete(self, url, timeout=15):
        self.owner.delete_calls += 1
        if self.delete_status in (200, 202, 204):
            self.details = None
        return Response(self.delete_status)
    def close(self):
        pass


class FakeClient:
    instances = []
    def __init__(self, base_url, username, password, upload_journal_path=None):
        self.session = FakeSession(self)
        self.upload_calls = 0
        self.auth_status = 200
        # Fireshare v1.9.0 GET /api/loggedin response; no user-identifying fields.
        self.auth_body = {"authenticated": True, "admin": False,
                          "permissions": ["upload", "delete_own"]}
        self.delete_calls = 0
        self.outcome = "success"
        FakeClient.instances.append(self)
    def upload(self, path, filename, title=None, recorded_at=None, game_name=None):
        self.upload_calls += 1
        if self.upload_calls == 1:
            if self.outcome == "local_exception":
                raise RuntimeError("SECRET_LOCAL_FAILURE")
            if self.outcome == "no_post":
                return SimpleNamespace(status="error", video_id=None, accepted=False,
                                       indexed=False, already_present=False)
            self.session.post(runner.APPROVED_URL + "/api/uploadChunked")
            if self.outcome == "timeout":
                self.session.get_sequence = [Response(404), Response(404), "current"]
                raise requests.Timeout("sanitized fake timeout")
            self.session.details = {"video_id": self.video_id, "path": f"/media/{filename}",
                                    "recorded_at": recorded_at.replace(tzinfo=None).isoformat(), "info": {"title": title}}
            if self.outcome == "partial_metadata":
                self.session.details = None
                return SimpleNamespace(status="partial", video_id=self.video_id, accepted=True,
                                       indexed=True, metadata_updated=False, already_present=False,
                                       failure_stage="metadata_update")
            if self.outcome == "wrong_video_id":
                return SimpleNamespace(status="ok", video_id="b" * 32, accepted=True,
                                       indexed=True, metadata_updated=True, already_present=False)
            return SimpleNamespace(status="ok", video_id=self.video_id, accepted=True, indexed=True, already_present=False)
        return SimpleNamespace(status="ok", video_id=self.video_id, accepted=True, indexed=True, already_present=False)


class FireshareSmokeRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "config.yaml"
        self.config.write_text("fireshare:\n  url: https://not-used.invalid\n  username: SECRET_USERNAME\n  password: SECRET_PASSWORD\n")
        FakeClient.instances.clear()
        self.make_patch = patch.object(runner, "_synthetic_mp4", side_effect=self.make_mp4)
        self.make_patch.start()
        self.hash_patch = patch("modules.fireshare_client.FireshareClient._compute_video_id", return_value="a" * 32)
        self.hash_patch.start()
    def tearDown(self):
        self.hash_patch.stop()
        self.make_patch.stop()
        self.temp.cleanup()
    @staticmethod
    def make_mp4(path, nonce):
        path.write_bytes((f"synthetic-video-clipper-synthetic-{nonce}".encode() + b"x" * 64))
    def run_execute(self):
        FakeClient.video_id = "a" * 32
        return runner.execute(self.config, self.root, client_factory=FakeClient, sleep=lambda _: None)

    def test_permission_flags_follow_fireshare_v190_contract(self):
        self.assertEqual(runner._permission_flags({"authenticated": True, "admin": False,
            "permissions": ["upload", "delete_own"]}), (True, True))
        self.assertEqual(runner._permission_flags({"authenticated": True, "admin": False,
            "permissions": ["upload"]}), (True, False))
        self.assertEqual(runner._permission_flags({"authenticated": True, "admin": False,
            "permissions": ["delete_any"]}), (False, True))
        # v1.9.0 admin bypasses route permission checks.
        self.assertEqual(runner._permission_flags({"authenticated": True, "admin": True,
            "permissions": []}), (True, True))
        for payload in (
            {"authenticated": False, "admin": True, "permissions": ["upload", "delete_any"]},
            {"authenticated": True, "admin": "true", "permissions": ["upload", "delete_any"]},
            {"authenticated": True, "admin": False, "permissions": "upload,delete_any"},
            {"authenticated": True, "admin": False, "permissions": [True]},
            {"logged_in": True, "upload_permission": True, "delete_own_or_any": True},
            {"authenticated": True, "admin": False},
            None,
        ):
            with self.subTest(payload=payload):
                self.assertEqual(runner._permission_flags(payload), (False, False))

    def test_accepted_indexed_partial_reports_verification_not_run_not_null(self):
        original = FakeClient.__init__
        def partial_metadata(self, *args, **kwargs):
            original(self, *args, **kwargs)
            self.outcome = "partial_metadata"
        with patch.object(FakeClient, "__init__", partial_metadata):
            result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "PARTIAL")
        self.assertTrue(result["accepted_201"])
        self.assertTrue(result["indexed"])
        self.assertEqual(result["client_status"], "partial")
        self.assertTrue(result["video_id_matches"])
        self.assertEqual(result["verification_skip_reason"], "client_status_not_ok")
        self.assertFalse(result["metadata_verified"])
        self.assertEqual(result["metadata_verification"], "not_run")
        self.assertEqual(result["client_failure_stage"], "metadata_update")
        self.assertFalse(result["rerun_no_upload"])
        self.assertEqual(result["rerun_verification"], "not_run")
        self.assertEqual(client.upload_calls, 1)
        self.assertEqual(client.session.chunk_posts, 1)
        self.assertEqual(client.delete_calls, 1)

    def test_success_status_with_mismatched_video_id_fails_closed_and_is_explicit(self):
        original = FakeClient.__init__
        def wrong_id(self, *args, **kwargs):
            original(self, *args, **kwargs)
            self.outcome = "wrong_video_id"
        with patch.object(FakeClient, "__init__", wrong_id):
            result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "PARTIAL")
        self.assertEqual(result["client_status"], "ok")
        self.assertFalse(result["video_id_matches"])
        self.assertEqual(result["verification_skip_reason"], "video_id_mismatch")
        self.assertEqual(result["metadata_verification"], "not_run")
        self.assertEqual(result["rerun_verification"], "not_run")
        self.assertEqual(client.upload_calls, 1)
        self.assertEqual(client.session.chunk_posts, 1)

    def test_happy_upload_rerun_cleanup_and_private_staging_removed(self):
        unrelated = self.root / ".private" / "keep-me.txt"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_text("unrelated")
        result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "PASS")
        self.assertTrue(result["accepted_201"])
        self.assertTrue(result["metadata_verified"])
        self.assertTrue(result["rerun_no_upload"])
        self.assertEqual(client.session.chunk_posts, 1)
        self.assertEqual(client.delete_calls, 1)
        self.assertEqual([p.name for p in (self.root / ".private").iterdir()], ["keep-me.txt"])

    def test_auth_failure_fails_closed_before_upload_and_cleans_local_staging(self):
        FakeClient.auth_status = 401
        original = FakeClient.__init__
        def bad_auth(self, *a, **kw):
            original(self, *a, **kw)
            self.auth_status = 401
        with patch.object(FakeClient, "__init__", bad_auth):
            result = self.run_execute()
        self.assertEqual(result["result"], "PREFLIGHT_FAILED")
        self.assertEqual(result["stage"], "authenticated_permission_check")
        self.assertEqual(result["error_code"], "auth_http")
        self.assertEqual(FakeClient.instances[-1].upload_calls, 0)
        self.assertEqual(FakeClient.instances[-1].delete_calls, 0)
        self.assertEqual(list((self.root / ".private").iterdir()), [])

    def test_id_collision_does_not_upload_or_delete(self):
        original = FakeSession.get
        def collision(self, url, timeout=10):
            if "/api/video/details/" in url:
                return Response(200, {"video_id": "a" * 32})
            return original(self, url, timeout)
        with patch.object(FakeSession, "get", collision):
            result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "PREFLIGHT_FAILED")
        self.assertEqual(result["stage"], "preupload_absence_check")
        self.assertEqual(result["error_code"], "video_already_exists")
        self.assertEqual(client.upload_calls, 0)
        self.assertEqual(client.delete_calls, 0)

    def test_local_upload_exception_before_chunk_post_never_deletes(self):
        original = FakeClient.__init__
        def local_failure(self, *args, **kwargs):
            original(self, *args, **kwargs)
            self.outcome = "local_exception"
        with patch.object(FakeClient, "__init__", local_failure):
            result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "LOCAL_UPLOAD_NOT_STARTED")
        self.assertEqual(client.session.chunk_posts, 0)
        self.assertEqual(client.delete_calls, 0)
        self.assertEqual(result["staging"], "removed")
        self.assertEqual(list((self.root / ".private").iterdir()), [])

    def test_unsuccessful_outcome_without_chunk_post_never_deletes(self):
        original = FakeClient.__init__
        def no_post(self, *args, **kwargs):
            original(self, *args, **kwargs)
            self.outcome = "no_post"
        with patch.object(FakeClient, "__init__", no_post):
            result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "LOCAL_UPLOAD_NOT_STARTED")
        self.assertEqual(client.session.chunk_posts, 0)
        self.assertEqual(client.delete_calls, 0)
        self.assertEqual(result["staging"], "removed")

    def test_post_marker_persistence_failure_prevents_chunk_post_and_delete(self):
        original_save = runner._atomic_json
        def fail_post_marker(path, value):
            if value.get("upload_post_started"):
                raise OSError("private path")
            return original_save(path, value)
        with patch.object(runner, "_atomic_json", fail_post_marker):
            result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "LOCAL_UPLOAD_NOT_STARTED")
        self.assertEqual(client.session.chunk_posts, 0)
        self.assertEqual(client.delete_calls, 0)

    def test_timeout_then_delayed_index_is_deleted_without_reupload(self):
        original = FakeClient.upload
        def timeout(self, path, filename, title=None, recorded_at=None, game_name=None):
            self.upload_calls += 1
            self.session.post(runner.APPROVED_URL + "/api/uploadChunked")
            # Cleanup sees 404 twice, then the delayed indexed synthetic asset.
            self.session.get_sequence = [Response(404), Response(404), "current"]
            self.session.details = {"video_id": "a" * 32, "path": f"/media/{filename}",
                                    "info": {"title": title}}
            raise requests.Timeout("timeout")
        with patch.object(FakeClient, "upload", timeout):
            result = self.run_execute()
        client = FakeClient.instances[-1]
        self.assertEqual(result["result"], "FAIL_CLEANED")
        self.assertEqual(result["stage"], "upload_attempt_started")
        self.assertEqual(result["error_code"], "network_error")
        self.assertEqual(client.session.chunk_posts, 1)
        self.assertEqual(client.delete_calls, 1)
        self.assertEqual(list((self.root / ".private").iterdir()), [])

    def test_delete_failure_keeps_recovery_journal_and_file(self):
        original = FakeClient.__init__
        def no_delete(self, *a, **kw):
            original(self, *a, **kw)
            self.session.delete_status = 403
        with patch.object(FakeClient, "__init__", no_delete):
            result = self.run_execute()
        self.assertEqual(result["result"], "POSSIBLE_RESIDUAL")
        self.assertEqual(result["stage"], "cleanup")
        self.assertEqual(result["error_code"], "cleanup_unknown")
        paths = list((self.root / ".private").glob("*/recovery.json"))
        self.assertEqual(len(paths), 1)
        data = json.loads(paths[0].read_text())
        self.assertTrue(data["upload_attempt_started"])
        self.assertEqual(data["cleanup"], "delete_failed")

    def test_http_403_or_5xx_not_mistaken_for_absence(self):
        for status in (403, 500):
            with self.subTest(status=status):
                original = FakeSession.get
                def bad(session, url, timeout=10):
                    if "/api/video/details/" in url:
                        return Response(status)
                    return original(session, url, timeout)
                with patch.object(FakeSession, "get", bad):
                    result = self.run_execute()
                self.assertEqual(result["result"], "PREFLIGHT_FAILED")
                self.assertEqual(result["stage"], "preupload_absence_check")
                self.assertEqual(result["error_code"], "auth_http" if status == 403 else "remote_absence_unknown")
                self.assertEqual(FakeClient.instances[-1].upload_calls, 0)
                self.assertEqual(FakeClient.instances[-1].delete_calls, 0)

    def test_permission_schema_unknown_fails_closed(self):
        original = FakeClient.__init__
        def unknown(self, *a, **kw):
            original(self, *a, **kw)
            self.auth_body = {"logged_in": True}
        with patch.object(FakeClient, "__init__", unknown):
            result = self.run_execute()
        self.assertEqual(result["result"], "PREFLIGHT_FAILED")
        self.assertEqual(result["stage"], "authenticated_permission_check")
        self.assertEqual(result["error_code"], "permission_schema")
        self.assertEqual(FakeClient.instances[-1].upload_calls, 0)

    def test_missing_config_is_sanitized_and_creates_no_staging(self):
        result = runner.execute(self.root / "missing-config.yaml", self.root,
                                client_factory=FakeClient)
        self.assertEqual(result, {"result": "PREFLIGHT_FAILED", "stage": "config_read",
                                  "error_code": "config_missing"})
        self.assertFalse((self.root / ".private").exists())

    def test_mp4_generation_failure_is_sanitized_and_staging_removed(self):
        with patch.object(runner, "_synthetic_mp4", side_effect=OSError("private path detail")):
            result = self.run_execute()
        self.assertEqual(result["stage"], "video_generation")
        self.assertEqual(result["error_code"], "mp4_generation_failed")
        self.assertEqual(result["staging"], "removed")
        self.assertEqual(list((self.root / ".private").iterdir()), [])

    def test_hash_failure_is_sanitized_and_staging_removed(self):
        with patch("modules.fireshare_client.FireshareClient._compute_video_id", return_value=None):
            result = self.run_execute()
        self.assertEqual(result["stage"], "hash")
        self.assertEqual(result["error_code"], "hash_unavailable")
        self.assertEqual(result["staging"], "removed")
        self.assertEqual(list((self.root / ".private").iterdir()), [])

    def test_uncertain_upload_retains_stage_code_journal_and_never_reuploads(self):
        original_init = FakeClient.__init__
        def reject_delete(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            self.session.delete_status = 403
        def timeout(self, path, filename, title=None, recorded_at=None, game_name=None):
            self.upload_calls += 1
            self.session.post(runner.APPROVED_URL + "/api/uploadChunked")
            raise requests.Timeout("private URL and credentials must not escape")
        with patch.object(FakeClient, "__init__", reject_delete), patch.object(FakeClient, "upload", timeout):
            result = self.run_execute()
        self.assertEqual(result["result"], "POSSIBLE_RESIDUAL")
        self.assertEqual(result["stage"], "upload_attempt_started")
        self.assertEqual(result["error_code"], "network_error")
        self.assertEqual(FakeClient.instances[-1].upload_calls, 1)
        paths = list((self.root / ".private").glob("*/recovery.json"))
        self.assertEqual(len(paths), 1)
        journal = json.loads(paths[0].read_text())
        self.assertEqual(journal["stage"], "upload_attempt_started")
        self.assertEqual(journal["error_code"], "network_error")
        output = json.dumps(result)
        self.assertNotIn("SECRET_USERNAME", output)
        self.assertNotIn("SECRET_PASSWORD", output)
        journal_text = paths[0].read_text()
        self.assertNotIn("SECRET_USERNAME", journal_text)
        self.assertNotIn("SECRET_PASSWORD", journal_text)
        self.assertNotIn("private URL and credentials must not escape", journal_text)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg non installato")
    def test_real_tiny_ffmpeg_file_contains_nonce_marker(self):
        path = self.root / "probe.mp4"
        nonce = "c" * 24
        runner._synthetic_mp4(path, nonce)
        self.assertGreater(path.stat().st_size, 0)
        self.assertIn(f"clipper-synthetic-{nonce}".encode(), path.read_bytes()[:16 * 1024 * 1024])

    def test_explicit_api_version_mismatch_fails_closed(self):
        original = FakeClient.__init__
        def wrong_version(self, *a, **kw):
            original(self, *a, **kw)
            self.auth_body["api_version"] = "2.0"
        with patch.object(FakeClient, "__init__", wrong_version):
            result = self.run_execute()
        self.assertEqual(result["stage"], "authenticated_permission_check")
        self.assertEqual(result["error_code"], "api_version_mismatch")
        self.assertEqual(FakeClient.instances[-1].upload_calls, 0)

    def test_client_login_http_error_is_stage_coded(self):
        def reject_login(*args, **kwargs):
            raise requests.HTTPError("SECRET_PASSWORD and private URL")
        result = runner.execute(self.config, self.root, client_factory=reject_login,
                                sleep=lambda _: None)
        self.assertEqual(result["stage"], "client_login")
        self.assertEqual(result["error_code"], "auth_http")
        self.assertNotIn("SECRET_PASSWORD", json.dumps(result))
        self.assertEqual(list((self.root / ".private").iterdir()), [])

    def test_recovery_is_delete_only_and_removes_verified_attempt(self):
        d = self.root / ".private" / ("clipper-live-smoke-" + "b" * 24)
        d.mkdir(parents=True)
        video_name = "clipper-smoke-20261108-" + "b" * 24 + ".mp4"
        video = d / video_name
        video.write_bytes(f"clipper-synthetic-{'b' * 24}".encode() + b"x" * 100)
        journal = d / "recovery.json"
        journal.write_text(json.dumps({"format": 1, "nonce": "b" * 24,
            "preflight_absent": True, "upload_attempt_started": True,
            "upload_post_started": True,
            "video_id": "a" * 32, "filename": video_name,
            "title": "Clipper synthetic test " + "b" * 24, "size": video.stat().st_size}))
        FakeClient.video_id = "a" * 32
        result = runner.recover(journal, self.config, self.root, client_factory=FakeClient, sleep=lambda _: None)
        self.assertEqual(result["result"], "CLEANED")
        self.assertEqual(FakeClient.instances[-1].upload_calls, 0)
        self.assertFalse(d.exists())

    def test_recovery_intent_without_post_proof_fails_closed(self):
        d = self.root / ".private" / ("clipper-live-smoke-" + "c" * 24)
        d.mkdir(parents=True)
        video_name = "clipper-smoke-20261108-" + "c" * 24 + ".mp4"
        video = d / video_name
        video.write_bytes(f"clipper-synthetic-{'c' * 24}".encode() + b"x" * 100)
        journal = d / "recovery.json"
        journal.write_text(json.dumps({"format": 1, "nonce": "c" * 24,
            "preflight_absent": True, "upload_attempt_started": True,
            "video_id": "a" * 32, "filename": video_name,
            "title": "Clipper synthetic test " + "c" * 24, "size": video.stat().st_size}))
        with self.assertRaises(ValueError):
            runner.recover(journal, self.config, self.root, client_factory=FakeClient)
        self.assertEqual(FakeClient.instances, [])

    def test_dry_run_does_not_touch_network_or_config(self):
        with patch.object(runner, "execute", side_effect=AssertionError("network path called")):
            with patch("sys.stdout", new_callable=__import__("io").StringIO) as output:
                self.assertEqual(runner.main([]), 0)
        self.assertIn("DRY_RUN", output.getvalue())


if __name__ == "__main__":
    unittest.main()

class ClientPartialDiagnosticTests(unittest.TestCase):
    def test_client_classifies_indexed_metadata_and_finalization_partials(self):
        from modules.fireshare_client import FireshareClient

        class UploadSession:
            def post(self, *args, **kwargs):
                return Response(201)

        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "synthetic.mp4"
            video.write_bytes(b"synthetic")
            for failed_stage in ("metadata_update", "journal_finalization"):
                with self.subTest(failed_stage=failed_stage):
                    client = object.__new__(FireshareClient)
                    client.base_url = "https://invalid.example"
                    client.session = UploadSession()
                    client.upload_journal_path = Path(tmp) / "journal.json"
                    with patch.object(FireshareClient, "_compute_video_id", return_value="a" * 32), \
                         patch.object(FireshareClient, "_journal_prepare", return_value=None), \
                         patch.object(FireshareClient, "_wait_for_indexing", return_value=True), \
                         patch.object(FireshareClient, "_update_metadata_with_retry",
                                      return_value=False if failed_stage == "metadata_update" else True):
                        if failed_stage == "metadata_update":
                            set_state = lambda *_: None
                        else:
                            calls = []
                            def set_state(*_):
                                calls.append(1)
                                if len(calls) == 2:
                                    raise OSError("private journal detail")
                        with patch.object(FireshareClient, "_journal_set_state", side_effect=set_state):
                            result = client.upload(video, video.name,
                                title="synthetic", recorded_at=datetime(2026, 11, 9))
                    self.assertEqual(result.status, "partial")
                    self.assertTrue(result.accepted)
                    self.assertTrue(result.indexed)
                    self.assertEqual(result.failure_stage, failed_stage)
