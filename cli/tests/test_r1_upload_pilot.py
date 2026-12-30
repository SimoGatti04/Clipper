"""Synthetic-only tests for the G5 single-clip upload pilot CLI command."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.fireshare_correlation import LocalAbsentContent, RemoteCatalogVideo
from cli.core.fireshare_reconcile import DetailsState, FireshareDetailsResult, ReconciliationResult
from cli.core.fireshare_remote import FireshareMediaKind
from cli.core.fireshare_upload import UploadResult, UploadState

ENDPOINT = "https://fireshare.example.test"


class FakeResponse:
    def __init__(self, status_code: int, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses.pop(0)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.responses.pop(0)

    def close(self):
        pass


class UploadPilotCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "inventory.sqlite3"
        self.db.write_bytes(b"placeholder")
        self.sample_local = (
            LocalAbsentContent(content_sha256="a" * 64, relative_path="clip_a.mp4", extension="mp4", volume_id="vol-1"),
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_dry_run_makes_no_network_or_prompts(self):
        out = io.StringIO()
        with patch("cli.clipper.read_absent_correlation_snapshot", return_value=self.sample_local), \
             patch("getpass.getpass", side_effect=AssertionError("must not prompt")), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("must not open network")), \
             redirect_stdout(out):
            code = clipper.main([
                "r1", "upload-pilot", "--database", str(self.db), "--endpoint", ENDPOINT,
            ])
        self.assertEqual(code, 0)
        self.assertIn("absent_at_check: 1", out.getvalue())

    def test_execute_requires_live_upload_flag(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = clipper.main([
                "r1", "upload-pilot", "--database", str(self.db), "--endpoint", ENDPOINT, "--execute",
            ])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["error_code"], "execute_requires_live_upload")

    def test_blocks_when_fresh_privacy_check_is_false(self):
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": []}),
            FakeResponse(200, {"app_config": {"video_defaults": {"private": False}}}),
        ])
        out = io.StringIO()
        with patch("cli.clipper.read_absent_correlation_snapshot", return_value=self.sample_local), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             patch("getpass.getpass", side_effect=["admin-user", "admin-pass", "tok-secret"]), \
             patch.object(clipper.requests, "Session", return_value=session), \
             patch("cli.clipper.upload_pending_occurrence", side_effect=AssertionError("must not upload")), \
             redirect_stdout(out):
            code = clipper.main([
                "r1", "upload-pilot", "--database", str(self.db), "--endpoint", ENDPOINT,
                "--live-upload", "--execute",
            ])
        self.assertEqual(code, 2)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["error_code"], "privacy_not_private")
        self.assertIs(payload["default_video_private"], False)

    def test_happy_path_uploads_one_and_runs_readback_with_sanitized_output(self):
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": []}),
            FakeResponse(200, {"app_config": {"video_defaults": {"private": True}}}),
            FakeResponse(200, {"videos": []}),
        ])
        fake_upload = UploadResult(
            state=UploadState.ACCEPTED_NOT_INDEXED,
            media_kind=FireshareMediaKind.VIDEO,
            fireshare_id="b" * 32,
            operation_id="op-1234",
            http_status=201,
        )
        fake_recon = ReconciliationResult(
            operation_id="op-1234",
            details=FireshareDetailsResult(
                media_kind=FireshareMediaKind.VIDEO,
                fireshare_id="b" * 32,
                state=DetailsState.PRIVATE_VERIFIED_CANDIDATE,
                http_status=200,
                id_matches=True,
                available=True,
                private=True,
            ),
            observation_saved=True,
        )
        out = io.StringIO()
        with patch("cli.clipper.read_absent_correlation_snapshot", return_value=self.sample_local), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             patch("getpass.getpass", side_effect=["admin-user", "admin-pass", "tok-secret"]), \
             patch.object(clipper.requests, "Session", return_value=session), \
             patch("cli.clipper.upload_pending_occurrence", return_value=fake_upload) as mock_upload, \
             patch("cli.clipper.reconcile_upload_operation", return_value=fake_recon), \
             redirect_stdout(out):
            code = clipper.main([
                "r1", "upload-pilot", "--database", str(self.db), "--endpoint", ENDPOINT,
                "--candidate-index", "0", "--live-upload", "--execute",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(mock_upload.call_count, 1)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["upload_state"], "accepted_not_indexed")
        self.assertEqual(payload["http_status"], 201)
        self.assertEqual(payload["readback_state"], "private_verified_candidate")
        self.assertIs(payload["private"], True)
        self.assertIs(payload["available"], True)
        self.assertIs(payload["observation_saved"], True)
        rendered = out.getvalue()
        for secret in ("admin-user", "admin-pass", "tok-secret", "clip_a.mp4", "op-1234", ENDPOINT):
            self.assertNotIn(secret, rendered)

    def test_upload_batch_happy_path_and_stop_on_error(self):
        local = (
            LocalAbsentContent(content_sha256="a" * 64, relative_path="clip_a.mp4", extension="mp4", volume_id="vol-1"),
            LocalAbsentContent(content_sha256="b" * 64, relative_path="clip_b.mp4", extension="mp4", volume_id="vol-1"),
            LocalAbsentContent(content_sha256="c" * 64, relative_path="clip_c.mp4", extension="mp4", volume_id="vol-1"),
        )
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": []}),
            FakeResponse(200, {"app_config": {"video_defaults": {"private": True}}}),
            FakeResponse(200, {"videos": []}),
        ])
        results = [
            UploadResult(UploadState.ACCEPTED_NOT_INDEXED, FireshareMediaKind.VIDEO, "1" * 32, "op-1", 201),
            UploadResult(UploadState.DUPLICATE_CANDIDATE, FireshareMediaKind.VIDEO, "2" * 32, None, None, "prefix_id_candidate_exists"),
            UploadResult(UploadState.PENDING_RECONCILIATION, FireshareMediaKind.VIDEO, "3" * 32, "op-3", 500, "unexpected_chunk_status"),
        ]
        out = io.StringIO()
        with patch("cli.clipper.read_absent_correlation_snapshot", return_value=local), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             patch("getpass.getpass", side_effect=["admin-user", "admin-pass", "tok-secret"]), \
             patch.object(clipper.requests, "Session", return_value=session), \
             patch("cli.clipper.upload_pending_occurrence", side_effect=results), \
             redirect_stdout(out):
            code = clipper.main([
                "r1", "upload-batch", "--database", str(self.db), "--endpoint", ENDPOINT,
                "--max-items", "5", "--interval-seconds", "0", "--live-upload", "--execute",
            ])
        self.assertEqual(code, 2)
        summary = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual(summary, {
            "accepted": 1,
            "attempted": 3,
            "default_video_private": True,
            "no_metadata_candidate_total": 3,
            "remaining": 0,
            "result": "stopped",
            "skipped_duplicate": 1,
            "stage": "upload_batch",
            "stopped_error_code": "unexpected_chunk_status",
        })
        for secret in ("admin-user", "admin-pass", "tok-secret", "clip_a.mp4", ENDPOINT):
            self.assertNotIn(secret, out.getvalue())

if __name__ == "__main__":
    unittest.main()
