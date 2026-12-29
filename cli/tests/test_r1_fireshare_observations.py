"""Synthetic tests for the explicit v7 existence-observation journal."""
from __future__ import annotations

import hashlib
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.fireshare_candidate import candidate_for_verified_occurrence
from cli.core.fireshare_observations import (
    ExistenceObservationError,
    read_existence_observation_summary,
    read_latest_existence_observation,
    read_reconcile_audit,
    read_reconcile_progress,
    record_existence_observation,
)
from cli.core.fireshare_probe import probe_one_unique_verified_video
from cli.core.inventory import (
    DatabaseError, ImportPolicy, migrate_inventory_to_v7,
    read_local_deduplicated_plan_summary, scan_source, verify_content,
)
from cli.core.volume_identity import VolumeIdentity

SHA_A = hashlib.sha256(b"same synthetic bytes").hexdigest()
SHA_B = hashlib.sha256(b"different synthetic bytes").hexdigest()
ID_A = "a" * 32
ID_B = "b" * 32

class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
    def json(self):
        return self._body

class FakeSession:
    def __init__(self):
        self.calls = []
        self.responses = [
            FakeResponse(200, {"default_folder": "uploads", "images_enabled": False,
                               "supported_video_types": ["mp4"], "supported_image_types": []}),
            FakeResponse(200, {"exists": False}),
        ]
    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.responses.pop(0)
    def close(self):
        pass
    def __getattr__(self, name):
        if name.lower() in {"post", "put", "patch", "delete", "head", "options"}:
            raise AssertionError("forbidden HTTP method")
        raise AttributeError(name)

class FireshareObservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "fixture-volume" / "source"
        self.root.mkdir(parents=True)
        self.database = self.base / "state" / "inventory.sqlite3"
        self.database.parent.mkdir()
        self.file = self.root / "clip.mp4"
        self.bytes = b"synthetic video bytes" * 128
        self.file.write_bytes(self.bytes)
        self.identity = VolumeIdentity("fixture-provider", "fixture-persistent", str(self.root.parent))
        scan_source(self.root, volume_id="fixture-volume", policy=ImportPolicy.HISTORIC,
                    database_path=self.database, identity_resolver=self.resolve)
        verify_content("fixture-volume", "clip.mp4", database_path=self.database,
                       identity_resolver=self.resolve)

    def tearDown(self):
        self.temp.cleanup()

    def resolve(self, _root):
        return self.identity

    def _version(self):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0]

    def test_explicit_migration_preserves_v6_rows_and_read_paths(self):
        before_inventory = {}
        with closing(sqlite3.connect(self.database)) as db:
            before_inventory["sources"] = db.execute("SELECT * FROM sources").fetchall()
            before_inventory["occurrences"] = db.execute("SELECT * FROM occurrences").fetchall()
            before_inventory["contents"] = db.execute("SELECT * FROM contents").fetchall()
        before_media = self.file.read_bytes()
        summary_v6 = read_local_deduplicated_plan_summary(database_path=self.database)
        self.assertFalse(read_existence_observation_summary(database_path=self.database).initialized)
        self.assertEqual(self._version(), 6)

        self.assertTrue(migrate_inventory_to_v7(self.database))
        self.assertFalse(migrate_inventory_to_v7(self.database))
        self.assertEqual(self._version(), 7)
        with closing(sqlite3.connect(self.database)) as db:
            for table, rows in before_inventory.items():
                self.assertEqual(db.execute(f"SELECT * FROM {table}").fetchall(), rows)
            columns = {row[1] for row in db.execute("PRAGMA table_info(fireshare_existence_observations)")}
            self.assertEqual(columns, {
                "observation_id", "endpoint", "content_sha256", "media_kind", "fireshare_id",
                "result", "checked_at", "error_code", "privacy", "exact_content_verified",
                "upload_authorized",
            })
            self.assertNotIn("token", " ".join(columns).lower())
        self.assertEqual(read_local_deduplicated_plan_summary(database_path=self.database).unique_content_groups,
                         summary_v6.unique_content_groups)
        self.assertTrue(read_existence_observation_summary(database_path=self.database).initialized)
        rescanned = scan_source(self.root, volume_id="fixture-volume", database_path=self.database,
                                identity_resolver=self.resolve)
        self.assertEqual((rescanned.added, rescanned.unchanged), (0, 1))
        self.assertEqual(self._version(), 7)
        candidate = candidate_for_verified_occurrence(
            volume_id="fixture-volume", relative_path="clip.mp4",
            database_path=self.database, identity_resolver=self.resolve,
        )
        self.assertEqual(candidate.bytes_consumed, len(self.bytes))
        self.assertFalse(candidate.exact_content_verified)
        self.assertEqual(self.file.read_bytes(), before_media)

    def test_v7_remote_unique_probe_remains_get_only_and_does_not_mutate_db(self):
        migrate_inventory_to_v7(self.database)
        before = self.database.read_bytes()
        session = FakeSession()
        result = probe_one_unique_verified_video(
            endpoint="https://fireshare.example.test", access_token="fixture-token",
            database_path=self.database, session=session, identity_resolver=self.resolve,
        )
        self.assertEqual(result.outcome, "reported_absent_at_check_time")
        self.assertTrue(result.local_candidate_ready)
        self.assertFalse(result.exact_content_verified)
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(all(call[0] == "GET" for call in session.calls))
        self.assertEqual(self.database.read_bytes(), before)

    def test_migration_fails_closed_on_unknown_version_or_namespace_collision(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE fireshare_existence_observations (wrong TEXT)")
            db.commit()
        before = self.database.read_bytes()
        with self.assertRaises(DatabaseError):
            migrate_inventory_to_v7(self.database)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(self._version(), 6)

        with closing(sqlite3.connect(self.database)) as db:
            db.execute("DROP TABLE fireshare_existence_observations")
            db.execute("PRAGMA user_version=8")
            db.commit()
        with self.assertRaises(DatabaseError):
            migrate_inventory_to_v7(self.database)
        self.assertEqual(self._version(), 8)

    def test_append_only_monotonic_history_and_idempotent_duplicate(self):
        migrate_inventory_to_v7(self.database)
        t1, t2, t3 = ("2026-01-01T10:00:00+00:00", "2026-01-01T11:00:00+00:00",
                      "2026-01-01T12:00:00+00:00")
        first = record_existence_observation(
            database_path=self.database, endpoint="https://FIRESHARE.example.test/",
            content_sha256=SHA_A.upper(), media_kind="video", fireshare_id=ID_A.upper(),
            result="remote_exists_candidate", checked_at=t1,
        )
        self.assertTrue(first.inserted)
        duplicate = record_existence_observation(
            database_path=self.database, endpoint="https://fireshare.example.test",
            content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
            result="remote_exists_candidate", checked_at=t1,
        )
        self.assertEqual((duplicate.observation_id, duplicate.inserted), (first.observation_id, False))
        second = record_existence_observation(
            database_path=self.database, endpoint="https://fireshare.example.test",
            content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
            result="reported_absent_at_check_time", checked_at=t2,
        )
        self.assertTrue(second.inserted)
        self.assertGreater(second.observation_id, first.observation_id)
        with self.assertRaises(ExistenceObservationError) as regression:
            record_existence_observation(
                database_path=self.database, endpoint="https://fireshare.example.test",
                content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
                result="indeterminate", checked_at="2026-01-01T10:30:00+00:00", error_code="timeout",
            )
        self.assertEqual(regression.exception.code, "observation_time_regression")
        with self.assertRaises(ExistenceObservationError) as conflict:
            record_existence_observation(
                database_path=self.database, endpoint="https://fireshare.example.test",
                content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
                result="indeterminate", checked_at=t2, error_code="timeout",
            )
        self.assertEqual(conflict.exception.code, "observation_time_conflict")
        third = record_existence_observation(
            database_path=self.database, endpoint="https://fireshare.example.test",
            content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
            result="indeterminate", checked_at=t3, error_code="timeout",
        )
        self.assertTrue(third.inserted)
        summary = read_existence_observation_summary(database_path=self.database)
        self.assertEqual((summary.total_observations, summary.remote_exists_candidate,
                          summary.reported_absent_at_check_time, summary.indeterminate), (3, 1, 1, 1))
        latest = read_latest_existence_observation(
            database_path=self.database, endpoint="https://fireshare.example.test",
            content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
        )
        self.assertEqual((latest.result, latest.error_code), ("indeterminate", "timeout"))

    def test_endpoint_isolation_validation_and_fixed_authority(self):
        migrate_inventory_to_v7(self.database)
        common = dict(database_path=self.database, content_sha256=SHA_A, media_kind="video",
                      fireshare_id=ID_A, result="remote_exists_candidate",
                      checked_at="2026-01-01T10:00:00+00:00")
        record_existence_observation(endpoint="https://a.example.test", **common)
        record_existence_observation(endpoint="https://b.example.test", **common)
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 2)
        self.assertIsNotNone(read_latest_existence_observation(
            database_path=self.database, endpoint="https://a.example.test",
            content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
        ))
        self.assertIsNone(read_latest_existence_observation(
            database_path=self.database, endpoint="https://c.example.test",
            content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
        ))
        for endpoint in ("http://example.test", "https://user:pass@example.test",
                         "https://example.test/api", "https://example.test?token=secret"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ExistenceObservationError):
                record_existence_observation(endpoint=endpoint, **common)
        with self.assertRaises(ExistenceObservationError):
            record_existence_observation(database_path=self.database, endpoint="https://example.test",
                                         content_sha256=ID_A, media_kind="video", fireshare_id=ID_A,
                                         result="remote_exists_candidate")
        with self.assertRaises(ExistenceObservationError):
            record_existence_observation(database_path=self.database, endpoint="https://example.test",
                                         content_sha256=SHA_B, media_kind="video", fireshare_id=ID_A,
                                         result="reported_absent_at_check_time",
                                         checked_at="2026-01-01T10:00:00+00:00",
                                         error_code="not_allowed")
        with self.assertRaises(ExistenceObservationError):
            record_existence_observation(database_path=self.database, endpoint="https://example.test",
                                         content_sha256=SHA_B, media_kind="video", fireshare_id=ID_A,
                                         result="indeterminate", checked_at="2026-01-01T10:00:00+00:00",
                                         error_code="token secret or path")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT privacy,exact_content_verified,upload_authorized "
                             "FROM fireshare_existence_observations LIMIT 1").fetchone()
            self.assertEqual(row, ("unverified", 0, 0))
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("UPDATE fireshare_existence_observations SET upload_authorized=1")
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("DELETE FROM fireshare_existence_observations")

    def test_read_only_status_supports_v6_and_v7_without_disclosure_or_mutation(self):
        v6_before = self.database.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(clipper.main(["r1", "reconcile-status", "--database", str(self.database)]), 0)
        self.assertIn("non inizializzate", out.getvalue())
        self.assertEqual(self.database.read_bytes(), v6_before)
        migrate_inventory_to_v7(self.database)
        record_existence_observation(
            database_path=self.database, endpoint="https://private.example.test",
            content_sha256=SHA_A, media_kind="video", fireshare_id=ID_A,
            result="remote_exists_candidate", checked_at="2026-01-01T10:00:00+00:00",
        )
        v7_before = self.database.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(clipper.main(["r1", "reconcile-status", "--database", str(self.database)]), 0)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("Totale osservazioni: 1", rendered)
        for private in ("private.example.test", SHA_A, ID_A, "fixture-volume", "clip.mp4", "fixture-token"):
            self.assertNotIn(private, rendered)
        self.assertEqual(self.database.read_bytes(), v7_before)
        plan_out, plan_err = io.StringIO(), io.StringIO()
        with redirect_stdout(plan_out), redirect_stderr(plan_err):
            self.assertEqual(clipper.main(["r1", "plan", "--deduplicated-summary",
                                           "--database", str(self.database)]), 0)
        self.assertIn("PIANO LOCALE DEDUPLICATO", plan_out.getvalue())
        self.assertEqual(self.database.read_bytes(), v7_before)

    def test_reconcile_audit_groups_by_extension_and_deduplicates_sha_groups(self):
        endpoint = "https://audit.example.test"
        other_endpoint = "https://other.example.test"
        second_root = self.base / "second" / "source"
        second_root.mkdir(parents=True)
        baseline_root = self.base / "baseline" / "source"
        baseline_root.mkdir(parents=True)

        additional = {
            "copy-a.mp4": self.bytes,
            "clip-copy.mkv": self.bytes,
            "candidate.mp4": b"candidate synthetic bytes",
            "indeterminate.mkv": b"indeterminate synthetic bytes",
            "never.mp4": b"never synthetic bytes",
            "dup-source-a.mp4": b"duplicate synthetic bytes",
            "review.mp4": b"review synthetic bytes",
            "unverified.mp4": b"unverified synthetic bytes",
        }
        for relative_path, content in additional.items():
            (self.root / relative_path).write_bytes(content)
        second_files = {
            "dup-source-b.mp4": b"duplicate synthetic bytes",
            "copy-source-b.mp4": self.bytes,
        }
        for relative_path, content in second_files.items():
            (second_root / relative_path).write_bytes(content)
        baseline_file = baseline_root / "baseline.mp4"
        baseline_file.write_bytes(b"baseline synthetic bytes")

        second_identity = VolumeIdentity("fixture-provider", "fixture-persistent-2", str(second_root.parent))
        baseline_identity = VolumeIdentity("fixture-provider", "fixture-persistent-3", str(baseline_root.parent))
        identities = {
            self.root.resolve(): self.identity,
            second_root.resolve(): second_identity,
            baseline_root.resolve(): baseline_identity,
        }

        def resolve(root):
            return identities[Path(root).resolve()]

        scan_source(self.root, volume_id="fixture-volume", database_path=self.database,
                    identity_resolver=resolve)
        for relative_path in additional:
            if relative_path != "unverified.mp4":
                verify_content("fixture-volume", relative_path, database_path=self.database,
                               identity_resolver=resolve)
        scan_source(second_root, volume_id="fixture-volume-2", policy=ImportPolicy.HISTORIC,
                    database_path=self.database, identity_resolver=resolve)
        for relative_path in second_files:
            verify_content("fixture-volume-2", relative_path, database_path=self.database,
                           identity_resolver=resolve)
        scan_source(baseline_root, volume_id="fixture-volume-baseline", policy=ImportPolicy.BASELINE,
                    database_path=self.database, identity_resolver=resolve)
        verify_content("fixture-volume-baseline", "baseline.mp4", database_path=self.database,
                       identity_resolver=resolve)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE occurrences SET review_required=1 WHERE volume_id=? AND relative_path=?",
                       ("fixture-volume", "review.mp4"))
            db.commit()

        migrate_inventory_to_v7(self.database)
        sha_a = hashlib.sha256(self.bytes).hexdigest()
        sha_candidate = hashlib.sha256(b"candidate synthetic bytes").hexdigest()
        sha_indeterminate = hashlib.sha256(b"indeterminate synthetic bytes").hexdigest()
        sha_never = hashlib.sha256(b"never synthetic bytes").hexdigest()
        sha_duplicate = hashlib.sha256(b"duplicate synthetic bytes").hexdigest()
        record_existence_observation(
            database_path=self.database, endpoint=endpoint, content_sha256=sha_a,
            media_kind="video", fireshare_id="a" * 32,
            result="remote_exists_candidate", checked_at="2026-11-19T00:00:00+00:00",
        )
        record_existence_observation(
            database_path=self.database, endpoint=endpoint, content_sha256=sha_a,
            media_kind="video", fireshare_id="b" * 32,
            result="reported_absent_at_check_time", checked_at="2026-11-19T01:00:00+00:00",
        )
        record_existence_observation(
            database_path=self.database, endpoint=endpoint, content_sha256=sha_candidate,
            media_kind="video", fireshare_id="c" * 32,
            result="remote_exists_candidate", checked_at="2026-11-19T00:00:00+00:00",
        )
        record_existence_observation(
            database_path=self.database, endpoint=endpoint, content_sha256=sha_indeterminate,
            media_kind="video", fireshare_id="d" * 32,
            result="indeterminate", checked_at="2026-11-19T00:00:00+00:00",
            error_code="timeout",
        )
        record_existence_observation(
            database_path=self.database, endpoint=endpoint, content_sha256=sha_duplicate,
            media_kind="video", fireshare_id="f" * 32,
            result="reported_absent_at_check_time", checked_at="2026-11-19T00:00:00+00:00",
        )
        record_existence_observation(
            database_path=self.database, endpoint=other_endpoint, content_sha256=sha_never,
            media_kind="video", fireshare_id="e" * 32,
            result="remote_exists_candidate", checked_at="2026-11-19T00:00:00+00:00",
        )

        before = self.database.read_bytes()
        audit = read_reconcile_audit(database_path=self.database, endpoint=endpoint)
        progress = read_reconcile_progress(database_path=self.database, endpoint=endpoint)
        self.assertEqual(audit.local_video_groups, 5)
        self.assertEqual(audit.observed_groups, 4)
        self.assertEqual(audit.never_observed_groups, 1)
        self.assertEqual(audit.local_video_groups, progress.local_video_groups)
        self.assertEqual(audit.observed_groups, progress.observed_groups)
        self.assertEqual(audit.never_observed_groups, progress.never_observed_groups)
        self.assertEqual(
            sum(item.total_groups for item in audit.categories), progress.local_video_groups,
        )
        self.assertEqual(
            sum(item.remote_exists_candidate for item in audit.categories),
            progress.latest_exists_candidate,
        )
        self.assertEqual(
            sum(item.reported_absent_at_check_time for item in audit.categories),
            progress.latest_absent_at_check_time,
        )
        self.assertEqual(
            sum(item.indeterminate for item in audit.categories), progress.latest_indeterminate,
        )
        categories = {item.extension: item for item in audit.categories}
        self.assertEqual(set(categories), {"mixed", "mp4", "mkv"})
        self.assertEqual(
            (categories["mixed"].total_groups, categories["mixed"].reported_absent_at_check_time),
            (1, 1),
        )
        self.assertEqual(
            (categories["mp4"].total_groups, categories["mp4"].remote_exists_candidate,
             categories["mp4"].reported_absent_at_check_time, categories["mp4"].never_observed),
            (3, 1, 1, 1),
        )
        self.assertEqual(
            (categories["mkv"].total_groups, categories["mkv"].indeterminate), (1, 1),
        )
        self.assertFalse(audit.exact_content_verified)
        self.assertFalse(audit.upload_authorized)
        self.assertFalse(audit.source_mount_verified)
        self.assertEqual((audit.privacy, audit.remote_state, audit.capability_types),
                         ("unverified", "unknown", "not_checked"))
        self.assertEqual(self.database.read_bytes(), before)

        out, err = io.StringIO(), io.StringIO()
        with patch("socket.socket.connect", side_effect=AssertionError("network must not be used")), \
             redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(clipper.main([
                "r1", "reconcile-audit", "--database", str(self.database), "--endpoint", endpoint,
            ]), 0)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("Gruppi video locali: 5; osservati per endpoint: 4; mai osservati: 1", rendered)
        self.assertIn("Totale per stato: candidate=1; absent_at_check=2; indeterminate=1; never=1", rendered)
        self.assertIn("mp4: gruppi=3", rendered)
        self.assertIn("mixed: gruppi=1", rendered)
        self.assertIn("mkv: gruppi=1", rendered)
        self.assertIn("upload_authorized=false", rendered)
        self.assertIn("exact_content_verified=false", rendered)
        self.assertIn("privacy=unverified", rendered)
        self.assertIn("remote_state=unknown", rendered)
        self.assertIn("capability_types=not_checked", rendered)
        self.assertIn("source_mount_verified=false", rendered)
        self.assertNotIn(endpoint, rendered)
        for value in (sha_a, sha_candidate, sha_indeterminate, sha_never, sha_duplicate,
                      "fixture-volume", "copy-a.mp4", "clip-copy.mkv", "a" * 32):
            self.assertNotIn(value, rendered)
        self.assertEqual(self.database.read_bytes(), before)

    def test_reconcile_audit_fails_closed_for_v6_missing_and_malformed_without_paths(self):
        endpoint = "https://audit.example.test"
        v6_before = self.database.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-audit", "--database", str(self.database), "--endpoint", endpoint,
            ])
        self.assertEqual(code, 1)
        rendered = out.getvalue() + err.getvalue()
        self.assertIn("dettagli omessi", rendered)
        self.assertNotIn(str(self.database), rendered)
        self.assertNotIn(endpoint, rendered)
        self.assertNotIn("schema_v7_required", rendered)
        self.assertEqual(self.database.read_bytes(), v6_before)

        missing = self.base / "missing-audit" / "inventory.sqlite3"
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-audit", "--database", str(missing), "--endpoint", endpoint,
            ])
        self.assertEqual(code, 1)
        self.assertFalse(missing.exists())
        self.assertNotIn(str(missing), out.getvalue() + err.getvalue())

        malformed = self.base / "malformed-audit.sqlite3"
        malformed.write_bytes(b"not sqlite")
        malformed_before = malformed.read_bytes()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = clipper.main([
                "r1", "reconcile-audit", "--database", str(malformed), "--endpoint", endpoint,
            ])
        self.assertEqual(code, 1)
        self.assertIn("dettagli omessi", out.getvalue() + err.getvalue())
        self.assertNotIn(str(malformed), out.getvalue() + err.getvalue())
        self.assertEqual(malformed.read_bytes(), malformed_before)

    def test_missing_or_malformed_v6_observation_status_fails_without_creation(self):
        missing = self.base / "missing" / "inventory.sqlite3"
        with self.assertRaises(DatabaseError):
            read_existence_observation_summary(database_path=missing)
        self.assertFalse(missing.exists())
        malformed = self.base / "malformed.sqlite3"
        malformed.write_bytes(b"not sqlite")
        with self.assertRaises(DatabaseError):
            read_existence_observation_summary(database_path=malformed)
        with self.assertRaises(ExistenceObservationError) as missing_record:
            record_existence_observation(
                database_path=missing, endpoint="https://example.test", content_sha256=SHA_A,
                media_kind="video", fireshare_id=ID_A, result="indeterminate", error_code="timeout",
            )
        self.assertEqual(missing_record.exception.code, "inventory_unavailable")
        self.assertFalse(missing.exists())
        v6_before = self.database.read_bytes()
        with self.assertRaises(ExistenceObservationError) as v6_record:
            record_existence_observation(
                database_path=self.database, endpoint="https://example.test", content_sha256=SHA_A,
                media_kind="video", fireshare_id=ID_A, result="indeterminate", error_code="timeout",
            )
        self.assertEqual(v6_record.exception.code, "schema_v7_required")
        self.assertEqual(self.database.read_bytes(), v6_before)
        self.assertEqual(self._version(), 6)


if __name__ == "__main__":
    unittest.main()
