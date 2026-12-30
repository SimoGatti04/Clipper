"""Synthetic-only tests for G2-A metadata correlation."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.fireshare_correlation import (
    CorrelationError, FireshareAdminCatalogClient, LocalAbsentContent,
    LocalVideoMetadata, RemoteCatalogVideo, _compare_codec, _compare_duration,
    _compare_resolution, _parse_catalog_record, correlate_absent_metadata,
    enrich_correlated_metadata, read_absent_correlation_snapshot,
    summarize_remote_metadata_quality, validate_catalog_timeout,
)
from cli.core.fireshare_local_metadata import LocalMetadataReadError
from cli.core.fireshare_observations import record_existence_observation
from cli.core.inventory import (
    ImportPolicy, migrate_inventory_to_v7, scan_source, verify_content,
)
from cli.core.volume_identity import VolumeIdentity

ENDPOINT = "https://fireshare.example.test"
OTHER_ENDPOINT = "https://other.example.test"

class FakeResponse:
    def __init__(self, status: int, body=None, content: bytes | None = None):
        self.status_code = status
        self._body = body
        self.content = content

    def json(self):
        if self._body is None:
            raise ValueError("synthetic response has no JSON")
        return self._body

class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _call(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected synthetic HTTP call")
        return self.responses.pop(0)

    def get(self, url, **kwargs):
        return self._call("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._call("POST", url, **kwargs)

    def close(self):
        pass

    def __getattr__(self, name):
        if name.lower() in {"put", "patch", "delete", "head", "options"}:
            raise AssertionError("forbidden HTTP method")
        raise AttributeError(name)

class CorrelationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.database = self.base / "state" / "inventory.sqlite3"
        self.root = self.base / "source"
        self.root.mkdir()
        self.baseline_root = self.base / "baseline"
        self.baseline_root.mkdir()
        self.files = {
            "absent.mov": b"absent mov",
            "absent.mp4": b"absent mp4",
            "candidate.mp4": b"candidate",
            "last.mov": b"last",
            "dup.mp4": b"duplicate",
            "dup-copy.mp4": b"duplicate",
            "review.mp4": b"review",
            "unverified.mp4": b"unverified",
            "other-endpoint.mov": b"other endpoint",
        }
        for name, content in self.files.items():
            (self.root / name).write_bytes(content)
        (self.baseline_root / "baseline.mp4").write_bytes(b"baseline")
        self.identity = VolumeIdentity("fixture-provider", "fixture-volume-1", str(self.base))
        self.baseline_identity = VolumeIdentity(
            "fixture-provider", "fixture-volume-baseline", str(self.baseline_root.parent),
        )

        def resolve(path):
            return self.identity if Path(path).resolve() == self.root.resolve() else self.baseline_identity

        scan_source(self.root, volume_id="volume-main", policy=ImportPolicy.HISTORIC,
                    database_path=self.database, identity_resolver=resolve)
        for relative_path in self.files:
            if relative_path != "unverified.mp4":
                verify_content("volume-main", relative_path, database_path=self.database,
                               identity_resolver=resolve)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE occurrences SET review_required=1 WHERE volume_id=? AND relative_path=?",
                ("volume-main", "review.mp4"),
            )
            db.commit()
        scan_source(self.baseline_root, volume_id="volume-baseline",
                    policy=ImportPolicy.BASELINE, database_path=self.database,
                    identity_resolver=resolve)
        verify_content("volume-baseline", "baseline.mp4", database_path=self.database,
                       identity_resolver=resolve)
        self.resolve = resolve

    def tearDown(self):
        self.temp.cleanup()

    def _sha(self, relative_path: str) -> str:
        return hashlib.sha256((self.root / relative_path).read_bytes()).hexdigest()

    def _prepare_v7(self) -> None:
        migrate_inventory_to_v7(self.database)
        observations = [
            ("absent.mov", ENDPOINT, "reported_absent_at_check_time", "2026-11-19T00:00:00+00:00", None),
            ("absent.mp4", ENDPOINT, "reported_absent_at_check_time", "2026-11-19T00:00:00+00:00", None),
            ("last.mov", ENDPOINT, "remote_exists_candidate", "2026-11-19T00:00:00+00:00", None),
            ("last.mov", ENDPOINT, "reported_absent_at_check_time", "2026-11-19T01:00:00+00:00", None),
            ("dup.mp4", ENDPOINT, "reported_absent_at_check_time", "2026-11-19T00:00:00+00:00", None),
            ("candidate.mp4", ENDPOINT, "remote_exists_candidate", "2026-11-19T00:00:00+00:00", None),
            ("other-endpoint.mov", OTHER_ENDPOINT, "reported_absent_at_check_time", "2026-11-19T00:00:00+00:00", None),
            ("review.mp4", ENDPOINT, "reported_absent_at_check_time", "2026-11-19T00:00:00+00:00", None),
            ("unverified.mp4", ENDPOINT, "reported_absent_at_check_time", "2026-11-19T00:00:00+00:00", None),
        ]
        for index, (relative_path, endpoint, result, checked_at, error_code) in enumerate(observations, 1):
            record_existence_observation(
                database_path=self.database, endpoint=endpoint,
                content_sha256=self._sha(relative_path), media_kind="video",
                fireshare_id=f"{index:x}".rjust(32, "0"), result=result,
                checked_at=checked_at, error_code=error_code,
            )
        record_existence_observation(
            database_path=self.database, endpoint=ENDPOINT,
            content_sha256=hashlib.sha256(b"baseline").hexdigest(), media_kind="video",
            fireshare_id="f" * 32, result="reported_absent_at_check_time",
            checked_at="2026-11-19T00:00:00+00:00",
        )

    def test_snapshot_uses_latest_absent_groups_without_media_or_writes(self):
        self._prepare_v7()
        before = self.database.read_bytes()
        snapshot = read_absent_correlation_snapshot(
            database_path=self.database, endpoint=ENDPOINT,
        )
        self.assertEqual(len(snapshot), 4)
        self.assertEqual(sum(item.extension == "mov" for item in snapshot), 2)
        self.assertEqual(sum(item.extension == "mp4" for item in snapshot), 2)
        self.assertEqual(len({item.content_sha256 for item in snapshot}), 4)
        self.assertTrue(all(item.volume_id == "volume-main" for item in snapshot))
        self.assertEqual(self.database.read_bytes(), before)

    def test_snapshot_requires_v7(self):
        with self.assertRaises(CorrelationError) as raised:
            read_absent_correlation_snapshot(database_path=self.database, endpoint=ENDPOINT)
        self.assertEqual(raised.exception.code, "schema_v7_required")

    def test_pure_correlator_ranks_candidates_and_never_emits_exactness(self):
        local = (
            LocalAbsentContent("a" * 64, "20240102_RocketLeague_Goal.mov", "mov"),
            LocalAbsentContent("b" * 64, "20240103_Game_Score.mp4", "mp4"),
            LocalAbsentContent("c" * 64, "clip.mp4", "mp4"),
            LocalAbsentContent("d" * 64, "20240104_Unique_Goal.mov", "mov"),
            LocalAbsentContent("e" * 64, "20240105_Dupe_Goal.mov", "mov"),
            LocalAbsentContent("f" * 64, "20240106_DateOnly_Goal.mov", "mov"),
        )
        remote = (
            RemoteCatalogVideo("/uploads/20240102_RocketLeague_Goal.mp4", "mp4", True,
                               "2024-01-02T12:00:00", "Goal"),
            RemoteCatalogVideo("/uploads/20240103_Game_Score.mov", "mov", True,
                               "2024-01-03T12:00:00", "Score"),
            RemoteCatalogVideo("/uploads/20240105_Dupe_Goal.mp4", "mp4", True,
                               "2024-01-05T12:00:00", "Goal"),
            RemoteCatalogVideo("/other/20240105_Dupe_Goal.mp4", "mp4", True,
                               "2024-01-05T12:00:00", "Goal"),
            RemoteCatalogVideo("/uploads/20240106_Other_Goal.mp4", "mp4", True,
                               "2024-01-06T12:00:00", "Other"),
        )
        report = correlate_absent_metadata(local, remote)
        self.assertEqual(
            (report.summary.total_groups, report.summary.local_mov, report.summary.local_mp4),
            (6, 4, 2),
        )
        self.assertEqual(
            (report.summary.possible_metadata_match, report.summary.ambiguous,
             report.summary.no_metadata_candidate, report.summary.insufficient_evidence),
            (2, 2, 1, 1),
        )
        self.assertEqual({item.outcome for item in report.items}, {
            "possible_metadata_match", "ambiguous", "no_metadata_candidate", "insufficient_evidence",
        })

    def test_catalog_client_validates_session_schema_and_methods(self):
        catalog = {"videos": [{
            "video_id": "1" * 32, "extension": "mp4", "path": "/uploads/one.mp4",
            "available": True, "recorded_at": "2024-01-02T12:00:00",
            "created_at": "2024-01-02T12:00:00", "updated_at": "2024-01-02T12:00:00",
            "info": {"title": "One", "private": True},
        }]}
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": ["upload"]}),
            FakeResponse(200, catalog),
        ])
        client = FireshareAdminCatalogClient(ENDPOINT, session=session, timeout=5)
        client.login("synthetic-user", "synthetic-password")
        client.verify_admin()
        videos = client.fetch_catalog()
        self.assertEqual(len(videos), 1)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertEqual(session.calls[0][2]["json"], {
            "username": "synthetic-user", "password": "synthetic-password",
        })
        self.assertTrue(session.calls[0][2]["allow_redirects"] is False)
        self.assertEqual(session.calls[1][1], f"{ENDPOINT}/api/loggedin")
        self.assertEqual(session.calls[2][1], f"{ENDPOINT}/api/videos")
        self.assertEqual(session.calls[2][2]["params"], {"sort": "updated_at desc"})
        for _, _, kwargs in session.calls:
            self.assertTrue(kwargs["verify"])
            self.assertFalse(kwargs["allow_redirects"])
            self.assertLessEqual(kwargs["timeout"], 10)

    def test_catalog_client_fails_closed_on_auth_schema_and_limits(self):
        session = FakeSession([FakeResponse(200, {"authenticated": True, "admin": False, "permissions": []})])
        client = FireshareAdminCatalogClient(ENDPOINT, session=session, timeout=5)
        with self.assertRaises(CorrelationError) as raised:
            client.verify_admin()
        self.assertEqual(raised.exception.code, "admin_required")
        self.assertEqual(len(session.calls), 1)

        for body in ({}, {"videos": [{"video_id": "bad"}]}, {"videos": [{"video_id": "1" * 32}]}):
            fake = FakeSession([FakeResponse(200, body)])
            with self.assertRaises(CorrelationError) as raised:
                FireshareAdminCatalogClient(ENDPOINT, session=fake, timeout=5).fetch_catalog()
            self.assertEqual(raised.exception.code, "catalog_invalid_schema")

        fake = FakeSession([FakeResponse(401, {})])
        with self.assertRaises(CorrelationError) as raised:
            FireshareAdminCatalogClient(ENDPOINT, session=fake, timeout=5).fetch_catalog()
        self.assertEqual(raised.exception.code, "auth_or_permission_denied")

        with patch("cli.core.fireshare_correlation.MAX_CATALOG_RECORDS", 1):
            fake = FakeSession([FakeResponse(200, {"videos": [
                {"video_id": "1" * 32}, {"video_id": "2" * 32},
            ]})])
            with self.assertRaises(CorrelationError) as raised:
                FireshareAdminCatalogClient(ENDPOINT, session=fake, timeout=5).fetch_catalog()
            self.assertEqual(raised.exception.code, "catalog_too_large")

        with patch("cli.core.fireshare_correlation.MAX_CATALOG_RESPONSE_BYTES", 4):
            fake = FakeSession([FakeResponse(200, content=b"12345")])
            with self.assertRaises(CorrelationError) as raised:
                FireshareAdminCatalogClient(ENDPOINT, session=fake, timeout=5).fetch_catalog()
            self.assertEqual(raised.exception.code, "catalog_too_large")

    def test_cli_preflight_and_live_paths_are_redacted_and_read_only(self):
        self._prepare_v7()
        before = self.database.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", side_effect=AssertionError("network must not be used")), \
             patch("cli.clipper.read_verified_local_video_metadata",
                   side_effect=AssertionError("local media must not be read")), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT,
            ])
        self.assertEqual(code, 0)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("Gruppi locali absent_at_check: 4; MOV=2; MP4=2", rendered)
        self.assertIn("Catalogo remoto: not_fetched", rendered)
        self.assertIn("G2-B: comparator offline pronto", rendered)
        self.assertIn("upload_authorized=false", rendered)
        self.assertNotIn(str(self.base), rendered)
        self.assertNotIn(ENDPOINT, rendered)
        self.assertEqual(self.database.read_bytes(), before)

        catalog = {"videos": [
            self._remote_record("1", "absent.mov", "mov"),
            self._remote_record("2", "absent.mp4", "mp4"),
            self._remote_record("3", "last.mov", "mov"),
            self._remote_record("4", "dup-copy.mp4", "mp4"),
            self._remote_record("5", "dup.mp4", "mp4"),
        ]}
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": ["upload"]}),
            FakeResponse(200, catalog),
        ])
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.read_verified_local_video_metadata",
                   side_effect=AssertionError("local media must not be read")), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--live-read-only", "--execute",
            ])
        self.assertEqual(code, 0)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("possible_metadata_match=2", rendered)
        self.assertIn("ambiguous=2", rendered)
        self.assertIn("completeness=not_verified", rendered)
        self.assertIn("G2-B metadati remoti: records=5", rendered)
        self.assertIn("G2-B confronto locale-remoto: not_computed", rendered)
        self.assertIn("upload_authorized=false", rendered)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertNotIn(ENDPOINT, rendered)
        self.assertNotIn("synthetic-user", rendered)
        self.assertNotIn("synthetic-password", rendered)
        self.assertNotIn("absent.mov", rendered)
        self.assertNotIn("1" * 32, rendered)
        self.assertEqual(self.database.read_bytes(), before)

    def test_execute_without_live_gate_fails_before_network_or_credentials(self):
        self._prepare_v7()
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", side_effect=AssertionError("network must not be used")), \
             patch("cli.clipper.getpass.getpass", side_effect=AssertionError("credentials must not be requested")), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--execute",
            ])
        self.assertEqual(code, 2)
        self.assertIn("execute_requires_live_read_only", out.getvalue() + err.getvalue())

    def test_validate_catalog_timeout_rejects_bool_and_nonfinite(self):
        for bad in (True, False, 0, -1, float("nan"), float("inf"), 10.01, "10"):
            with self.assertRaises(CorrelationError) as raised:
                validate_catalog_timeout(bad)
            self.assertEqual(raised.exception.code, "invalid_timeout")
        self.assertEqual(validate_catalog_timeout(10), 10.0)
        self.assertEqual(validate_catalog_timeout(5), 5.0)

    def test_cli_fails_closed_on_missing_or_malformed_database(self):
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", side_effect=AssertionError("network must not be used")), \
             patch("cli.clipper.getpass.getpass", side_effect=AssertionError("credentials must not be requested")), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.base / "missing.sqlite3"),
                "--endpoint", ENDPOINT,
            ])
        self.assertEqual(code, 2)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("inventory_unavailable", rendered)
        self.assertNotIn(str(self.base), rendered)

        malformed = self.base / "malformed.sqlite3"
        malformed.write_bytes(b"not a sqlite database")
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", side_effect=AssertionError("network must not be used")), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(malformed), "--endpoint", ENDPOINT,
            ])
        self.assertEqual(code, 2)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("snapshot_read_failed", rendered)
        self.assertNotIn(str(malformed), rendered)

    def test_cli_live_auth_and_catalog_failures_are_sanitized(self):
        self._prepare_v7()
        before = self.database.read_bytes()

        # Admin required: authentication succeeds but /api/loggedin denies admin.
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": False, "permissions": []}),
        ])
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.read_verified_local_video_metadata",
                   side_effect=AssertionError("local media must not be read")), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--live-read-only", "--execute",
            ])
        self.assertEqual(code, 2)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("admin_required", rendered)
        self.assertNotIn(ENDPOINT, rendered)
        self.assertNotIn("synthetic-user", rendered)
        self.assertNotIn("synthetic-password", rendered)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET"])

        # Catalog server error: no retry, no extra GET, no leakage, no DB write.
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": []}),
            FakeResponse(500, {}),
        ])
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.read_verified_local_video_metadata",
                   side_effect=AssertionError("local media must not be read")), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--live-read-only", "--execute",
            ])
        self.assertEqual(code, 2)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("server_error", rendered)
        self.assertIn('"upload_authorized": false', rendered)
        self.assertNotIn(ENDPOINT, rendered)
        self.assertNotIn("synthetic-user", rendered)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertEqual(self.database.read_bytes(), before)

    def test_execute_rejects_bad_timeout_before_database_read(self):
        self._prepare_v7()
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.read_absent_correlation_snapshot",
                   side_effect=AssertionError("database must not be read")), \
             patch("cli.clipper.requests.Session", side_effect=AssertionError("network must not be used")), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--timeout-seconds", "11",
                "--live-read-only", "--execute",
            ])
        self.assertEqual(code, 2)
        self.assertIn("invalid_timeout", out.getvalue() + err.getvalue())

    def test_g2b_remote_metadata_parser_distinguishes_unavailable_zero_malformed(self):
        items = [
            self._remote_record("1", "a.mp4", "mp4"),
            self._remote_record("2", "b.mp4", "mp4", duration=0, width=0, height=0, codec=""),
            self._remote_record("3", "c.mp4", "mp4", duration="bad", width="bad", height=-1, codec=5),
            self._remote_record("4", "d.mp4", "mp4", duration=12.5, width=1920, height=1080,
                                codec="avc1.640028"),
        ]
        parsed = []
        for item in items:
            result = _parse_catalog_record(item)
            self.assertIsNotNone(result)
            parsed.append(result[1])
        self.assertEqual(parsed[0].duration_status, "unavailable")
        self.assertEqual(parsed[1].duration_status, "unknown_zero")
        self.assertEqual(parsed[2].duration_status, "malformed")
        self.assertEqual(parsed[3].duration_status, "ok")
        self.assertEqual(parsed[3].duration_seconds, 12.5)
        self.assertEqual(parsed[0].dimensions_status, "unavailable")
        self.assertEqual(parsed[1].dimensions_status, "unknown_zero")
        self.assertEqual(parsed[2].dimensions_status, "malformed")
        self.assertEqual(parsed[3].dimensions_status, "ok")
        self.assertEqual(parsed[0].codec_status, "unavailable")
        self.assertEqual(parsed[1].codec_status, "malformed")
        self.assertEqual(parsed[2].codec_status, "malformed")
        self.assertEqual(parsed[3].codec_status, "ok")
        quality = summarize_remote_metadata_quality(parsed)
        self.assertEqual(quality.records, 4)
        self.assertEqual(
            (quality.duration_ok, quality.duration_unavailable,
             quality.duration_unknown_zero, quality.duration_malformed),
            (1, 1, 1, 1),
        )
        self.assertEqual(
            (quality.dimensions_ok, quality.dimensions_partial,
             quality.dimensions_unavailable, quality.dimensions_malformed),
            (1, 0, 2, 1),
        )
        self.assertEqual(
            (quality.codec_ok, quality.codec_unavailable, quality.codec_malformed),
            (1, 1, 2),
        )

    def test_g2b_catalog_client_parses_metadata_end_to_end(self):
        catalog = {"videos": [
            self._remote_record("1", "a.mp4", "mp4", duration=60, width=1920, height=1080,
                                codec="avc1"),
            self._remote_record("2", "b.mp4", "mp4", duration=0, width=0, height=0, codec=""),
        ]}
        session = FakeSession([FakeResponse(200, catalog)])
        client = FireshareAdminCatalogClient(ENDPOINT, session=session, timeout=10)
        videos = client.fetch_catalog()
        quality = summarize_remote_metadata_quality(videos)
        self.assertEqual([call[0] for call in session.calls], ["GET"])
        self.assertEqual(quality.records, 2)
        self.assertEqual(quality.duration_ok, 1)
        self.assertEqual(quality.duration_unknown_zero, 1)
        self.assertEqual(quality.dimensions_ok, 1)
        self.assertEqual(quality.codec_ok, 1)
        self.assertEqual(quality.codec_malformed, 1)

    def test_g2b_codec_aliases_and_family_signals(self):
        self.assertEqual(_compare_codec("h264", "avc1.640028"), "compatible")
        self.assertEqual(_compare_codec("hevc", "h265"), "compatible")
        self.assertEqual(_compare_codec("h264; mp4a.40.2", "avc1"), "compatible")
        self.assertEqual(_compare_codec("prores", "apch"), "compatible")
        self.assertEqual(_compare_codec("h264", "hev1.1.6.L93.B0"), "conflict_signal")
        self.assertEqual(_compare_codec("vp9", "av01"), "conflict_signal")
        self.assertEqual(_compare_codec("h264", "unknown"), "unknown")
        self.assertEqual(_compare_codec(None, "h264"), "unknown")
        self.assertEqual(_compare_codec("", "h264"), "unknown")

    def test_g2b_duration_rounding_crop_and_transcode_signals(self):
        self.assertEqual(_compare_duration(60.0, 60.4), "compatible")
        self.assertEqual(_compare_duration(60.0, 60.0 * 1.02), "compatible")
        self.assertEqual(_compare_duration(60.0, 45.0), "conflict_signal")
        self.assertEqual(_compare_duration(60.0, 70.0), "conflict_signal")
        self.assertEqual(_compare_duration(60.0, 57.9), "unknown")
        self.assertEqual(_compare_duration(None, 60.0), "unknown")
        self.assertEqual(_compare_duration(60.0, None), "unknown")
        self.assertEqual(_compare_duration(60.0, 0), "unknown")

    def test_g2b_resolution_rotation_downscale_and_aspect_conflict(self):
        self.assertEqual(_compare_resolution(1920, 1080, 1280, 720), "compatible")
        self.assertEqual(_compare_resolution(1920, 1080, 1080, 1920), "compatible")
        self.assertEqual(_compare_resolution(1080, 1920, 720, 1280), "compatible")
        self.assertEqual(_compare_resolution(1920, 1080, 1440, 1080), "conflict_signal")
        self.assertEqual(_compare_resolution(1920, 1080, None, 1080), "unknown")
        self.assertEqual(_compare_resolution(1920, 1080, 1920, 1080), "compatible")

    def _g2b_report_and_catalog(self):
        local = (
            LocalAbsentContent("a" * 64, "20240102_RocketLeague_Goal.mov", "mov"),
            LocalAbsentContent("b" * 64, "20240105_Dupe_Goal.mov", "mov"),
            LocalAbsentContent("c" * 64, "20240104_Unique_Goal.mov", "mov"),
            LocalAbsentContent("d" * 64, "clip.mp4", "mp4"),
        )
        remote = (
            RemoteCatalogVideo("/uploads/20240102_RocketLeague_Goal.mp4", "mp4", True,
                               "2024-01-02T12:00:00", "Goal",
                               60.0, 1280, 720, "avc1.640028", "ok", "ok", "ok"),
            RemoteCatalogVideo("/uploads/20240105_Dupe_Goal.mp4", "mp4", True,
                               "2024-01-05T12:00:00", "Goal",
                               60.0, 1280, 720, "avc1", "ok", "ok", "ok"),
            RemoteCatalogVideo("/other/20240105_Dupe_Goal.mp4", "mp4", True,
                               "2024-01-05T12:00:00", "Goal",
                               30.0, 1440, 1080, "hev1", "ok", "ok", "ok"),
        )
        return correlate_absent_metadata(local, remote), remote

    def test_g2b_enrichment_scope_signals_and_no_promotion(self):
        report, remote = self._g2b_report_and_catalog()
        self.assertEqual(
            (report.summary.possible_metadata_match, report.summary.ambiguous,
             report.summary.no_metadata_candidate, report.summary.insufficient_evidence),
            (1, 1, 1, 1),
        )
        metadata = (
            LocalVideoMetadata("a" * 64, duration_seconds=60.4, width=1920, height=1080,
                               codec="h264"),
            LocalVideoMetadata("b" * 64, duration_seconds=60.4, width=1920, height=1080,
                               codec="h264"),
        )
        enriched = enrich_correlated_metadata(report, remote, metadata)
        self.assertEqual(len(enriched.items), 2)
        summary = enriched.summary
        self.assertEqual((summary.possible_reviewed, summary.ambiguous_reviewed), (1, 1))
        self.assertEqual(summary.metadata_consistent, 1)
        self.assertEqual(summary.metadata_mixed_signal, 1)
        self.assertEqual(summary.metadata_conflict_signal, 0)
        self.assertEqual(summary.metadata_unknown, 0)
        self.assertEqual(summary.metadata_not_compared, 0)
        self.assertEqual(summary.not_enriched_no_local_metadata, 0)
        self.assertEqual(summary.duration_compatible, 1)
        self.assertEqual(summary.duration_conflict_signal, 1)
        self.assertEqual(summary.resolution_compatible, 1)
        self.assertEqual(summary.resolution_conflict_signal, 1)
        self.assertEqual(summary.codec_compatible, 1)
        self.assertEqual(summary.codec_conflict_signal, 1)
        self.assertFalse(summary.exact_content_verified)
        self.assertFalse(summary.missing_confirmed)
        self.assertFalse(summary.upload_authorized)
        outcomes = {item.metadata_outcome for item in enriched.items}
        self.assertNotIn("exact_verified", outcomes)
        self.assertNotIn("missing_confirmed", outcomes)
        # Only the possible/ambiguous G2-A items are enriched.
        self.assertEqual({item.g2a_outcome for item in enriched.items},
                         {"possible_metadata_match", "ambiguous"})

    def test_g2b_missing_local_metadata_and_weak_only_are_not_compared(self):
        report, remote = self._g2b_report_and_catalog()
        enriched = enrich_correlated_metadata(
            report, remote,
            (LocalVideoMetadata("a" * 64, duration_seconds=60.0, width=1280, height=720,
                                codec="h264"),),
        )
        self.assertEqual(enriched.summary.metadata_not_compared, 1)
        self.assertEqual(enriched.summary.not_enriched_no_local_metadata, 1)

        weak_local = (
            LocalAbsentContent("e" * 64, "20240106_DateOnly_Goal.mov", "mov"),
        )
        weak_remote = (
            RemoteCatalogVideo("/uploads/20240106_Other_Goal.mp4", "mp4", True,
                               "2024-01-06T12:00:00", "Other",
                               60.0, 1280, 720, "avc1", "ok", "ok", "ok"),
        )
        weak_report = correlate_absent_metadata(weak_local, weak_remote)
        self.assertEqual(weak_report.summary.ambiguous, 1)
        weak_enriched = enrich_correlated_metadata(
            weak_report, weak_remote,
            (LocalVideoMetadata("e" * 64, duration_seconds=60.0, width=1280, height=720,
                                codec="h264"),),
        )
        self.assertEqual(weak_enriched.summary.metadata_not_compared, 1)
        self.assertEqual(weak_enriched.summary.not_enriched_no_local_metadata, 0)

    def test_g2b_enrichment_rejects_malformed_local_metadata(self):
        empty = correlate_absent_metadata((), ())
        bad = (
            LocalVideoMetadata("bad"),
            LocalVideoMetadata("a" * 64, duration_seconds=0),
            LocalVideoMetadata("a" * 64, duration_seconds=True),
            LocalVideoMetadata("a" * 64, duration_seconds=float("nan")),
            LocalVideoMetadata("a" * 64, width=0),
            LocalVideoMetadata("a" * 64, height=-1),
            LocalVideoMetadata("a" * 64, codec=""),
            LocalVideoMetadata("a" * 64, codec="bad\ncodec"),
        )
        for metadata in bad:
            with self.assertRaises(CorrelationError) as raised:
                enrich_correlated_metadata(empty, (), (metadata,))
            self.assertEqual(raised.exception.code, "invalid_local_metadata")
        with self.assertRaises(CorrelationError) as raised:
            enrich_correlated_metadata(empty, (), (
                LocalVideoMetadata("a" * 64, duration_seconds=1),
                LocalVideoMetadata("a" * 64, duration_seconds=2),
            ))
        self.assertEqual(raised.exception.code, "invalid_local_metadata")

    def test_g2b_optional_metadata_does_not_change_g2a_ranking(self):
        report, remote = self._g2b_report_and_catalog()
        plain_remote = tuple(
            RemoteCatalogVideo(video.path, video.extension, video.available,
                               video.recorded_at, video.title)
            for video in remote
        )
        plain = correlate_absent_metadata(
            tuple(item.local for item in report.items), plain_remote,
        )
        self.assertEqual(
            (plain.summary.possible_metadata_match, plain.summary.ambiguous,
             plain.summary.no_metadata_candidate, plain.summary.insufficient_evidence),
            (report.summary.possible_metadata_match, report.summary.ambiguous,
             report.summary.no_metadata_candidate, report.summary.insufficient_evidence),
        )

    def _catalog_for_local_probe(self) -> dict:
        return {"videos": [
            self._remote_record("1", "absent.mov", "mov",
                                duration=111.25, width=1280, height=720, codec="h264"),
            self._remote_record("2", "absent.mp4", "mp4",
                                duration=111.25, width=1280, height=720, codec="h264"),
            self._remote_record("3", "last.mov", "mov",
                                duration=111.25, width=1280, height=720, codec="h264"),
            self._remote_record("4", "dup-copy.mp4", "mp4",
                                duration=111.25, width=1280, height=720, codec="h264"),
            self._remote_record("5", "dup.mp4", "mp4",
                                duration=111.25, width=1280, height=720, codec="h264"),
        ]}

    def _expected_local_probe_items(self, catalog: dict):
        local = read_absent_correlation_snapshot(
            database_path=self.database, endpoint=ENDPOINT,
        )
        remote = []
        for record in catalog["videos"]:
            parsed = _parse_catalog_record(record)
            self.assertIsNotNone(parsed)
            remote.append(parsed[1])
        report = correlate_absent_metadata(local, tuple(remote))
        eligible_by_sha = {}
        for item in report.items:
            if item.outcome in {"possible_metadata_match", "ambiguous"}:
                eligible_by_sha.setdefault(item.local.content_sha256, item)
        return sorted(eligible_by_sha.values(), key=lambda item: item.local.content_sha256)

    def _run_live_local_probe(self, index: int, catalog: dict):
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": ["upload"]}),
            FakeResponse(200, catalog),
        ])
        reads = []

        def fake_read(**kwargs):
            reads.append(kwargs)
            return LocalVideoMetadata(
                content_sha256=kwargs["content_sha256"],
                duration_seconds=111.25,
                width=1280,
                height=720,
                codec="h264",
            )

        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.read_verified_local_video_metadata", side_effect=fake_read), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--live-read-only", "--execute",
                "--probe-local-one-index", str(index), "--allow-local-media-read",
            ])
        return code, out.getvalue() + err.getvalue(), session, reads

    def _run_live_local_batch(
        self, *, start: int, max_items: int | None = None, fail_at_call: int | None = None,
    ):
        catalog = self._catalog_for_local_probe()
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": ["upload"]}),
            FakeResponse(200, catalog),
        ])
        reads = []

        def fake_read(**kwargs):
            reads.append(kwargs)
            if fail_at_call is not None and len(reads) == fail_at_call:
                raise LocalMetadataReadError("probe_timeout")
            return LocalVideoMetadata(
                content_sha256=kwargs["content_sha256"],
                duration_seconds=111.25,
                width=1280,
                height=720,
                codec="h264",
            )

        command = [
            "r1", "reconcile-correlate", "--database", str(self.database),
            "--endpoint", ENDPOINT, "--live-read-only", "--execute",
            "--probe-local-start-index", str(start), "--allow-local-media-read",
        ]
        if max_items is not None:
            command.extend(["--probe-local-max-items", str(max_items)])
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.read_verified_local_video_metadata", side_effect=fake_read), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main(command)
        return code, out.getvalue() + err.getvalue(), session, reads

    def test_g2b_local_batch_reads_three_consecutive_items_once(self):
        self._prepare_v7()
        before_db = self.database.read_bytes()
        before_files = {name: (self.root / name).read_bytes() for name in self.files}
        catalog = self._catalog_for_local_probe()
        expected = self._expected_local_probe_items(catalog)
        self.assertEqual(len(expected), 4)

        code, rendered, session, reads = self._run_live_local_batch(start=0, max_items=3)
        self.assertEqual(code, 0)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertEqual(len(reads), 3)
        self.assertEqual(
            [read["content_sha256"] for read in reads],
            [item.local.content_sha256 for item in expected[:3]],
        )
        self.assertEqual(
            [read["volume_id"] for read in reads],
            ["volume-main", "volume-main", "volume-main"],
        )
        self.assertIn("start_index=0", rendered)
        self.assertIn("requested_items=3", rendered)
        self.assertIn("attempted=3", rendered)
        self.assertIn("succeeded=3", rendered)
        self.assertIn("metadata_consistent=2", rendered)
        self.assertIn("metadata_mixed_signal=1", rendered)
        self.assertIn("metadata_not_compared=1", rendered)
        self.assertIn("completeness=not_verified", rendered)
        self.assertIn("exact_content_verified=false", rendered)
        self.assertIn("missing_confirmed=false", rendered)
        self.assertIn("privacy=unverified", rendered)
        self.assertIn("upload_authorized=false", rendered)
        for forbidden in (
            ENDPOINT, "synthetic-user", "synthetic-password", "volume-main",
            expected[0].local.content_sha256, expected[0].local.relative_path,
            "absent.mov", "absent.mp4", "last.mov", "dup.mp4", "111.25", "1280", "720", "h264",
        ):
            self.assertNotIn(forbidden, rendered)
        self.assertEqual(self.database.read_bytes(), before_db)
        self.assertEqual({name: (self.root / name).read_bytes() for name in self.files}, before_files)

    def test_g2b_local_batch_start_index_skips_lower_items_and_defaults_to_three(self):
        self._prepare_v7()
        catalog = self._catalog_for_local_probe()
        expected = self._expected_local_probe_items(catalog)

        code, rendered, session, reads = self._run_live_local_batch(start=1)
        self.assertEqual(code, 0)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertEqual(len(reads), 3)
        self.assertEqual(
            [read["content_sha256"] for read in reads],
            [item.local.content_sha256 for item in expected[1:4]],
        )
        self.assertNotIn(expected[0].local.content_sha256, [read["content_sha256"] for read in reads])
        self.assertIn("start_index=1", rendered)
        self.assertIn("requested_items=3", rendered)
        self.assertIn("attempted=3", rendered)
        self.assertIn("succeeded=3", rendered)

    def test_g2b_local_batch_aborts_on_first_error_without_retry(self):
        self._prepare_v7()
        catalog = self._catalog_for_local_probe()
        expected = self._expected_local_probe_items(catalog)
        code, rendered, session, reads = self._run_live_local_batch(
            start=0, max_items=3, fail_at_call=2,
        )
        self.assertEqual(code, 2)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertEqual(len(reads), 2)
        self.assertEqual(reads[0]["content_sha256"], expected[0].local.content_sha256)
        self.assertEqual(reads[1]["content_sha256"], expected[1].local.content_sha256)
        self.assertIn("probe_timeout", rendered)
        self.assertIn("local_probe_batch", rendered)
        self.assertIn('"attempted": 2', rendered)
        self.assertIn('"succeeded": 1', rendered)
        self.assertIn('"failed_index": 1', rendered)
        self.assertIn('"completeness": "not_verified"', rendered)
        self.assertNotIn("Traceback", rendered)
        for forbidden in (
            ENDPOINT, "synthetic-user", "synthetic-password", "volume-main",
            expected[0].local.content_sha256, expected[0].local.relative_path,
            "absent.mov", "absent.mp4", "last.mov", "111.25", "1280", "720", "h264",
        ):
            self.assertNotIn(forbidden, rendered)

    def test_g2b_local_batch_range_and_gate_errors_happen_before_side_effects(self):
        self._prepare_v7()
        catalog = self._catalog_for_local_probe()
        expected = self._expected_local_probe_items(catalog)

        code, rendered, session, reads = self._run_live_local_batch(start=3, max_items=2)
        self.assertEqual(code, 2)
        self.assertEqual(reads, [])
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertIn("probe_local_range_out_of_bounds", rendered)
        self.assertNotIn(expected[0].local.content_sha256, rendered)

        code, rendered, session, reads = self._run_live_local_batch(start=99, max_items=1)
        self.assertEqual(code, 2)
        self.assertEqual(reads, [])
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertIn("probe_local_start_index_out_of_range", rendered)
        self.assertNotIn(expected[0].local.content_sha256, rendered)

        cases = [
            (["--probe-local-start-index", "0", "--probe-local-max-items", "0",
              "--allow-local-media-read", "--live-read-only", "--execute"],
             "invalid_probe_local_max_items"),
            (["--probe-local-start-index", "0", "--probe-local-max-items", "51",
              "--allow-local-media-read", "--live-read-only", "--execute"],
             "invalid_probe_local_max_items"),
            (["--probe-local-start-index", "-1", "--allow-local-media-read",
              "--live-read-only", "--execute"], "invalid_probe_local_start_index"),
            (["--probe-local-max-items", "3", "--allow-local-media-read",
              "--live-read-only", "--execute"], "local_probe_max_items_requires_start_index"),
            (["--probe-local-one-index", "0", "--probe-local-start-index", "1",
              "--allow-local-media-read", "--live-read-only", "--execute"],
             "local_probe_modes_conflict"),
            (["--probe-local-one-index", "0", "--probe-local-max-items", "3",
              "--allow-local-media-read", "--live-read-only", "--execute"],
             "local_probe_one_index_max_items_conflict"),
            (["--probe-local-start-index", "0", "--live-read-only", "--execute"],
             "local_probe_flags_incomplete"),
            (["--probe-local-start-index", "0", "--allow-local-media-read", "--execute"],
             "local_probe_requires_live_read_only_execute"),
        ]
        for extra, error_code in cases:
            out, err = io.StringIO(), io.StringIO()
            with patch("cli.clipper.read_absent_correlation_snapshot",
                       side_effect=AssertionError("database must not be read")), \
                 patch("cli.clipper.requests.Session",
                       side_effect=AssertionError("network must not be used")), \
                 patch("cli.clipper.getpass.getpass",
                       side_effect=AssertionError("credentials must not be requested")), \
                 patch("cli.clipper.read_verified_local_video_metadata",
                       side_effect=AssertionError("local media must not be read")), \
                 redirect_stdout(out), redirect_stderr(err):
                code = clipper.main([
                    "r1", "reconcile-correlate", "--database", str(self.base / "missing.sqlite3"),
                    "--endpoint", ENDPOINT, *extra,
                ])
            self.assertEqual(code, 2)
            rendered = out.getvalue() + err.getvalue()
            self.assertIn(error_code, rendered)
            self.assertNotIn(str(self.base), rendered)
            self.assertNotIn(ENDPOINT, rendered)

    def test_g2b_local_probe_gates_fail_before_side_effects(self):
        cases = [
            (["--probe-local-one-index", "0"], "local_probe_flags_incomplete"),
            (["--allow-local-media-read"], "local_probe_flags_incomplete"),
            (["--probe-local-one-index", "0", "--allow-local-media-read"],
             "local_probe_requires_live_read_only_execute"),
            (["--probe-local-one-index", "0", "--allow-local-media-read", "--live-read-only"],
             "local_probe_requires_live_read_only_execute"),
            (["--probe-local-one-index", "-1", "--allow-local-media-read",
              "--live-read-only", "--execute"], "invalid_probe_local_one_index"),
        ]
        for extra, error_code in cases:
            out, err = io.StringIO(), io.StringIO()
            with patch("cli.clipper.read_absent_correlation_snapshot",
                       side_effect=AssertionError("database must not be read")), \
                 patch("cli.clipper.requests.Session",
                       side_effect=AssertionError("network must not be used")), \
                 patch("cli.clipper.getpass.getpass",
                       side_effect=AssertionError("credentials must not be requested")), \
                 patch("cli.clipper.read_verified_local_video_metadata",
                       side_effect=AssertionError("local media must not be read")), \
                 redirect_stdout(out), redirect_stderr(err):
                code = clipper.main([
                    "r1", "reconcile-correlate", "--database", str(self.base / "missing.sqlite3"),
                    "--endpoint", ENDPOINT, *extra,
                ])
            self.assertEqual(code, 2)
            rendered = out.getvalue() + err.getvalue()
            self.assertIn(error_code, rendered)
            self.assertNotIn(str(self.base), rendered)
            self.assertNotIn(ENDPOINT, rendered)

        with patch("cli.clipper.read_absent_correlation_snapshot",
                   side_effect=AssertionError("database must not be read")), \
             patch("cli.clipper.requests.Session",
                   side_effect=AssertionError("network must not be used")), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                clipper.main([
                    "r1", "reconcile-correlate", "--database", str(self.base / "missing.sqlite3"),
                    "--endpoint", ENDPOINT, "--live-read-only", "--execute",
                    "--probe-local-one-index", "not-an-int", "--allow-local-media-read",
                ])

    def test_g2b_local_probe_reads_exactly_one_review_item_and_redacts_output(self):
        self._prepare_v7()
        before_db = self.database.read_bytes()
        before_files = {name: (self.root / name).read_bytes() for name in self.files}
        catalog = self._catalog_for_local_probe()
        expected = self._expected_local_probe_items(catalog)
        self.assertEqual(len(expected), 4)

        selected_shas = []
        for index in (0, 1):
            code, rendered, session, reads = self._run_live_local_probe(index, catalog)
            self.assertEqual(code, 0)
            self.assertEqual(len(reads), 1)
            self.assertEqual(reads[0]["content_sha256"], expected[index].local.content_sha256)
            self.assertEqual(reads[0]["volume_id"], "volume-main")
            self.assertEqual(reads[0]["relative_path"], expected[index].local.relative_path)
            self.assertIn(reads[0]["content_sha256"], reads[0]["allowed_content_sha256"])
            self.assertEqual(len(reads[0]["allowed_content_sha256"]), 4)
            self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
            self.assertIn("one_file=true", rendered)
            self.assertIn("local_media_read=true", rendered)
            self.assertIn("computed_for_one_review_item", rendered)
            self.assertIn("exact_content_verified=false", rendered)
            self.assertIn("missing_confirmed=false", rendered)
            self.assertIn("privacy=unverified", rendered)
            self.assertIn("upload_authorized=false", rendered)
            self.assertNotIn(ENDPOINT, rendered)
            self.assertNotIn("synthetic-user", rendered)
            self.assertNotIn("synthetic-password", rendered)
            self.assertNotIn("volume-main", rendered)
            self.assertNotIn(expected[index].local.content_sha256, rendered)
            self.assertNotIn(expected[index].local.relative_path, rendered)
            for forbidden in ("absent.mov", "absent.mp4", "last.mov", "dup.mp4", "111.25",
                              "1280", "720", "h264"):
                self.assertNotIn(forbidden, rendered)
            selected_shas.append(reads[0]["content_sha256"])
        self.assertNotEqual(selected_shas[0], selected_shas[1])
        self.assertEqual(self.database.read_bytes(), before_db)
        self.assertEqual({name: (self.root / name).read_bytes() for name in self.files}, before_files)

    def test_g2b_local_probe_fails_closed_without_extra_reads(self):
        self._prepare_v7()
        catalog = self._catalog_for_local_probe()
        expected = self._expected_local_probe_items(catalog)

        code, rendered, session, reads = self._run_live_local_probe(99, catalog)
        self.assertEqual(code, 2)
        self.assertEqual(reads, [])
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        self.assertIn("probe_local_one_index_out_of_range", rendered)
        self.assertNotIn(expected[0].local.content_sha256, rendered)
        self.assertNotIn(expected[0].local.relative_path, rendered)
        self.assertNotIn(str(self.base), rendered)

        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": ["upload"]}),
            FakeResponse(200, {"videos": []}),
        ])
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.read_verified_local_video_metadata",
                   side_effect=AssertionError("local media must not be read")), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--live-read-only", "--execute",
                "--probe-local-one-index", "0", "--allow-local-media-read",
            ])
        self.assertEqual(code, 2)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])

    def test_g2b_local_probe_reader_error_is_sanitized(self):
        self._prepare_v7()
        catalog = self._catalog_for_local_probe()
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": ["upload"]}),
            FakeResponse(200, catalog),
        ])
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.read_verified_local_video_metadata",
                   side_effect=LocalMetadataReadError("probe_timeout")), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--live-read-only", "--execute",
                "--probe-local-one-index", "0", "--allow-local-media-read",
            ])
        self.assertEqual(code, 2)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("probe_timeout", rendered)
        self.assertIn("local_probe", rendered)
        self.assertNotIn("Traceback", rendered)
        self.assertNotIn(ENDPOINT, rendered)
        self.assertNotIn(str(self.base), rendered)
        self.assertNotIn("synthetic-user", rendered)
        self.assertNotIn("synthetic-password", rendered)

    def test_g2b_local_batch_runtime_budget_fails_before_first_read(self):
        self._prepare_v7()
        catalog = self._catalog_for_local_probe()
        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": ["upload"]}),
            FakeResponse(200, catalog),
        ])
        out, err = io.StringIO(), io.StringIO()
        with patch("cli.clipper.requests.Session", return_value=session), \
             patch("cli.clipper.getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch("cli.clipper.time.monotonic", side_effect=[0.0, 600.0]), \
             patch("cli.clipper.read_verified_local_video_metadata",
                   side_effect=AssertionError("local media must not be read")), \
             patch.object(sys.stdin, "isatty", return_value=True), \
             redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-correlate", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--live-read-only", "--execute",
                "--probe-local-start-index", "0", "--probe-local-max-items", "3",
                "--allow-local-media-read",
            ])
        self.assertEqual(code, 2)
        self.assertEqual([call[0] for call in session.calls], ["POST", "GET", "GET"])
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("local_probe_runtime_exceeded", rendered)
        self.assertIn('"attempted": 0', rendered)
        self.assertIn('"succeeded": 0', rendered)
        self.assertIn('"failed_index": 0', rendered)
        self.assertNotIn(ENDPOINT, rendered)
        self.assertNotIn(str(self.base), rendered)
        self.assertNotIn("synthetic-user", rendered)
        self.assertNotIn("synthetic-password", rendered)

    def _remote_record(self, id_char: str, name: str, extension: str, *,
                       duration=None, width=None, height=None, codec=None) -> dict:
        info = {"title": None, "private": False}
        if duration is not None:
            info["duration"] = duration
        if width is not None:
            info["width"] = width
        if height is not None:
            info["height"] = height
        if codec is not None:
            info["codec"] = codec
        return {
            "video_id": id_char * 32,
            "extension": extension,
            "path": f"/uploads/{name}",
            "available": True,
            "recorded_at": None,
            "created_at": None,
            "updated_at": None,
            "info": info,
        }

    def test_fetch_default_video_privacy_extracts_strict_boolean(self):
        for expected in (True, False):
            session = FakeSession([
                FakeResponse(200, {
                    "app_config": {
                        "video_defaults": {"private": expected},
                        "api_key": "DO-NOT-LEAK-SECRET",
                    },
                    "steamgriddb_api_key": "DO-NOT-LEAK-OTHER",
                }),
            ])
            client = FireshareAdminCatalogClient(ENDPOINT, session=session)
            self.assertIs(client.fetch_default_video_privacy(), expected)
            self.assertEqual(session.calls[0][0], "GET")
            self.assertTrue(session.calls[0][1].endswith("/api/admin/config"))
            self.assertIs(session.calls[0][2]["allow_redirects"], False)
            self.assertIs(session.calls[0][2]["verify"], True)

    def test_fetch_default_video_privacy_rejects_invalid_schema_and_auth(self):
        bad_bodies = [
            {},
            {"app_config": None},
            {"app_config": {"video_defaults": {}}},
            {"app_config": {"video_defaults": {"private": "true"}}},
            {"app_config": {"video_defaults": {"private": 1}}},
        ]
        for body in bad_bodies:
            client = FireshareAdminCatalogClient(ENDPOINT, session=FakeSession([FakeResponse(200, body)]))
            with self.assertRaises(CorrelationError) as ctx:
                client.fetch_default_video_privacy()
            self.assertEqual(ctx.exception.code, "privacy_config_invalid_schema")

        auth_client = FireshareAdminCatalogClient(ENDPOINT, session=FakeSession([FakeResponse(403, {})]))
        with self.assertRaises(CorrelationError) as ctx:
            auth_client.fetch_default_video_privacy()
        self.assertEqual(ctx.exception.code, "auth_or_permission_denied")

    def test_cli_privacy_check_sanitizes_output_and_requires_tty(self):
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO("")), \
             patch("getpass.getpass", side_effect=AssertionError("prompt should not run")), \
             redirect_stdout(out):
            code = clipper.main([
                "r1", "privacy-check", "--endpoint", ENDPOINT,
                "--live-read-only", "--execute",
            ])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())["error_code"], "tty_required")

        session = FakeSession([
            FakeResponse(200, {}),
            FakeResponse(200, {"authenticated": True, "admin": True, "permissions": []}),
            FakeResponse(200, {
                "app_config": {
                    "video_defaults": {"private": True},
                    "secret_token": "SUPER-SECRET-TOKEN",
                },
            }),
        ])
        out = io.StringIO()
        with patch.object(sys.stdin, "isatty", return_value=True), \
             patch("getpass.getpass", side_effect=["synthetic-user", "synthetic-password"]), \
             patch.object(clipper.requests, "Session", return_value=session), \
             redirect_stdout(out):
            code = clipper.main([
                "r1", "privacy-check", "--endpoint", ENDPOINT,
                "--live-read-only", "--execute",
            ])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload, {
            "default_video_private": True,
            "endpoint_checked": True,
            "result": "ok",
            "stage": "privacy_check",
            "upload_authorized": False,
        })
        rendered = out.getvalue()
        for forbidden in ("SUPER-SECRET-TOKEN", "synthetic-user", "synthetic-password", ENDPOINT):
            self.assertNotIn(forbidden, rendered)

if __name__ == "__main__":
    unittest.main()
