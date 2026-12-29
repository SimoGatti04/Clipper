"""Synthetic tests for the opt-in single-probe existence journal."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.fireshare_candidate import candidate_for_verified_occurrence
from cli.core.fireshare_observations import (
    has_existence_observation_for_group, read_existence_observation_summary,
    read_reconcile_progress, record_existence_observation,
    select_next_unobserved_video_candidate,
)
from cli.core.fireshare_probe import probe_one_unique_verified_video
from cli.core.inventory import (
    ImportPolicy, migrate_inventory_to_v7, scan_source,
    select_local_deduplicated_video_candidate, verify_content,
)
from cli.core.volume_identity import VolumeIdentity

SHA_ALPHA = hashlib.sha256(b"same synthetic alpha").hexdigest()
SHA_BRAVO = hashlib.sha256(b"synthetic bravo").hexdigest()
ENDPOINT = "https://fireshare.example.test"


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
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

    def close(self):
        pass

    def __getattr__(self, name):
        if name.lower() in {"post", "put", "patch", "delete", "head", "options"}:
            raise AssertionError("non-GET request attempted")
        raise AttributeError(name)


class ObservationRecordingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.database = self.base / "inventory.sqlite3"
        self.roots = {}
        self.files = {}
        self._add_source("a-volume", "a", {
            "alpha.mp4": b"same synthetic alpha",
            "bravo.mkv": b"synthetic bravo",
            "cover.png": b"same synthetic alpha",
        })
        self._add_source("b-volume", "b", {
            "alpha-copy.mp4": b"same synthetic alpha",
            "delta.mp4": b"synthetic delta",
        })
        migrate_inventory_to_v7(self.database)
        self.identity = {
            root.resolve(): VolumeIdentity("fixture-provider", volume, str(root.parent))
            for volume, root in self.roots.items()
        }

    def tearDown(self):
        self.temp.cleanup()

    def _add_source(self, volume, label, contents):
        root = self.base / label / "source"
        root.mkdir(parents=True)
        self.roots[volume] = root
        for name, data in contents.items():
            path = root / name
            path.write_bytes(data)
            self.files[(volume, name)] = path
        resolver = lambda _root, vol=volume: VolumeIdentity(
            "fixture-provider", vol, str(root.parent)
        )
        scan_source(
            root, volume_id=volume, policy=ImportPolicy.HISTORIC,
            database_path=self.database, identity_resolver=resolver,
        )
        for name in contents:
            verify_content(
                volume, name, database_path=self.database, identity_resolver=resolver,
            )

    def _resolver(self, root):
        return self.identity[Path(root).resolve()]

    @staticmethod
    def _caps():
        return {
            "default_folder": "uploads", "images_enabled": False,
            "supported_video_types": ["mp4", "mkv"], "supported_image_types": [],
        }

    def _session(self, exists=None, lookup_status=200):
        if lookup_status != 200:
            return FakeSession([FakeResponse(200, self._caps()), FakeResponse(lookup_status, {})])
        return FakeSession([FakeResponse(200, self._caps()), FakeResponse(200, {"exists": exists})])

    def _record(self, observation):
        return record_existence_observation(
            database_path=self.database, endpoint=observation.endpoint,
            content_sha256=observation.content_sha256, media_kind=observation.media_kind,
            fireshare_id=observation.fireshare_id, result=observation.result,
            checked_at=observation.checked_at, error_code=observation.error_code,
        )

    def _probe(self, session, **kwargs):
        return probe_one_unique_verified_video(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=session, identity_resolver=self._resolver, **kwargs,
        )

    def _selected_sha(self, position):
        selected = select_local_deduplicated_video_candidate(
            database_path=self.database, supported_video_types=("mp4", "mkv"),
            candidate_position=position,
        )
        self.assertIsNotNone(selected)
        return selected.content_sha256

    def _latest(self):
        summary = read_existence_observation_summary(database_path=self.database)
        self.assertEqual(summary.total_observations, 1)
        connection = sqlite3.connect(self.database)
        try:
            row = connection.execute(
                "SELECT endpoint,content_sha256,media_kind,fireshare_id,result,checked_at,error_code,"
                "privacy,exact_content_verified,upload_authorized FROM fireshare_existence_observations"
            ).fetchone()
        finally:
            connection.close()
        return row

    def test_positive_negative_and_indeterminate_are_recorded_with_actual_key(self):
        expected_sha = self._selected_sha(1)
        for exists, status, expected in (
            (True, 200, "remote_exists_candidate"),
            (False, 200, "reported_absent_at_check_time"),
        ):
            with self.subTest(expected=expected):
                self.tearDown()
                self.setUp()
                session = self._session(exists=exists)
                result = self._probe(session, observation_recorder=self._record)
                row = self._latest()
                self.assertTrue(result.observation_recorded)
                self.assertIsNone(result.observation_error_code)
                self.assertEqual(row[0], ENDPOINT)
                self.assertEqual(row[1], expected_sha)
                self.assertEqual(row[2], "video")
                self.assertEqual(row[4], expected)
                # The callback supplied a UTC timestamp captured around the lookup.
                self.assertIn("+00:00", row[5])
                self.assertEqual((row[7], row[8], row[9]), ("unverified", 0, 0))
                self.assertEqual(len(session.calls), 2)

        self.tearDown()
        self.setUp()
        expected_sha = self._selected_sha(1)
        session = self._session(lookup_status=500)
        result = self._probe(session, observation_recorder=self._record)
        row = self._latest()
        self.assertTrue(result.observation_recorded)
        self.assertEqual(row[4], "indeterminate")
        self.assertEqual(row[6], "server_error")
        self.assertEqual(len(session.calls), 2)

    def test_duplicate_group_uses_canonical_sha_and_capability_failure_records_nothing(self):
        selected_sha = self._selected_sha(1)
        self.assertIn(selected_sha, {SHA_ALPHA, SHA_BRAVO, hashlib.sha256(b"synthetic delta").hexdigest()})
        session = self._session(exists=True)
        result = self._probe(session, candidate_position=1, observation_recorder=self._record)
        self.assertTrue(result.observation_recorded)
        row = self._latest()
        self.assertEqual(row[1], selected_sha)
        self.assertRegex(session.calls[1][2]["params"]["video_id"], r"^[0-9a-f]{32}$")

        class EmptySession(FakeSession):
            def get(self, url, **kwargs):
                self.calls.append(("GET", url, kwargs))
                return FakeResponse(500, {})

        empty = EmptySession([])
        called = []
        result = self._probe(empty, observation_recorder=lambda observation: called.append(observation))
        self.assertEqual(result.outcome, "indeterminate")
        self.assertEqual(result.stage, "capabilities")
        self.assertFalse(called)
        self.assertIsNone(result.observation_recorded)

    def test_default_probe_leaves_journal_empty_and_media_unchanged(self):
        before = self.database.read_bytes()
        media_before = {key: path.read_bytes() for key, path in self.files.items()}
        session = self._session(exists=True)
        result = self._probe(session)
        self.assertIsNone(result.observation_recorded)
        self.assertEqual(result.outcome, "remote_exists_candidate")
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual({key: path.read_bytes() for key, path in self.files.items()}, media_before)

    def test_v6_and_broken_v7_fail_before_network(self):
        v6 = self.base / "v6.sqlite3"
        root = self.base / "v6-source"
        root.mkdir()
        (root / "old.mp4").write_bytes(b"old")
        resolver = lambda _root: VolumeIdentity("fixture-provider", "v6-volume", str(root.parent))
        scan_source(root, volume_id="v6-volume", policy=ImportPolicy.HISTORIC,
                    database_path=v6, identity_resolver=resolver)
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network called")), \
             patch("getpass.getpass", side_effect=AssertionError("prompt called")):
            output = io.StringIO()
            with redirect_stdout(output):
                status = clipper.main([
                    "r1", "remote-unique-probe", "--live-read-only", "--record-observation",
                    "--database", str(v6), "--endpoint", ENDPOINT, "--max-items", "1",
                    "--max-local-bytes", str(16 * 1024 * 1024),
                ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "schema_v7_required")

        with closing(sqlite3.connect(self.database)) as db:
            db.execute("DROP TRIGGER fireshare_existence_observations_no_update")
            db.execute("CREATE TRIGGER fireshare_existence_observations_no_update BEFORE UPDATE ON "
                       "fireshare_existence_observations BEGIN SELECT 1; END")
            db.commit()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network called")), \
             patch("getpass.getpass", side_effect=AssertionError("prompt called")):
            output = io.StringIO()
            with redirect_stdout(output):
                status = clipper.main([
                    "r1", "remote-unique-probe", "--live-read-only", "--record-observation",
                    "--database", str(self.database), "--endpoint", ENDPOINT,
                    "--max-items", "1", "--max-local-bytes", str(16 * 1024 * 1024),
                ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "observation_schema_invalid")

        with closing(sqlite3.connect(self.database)) as db:
            db.execute("DROP TABLE fireshare_existence_observations")
            db.commit()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network called")), \
             patch("getpass.getpass", side_effect=AssertionError("prompt called")):
            output = io.StringIO()
            with redirect_stdout(output):
                status = clipper.main([
                    "r1", "remote-unique-probe", "--live-read-only", "--record-observation",
                    "--database", str(self.database), "--endpoint", ENDPOINT,
                    "--max-items", "1", "--max-local-bytes", str(16 * 1024 * 1024),
                ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "observation_schema_invalid")


    def _save_for_sha(self, sha, result, checked_at, fireshare_id="c" * 32, endpoint=ENDPOINT,
                      media_kind="video"):
        return record_existence_observation(
            database_path=self.database, endpoint=endpoint, content_sha256=sha,
            media_kind=media_kind, fireshare_id=fireshare_id, result=result,
            checked_at=checked_at, error_code="network_error" if result == "indeterminate" else None,
        )

    def test_candidate_rechecks_selected_full_sha_association(self):
        from cli.core.fireshare_candidate import LocalFireshareCandidateError
        with self.assertRaises(LocalFireshareCandidateError) as caught:
            candidate_for_verified_occurrence(
                volume_id="a-volume", relative_path="alpha.mp4", database_path=self.database,
                identity_resolver=self._resolver, expected_content_sha256=SHA_BRAVO,
            )
        self.assertEqual(caught.exception.code, "selected_content_changed")
        self.assertNotIn(str(self.database), str(caught.exception))

    def test_next_unobserved_advances_by_distinct_sha_and_counts_all_outcomes(self):
        before_media = {key: path.read_bytes() for key, path in self.files.items()}
        observed_shas = []
        for outcome in ("remote_exists_candidate", "reported_absent_at_check_time", "indeterminate"):
            candidate = select_next_unobserved_video_candidate(
                database_path=self.database, endpoint=ENDPOINT,
                supported_video_types=("mp4", "mkv"),
            )
            self.assertIsNotNone(candidate)
            self.assertNotIn(candidate.content_sha256, observed_shas)
            observed_shas.append(candidate.content_sha256)
            session = self._session(
                exists=True if outcome == "remote_exists_candidate" else False,
                lookup_status=500 if outcome == "indeterminate" else 200,
            )
            result = self._probe(
                session, observation_recorder=self._record, next_unobserved=True,
            )
            self.assertEqual(result.outcome, outcome)
            self.assertTrue(result.observation_recorded)
            self.assertEqual(len(session.calls), 2)
        self.assertEqual(len(set(observed_shas)), 3)
        self.assertIsNone(select_next_unobserved_video_candidate(
            database_path=self.database, endpoint=ENDPOINT,
            supported_video_types=("mp4", "mkv"),
        ))
        summary = read_reconcile_progress(database_path=self.database, endpoint=ENDPOINT)
        self.assertEqual(summary.local_video_groups, 3)
        self.assertEqual(summary.observed_groups, 3)
        self.assertEqual(summary.never_observed_groups, 0)
        self.assertEqual(summary.latest_exists_candidate, 1)
        self.assertEqual(summary.latest_absent_at_check_time, 1)
        self.assertEqual(summary.latest_indeterminate, 1)
        self.assertEqual(summary.remote_state, "unknown")
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 3)
        self.assertEqual({key: path.read_bytes() for key, path in self.files.items()}, before_media)

    def test_progress_uses_latest_per_sha_endpoint_and_isolation(self):
        groups = [select_local_deduplicated_video_candidate(
            database_path=self.database, supported_video_types=("mp4", "mkv"),
            candidate_position=i,
        ) for i in (1, 2, 3)]
        self._save_for_sha(groups[0].content_sha256, "remote_exists_candidate", "2026-11-19T00:00:01+00:00")
        self._save_for_sha(groups[0].content_sha256, "reported_absent_at_check_time",
                           "2026-11-19T00:00:02+00:00", fireshare_id="d" * 32)
        self._save_for_sha(groups[1].content_sha256, "indeterminate", "2026-11-19T00:00:03+00:00")
        self._save_for_sha(groups[2].content_sha256, "remote_exists_candidate",
                           "2026-11-19T00:00:04+00:00", endpoint="https://other.example.test")
        summary = read_reconcile_progress(database_path=self.database, endpoint="HTTPS://FIRESHARE.EXAMPLE.TEST/")
        self.assertEqual(summary.local_video_groups, 3)
        self.assertEqual(summary.observed_groups, 2)
        self.assertEqual(summary.never_observed_groups, 1)
        self.assertEqual(summary.latest_exists_candidate, 0)
        self.assertEqual(summary.latest_absent_at_check_time, 1)
        self.assertEqual(summary.latest_indeterminate, 1)
        self.assertFalse(has_existence_observation_for_group(
            database_path=self.database, endpoint=ENDPOINT,
            content_sha256=groups[2].content_sha256, media_kind="video",
        ))
        other = read_reconcile_progress(database_path=self.database, endpoint="https://other.example.test")
        self.assertEqual(other.observed_groups, 1)
        # Images and unsupported local suffixes do not enter the local video-group denominator.
        with sqlite3.connect(self.database) as db:
            image_sha = hashlib.sha256(b"same synthetic alpha").hexdigest()
            db.execute("INSERT INTO fireshare_existence_observations "
                       "(endpoint,content_sha256,media_kind,fireshare_id,result,checked_at,error_code,privacy,"
                       "exact_content_verified,upload_authorized) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (ENDPOINT, image_sha, "image", "e" * 32, "remote_exists_candidate",
                        "2026-11-19T00:00:06.000000+00:00", None, "unverified", 0, 0))
        summary = read_reconcile_progress(database_path=self.database, endpoint=ENDPOINT)
        self.assertEqual(summary.observed_groups, 2)

    def test_next_selection_excludes_review_unverified_baseline_and_history(self):
        # Add synthetic ineligible rows without touching any real inventory.
        review_root = self.base / "review" / "source"
        review_root.mkdir(parents=True)
        review_file = review_root / "review.mp4"
        review_file.write_bytes(b"review-only synthetic media")
        review_resolver = lambda _root: VolumeIdentity("fixture-provider", "review-volume", str(review_root.parent))
        scan_source(review_root, volume_id="review-volume", policy=ImportPolicy.HISTORIC,
                    database_path=self.database, identity_resolver=review_resolver)
        verify_content("review-volume", "review.mp4", database_path=self.database,
                       identity_resolver=review_resolver)
        baseline_root = self.base / "baseline" / "source"
        baseline_root.mkdir(parents=True)
        (baseline_root / "baseline.mp4").write_bytes(b"baseline-only synthetic media")
        baseline_resolver = lambda _root: VolumeIdentity("fixture-provider", "baseline-volume", str(baseline_root.parent))
        scan_source(baseline_root, volume_id="baseline-volume", policy=ImportPolicy.BASELINE,
                    database_path=self.database, identity_resolver=baseline_resolver)
        unverified_root = self.base / "unverified" / "source"
        unverified_root.mkdir(parents=True)
        (unverified_root / "unverified.mp4").write_bytes(b"unverified-only synthetic media")
        unverified_resolver = lambda _root: VolumeIdentity("fixture-provider", "unverified-volume", str(unverified_root.parent))
        scan_source(unverified_root, volume_id="unverified-volume", policy=ImportPolicy.HISTORIC,
                    database_path=self.database, identity_resolver=unverified_resolver)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE occurrences SET review_required=1 WHERE volume_id='review-volume'")
            db.execute("INSERT INTO occurrence_history "
                       "(volume_id,relative_path,size,mtime_ns,device_id,inode,disposition,first_seen,"
                       "content_sha256,verification_state,review_required,archived_at) "
                       "SELECT volume_id,relative_path,size,mtime_ns,device_id,inode,disposition,first_seen,"
                       "content_sha256,verification_state,review_required,'2026-11-19T00:00:00+00:00' "
                       "FROM occurrences WHERE volume_id='baseline-volume'")
            db.commit()
        selected = [select_next_unobserved_video_candidate(
            database_path=self.database, endpoint=ENDPOINT,
            supported_video_types=("mp4", "mkv"),
        )]
        self.assertIsNotNone(selected[0])
        # Every currently eligible video SHA is one of the original verified groups.
        original_shas = {
            hashlib.sha256(b"same synthetic alpha").hexdigest(),
            hashlib.sha256(b"synthetic bravo").hexdigest(),
            hashlib.sha256(b"synthetic delta").hexdigest(),
        }
        self.assertIn(selected[0].content_sha256, original_shas)
        for _ in range(2):
            self._save_for_sha(selected[-1].content_sha256, "indeterminate",
                               f"2026-11-19T00:00:0{len(selected)}+00:00")
            selected.append(select_next_unobserved_video_candidate(
                database_path=self.database, endpoint=ENDPOINT,
                supported_video_types=("mp4", "mkv"),
            ))
        self.assertTrue(all(item is not None and item.content_sha256 in original_shas for item in selected))
        self._save_for_sha(selected[-1].content_sha256, "indeterminate", "2026-11-19T00:00:04+00:00")
        self.assertIsNone(select_next_unobserved_video_candidate(
            database_path=self.database, endpoint=ENDPOINT,
            supported_video_types=("mp4", "mkv"),
        ))

    def test_next_unobserved_requires_recording_and_no_candidate_skips_exists_get(self):
        from cli.core.fireshare_probe import FireshareProbeError
        with self.assertRaises(FireshareProbeError) as missing_record:
            self._probe(self._session(exists=False), next_unobserved=True)
        self.assertEqual(missing_record.exception.error_code, "next_unobserved_requires_recording")
        candidate_shas = [select_local_deduplicated_video_candidate(
            database_path=self.database, supported_video_types=("mp4", "mkv"),
            candidate_position=position,
        ).content_sha256 for position in (1, 2, 3)]
        for index, sha in enumerate(candidate_shas):
            self._save_for_sha(sha, "indeterminate", f"2026-11-19T00:00:0{index+1}+00:00")
        before = self.database.read_bytes()
        session = self._session(exists=False)
        from cli.core.fireshare_probe import FireshareProbeError
        with self.assertRaises(FireshareProbeError) as caught:
            self._probe(session, observation_recorder=self._record, next_unobserved=True)
        self.assertEqual(caught.exception.error_code, "no_unobserved_video_candidate")
        self.assertEqual(len(session.calls), 1)  # capability only; no existence GET
        self.assertEqual(self.database.read_bytes(), before)

    def test_concurrent_observation_after_local_candidate_read_stops_before_exists_get(self):
        from cli.core import fireshare_probe
        from cli.core.fireshare_probe import FireshareProbeError
        actual_candidate = fireshare_probe.candidate_for_verified_occurrence
        selected_sha = self._selected_sha(1)

        def mutate_journal_after_candidate(**kwargs):
            candidate = actual_candidate(**kwargs)
            self._save_for_sha(selected_sha, "indeterminate", "2026-11-19T00:00:01+00:00")
            return candidate

        session = self._session(exists=False)
        with patch.object(fireshare_probe, "candidate_for_verified_occurrence",
                          side_effect=mutate_journal_after_candidate):
            with self.assertRaises(FireshareProbeError) as caught:
                self._probe(session, observation_recorder=self._record, next_unobserved=True)
        self.assertEqual(caught.exception.error_code, "candidate_observed_during_probe")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 1)

    def test_reconcile_progress_cli_is_read_only_sanitized_and_does_not_use_network(self):
        summary_before = read_reconcile_progress(database_path=self.database, endpoint=ENDPOINT)
        raw_db = self.database.read_bytes()
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-progress", "--database", str(self.database), "--endpoint", ENDPOINT,
            ])
        self.assertEqual(status, 0)
        rendered = output.getvalue()
        self.assertIn(f"Gruppi video locali riconosciuti: {summary_before.local_video_groups}", rendered)
        self.assertIn("Esito remoto attuale: sconosciuto", rendered)
        for secret in (str(self.database), SHA_ALPHA, "a-volume", "alpha.mp4"):
            self.assertNotIn(secret, rendered)
        self.assertEqual(self.database.read_bytes(), raw_db)

    def test_next_unobserved_never_retries_a_group_observed_for_same_sha_even_with_different_id(self):
        first = select_next_unobserved_video_candidate(
            database_path=self.database, endpoint=ENDPOINT, supported_video_types=("mp4", "mkv"),
        )
        self._save_for_sha(first.content_sha256, "indeterminate", "2026-11-19T00:00:01+00:00", "f" * 32)
        selected = select_next_unobserved_video_candidate(
            database_path=self.database, endpoint=ENDPOINT, supported_video_types=("mp4", "mkv"),
        )
        self.assertNotEqual(selected.content_sha256, first.content_sha256)

    def test_cli_help_exposes_record_observation(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as exited:
            clipper.main(["r1", "remote-unique-probe", "--help"])
        self.assertEqual(exited.exception.code, 0)
        self.assertIn("--record-observation", output.getvalue())

    def test_cli_next_unobserved_requires_record_and_records_single_candidate(self):
        class Tty:
            def isatty(self):
                return True

        with patch("sys.stdin", type("NonTty", (), {"isatty": lambda self: False})()), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network called")), \
             patch("getpass.getpass", side_effect=AssertionError("prompt called")):
            no_record = io.StringIO()
            with redirect_stdout(no_record):
                status = clipper.main([
                    "r1", "remote-unique-probe", "--live-read-only", "--next-unobserved",
                    "--database", str(self.database), "--endpoint", ENDPOINT,
                    "--max-items", "1", "--max-local-bytes", str(16 * 1024 * 1024),
                ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(no_record.getvalue())["error_code"], "next_unobserved_requires_recording")
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 0)
        conflict = io.StringIO()
        with patch("sys.stdin", type("NonTty", (), {"isatty": lambda self: False})()), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network called")), \
             patch("getpass.getpass", side_effect=AssertionError("prompt called")), \
             redirect_stdout(conflict):
            status = clipper.main([
                "r1", "remote-unique-probe", "--live-read-only", "--next-unobserved",
                "--record-observation", "--candidate-position", "2", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--max-items", "1", "--max-local-bytes", str(16 * 1024 * 1024),
            ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(conflict.getvalue())["error_code"], "candidate_position_conflicts_with_next")

        session = self._session(exists=False)
        output = io.StringIO()
        with patch("sys.stdin", Tty()), patch("sys.stdout", output), \
             patch("getpass.getpass", return_value="fixture-secret"), \
             patch.object(clipper, "resolve_volume_identity", side_effect=self._resolver), \
             patch.object(clipper.requests, "Session", return_value=session):
            status = clipper.main([
                "r1", "remote-unique-probe", "--live-read-only", "--next-unobserved",
                "--record-observation", "--database", str(self.database), "--endpoint", ENDPOINT,
                "--max-items", "1", "--max-local-bytes", str(16 * 1024 * 1024),
            ])
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(output.getvalue())["observation_recorded"])
        self.assertEqual(len(session.calls), 2)

    def test_cli_flag_records_one_row_and_default_does_not(self):
        class Tty:
            def isatty(self):
                return True

        def run(*extra):
            output = io.StringIO()
            session = self._session(exists=True)
            with patch("sys.stdin", Tty()), patch("sys.stdout", output), \
                 patch("getpass.getpass", return_value="fixture-secret"), \
                 patch.object(clipper, "resolve_volume_identity", side_effect=self._resolver), \
                 patch.object(clipper.requests, "Session", return_value=session):
                status = clipper.main([
                    "r1", "remote-unique-probe", "--live-read-only", "--database", str(self.database),
                    "--endpoint", ENDPOINT, "--max-items", "1",
                    "--max-local-bytes", str(16 * 1024 * 1024), *extra,
                ])
            return status, json.loads(output.getvalue()), output.getvalue(), session

        status, payload, text, session = run()
        self.assertEqual(status, 0)
        self.assertNotIn("observation_recorded", payload)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 0)

        status, payload, text, session = run("--record-observation")
        self.assertEqual(status, 0)
        self.assertTrue(payload["observation_recorded"])
        self.assertNotIn("fixture-secret", text)
        self.assertNotIn(str(self.database), text)
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 1)

    def test_non_tty_and_invalid_flags_cannot_record_or_issue_get(self):
        class NonTty:
            def isatty(self):
                return False
        output = io.StringIO()
        with patch("sys.stdin", NonTty()), patch("sys.stdout", output), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network called")), \
             patch("getpass.getpass", side_effect=AssertionError("prompt called")):
            status = clipper.main([
                "r1", "remote-unique-probe", "--live-read-only", "--record-observation",
                "--database", str(self.database), "--endpoint", ENDPOINT,
                "--max-items", "1", "--max-local-bytes", str(16 * 1024 * 1024),
            ])
        self.assertEqual(status, 2)
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 0)

        with self.assertRaises(SystemExit):
            with redirect_stderr(io.StringIO()):
                clipper.main([
                    "r1", "remote-unique-probe", "--live-read-only", "--record-observation",
                    "--database", str(self.database), "--endpoint", ENDPOINT,
                    "--max-items", "2", "--max-local-bytes", str(16 * 1024 * 1024),
                ])
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 0)

    def test_recording_failure_after_lookup_is_explicit_and_sanitized(self):
        class Tty:
            def isatty(self):
                return True
        output = io.StringIO()
        session = self._session(exists=True)
        with patch("sys.stdin", Tty()), patch("sys.stdout", output), \
             patch("getpass.getpass", return_value="fixture-secret"), \
             patch.object(clipper, "resolve_volume_identity", side_effect=self._resolver), \
             patch.object(clipper.requests, "Session", return_value=session), \
             patch.object(clipper, "record_existence_observation",
                          side_effect=RuntimeError("private failure")):
            status = clipper.main([
                "r1", "remote-unique-probe", "--live-read-only", "--record-observation",
                "--database", str(self.database), "--endpoint", ENDPOINT, "--max-items", "1",
                "--max-local-bytes", str(16 * 1024 * 1024),
            ])
        self.assertEqual(status, 2)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["result"], "remote_exists_candidate")
        self.assertFalse(payload["observation_recorded"])
        self.assertEqual(payload["observation_error_code"], "observation_write_failed")
        self.assertEqual(len(session.calls), 2)
        self.assertNotIn("private failure", output.getvalue())
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 0)

    def test_cli_output_and_reconcile_status_do_not_leak_identity(self):
        class Tty:
            def isatty(self):
                return True
        session = self._session(exists=False)
        output = io.StringIO()
        with patch("sys.stdin", Tty()), patch("sys.stdout", output), \
             patch("getpass.getpass", return_value="fixture-secret"), \
             patch.object(clipper, "resolve_volume_identity", side_effect=self._resolver), \
             patch.object(clipper.requests, "Session", return_value=session):
            status = clipper.main([
                "r1", "remote-unique-probe", "--live-read-only", "--record-observation",
                "--database", str(self.database), "--endpoint", ENDPOINT, "--max-items", "1",
                "--max-local-bytes", str(16 * 1024 * 1024),
            ])
        self.assertEqual(status, 0)
        rendered = output.getvalue()
        for value in (str(self.database), "a-volume", "alpha.mp4", SHA_ALPHA, "fixture-secret"):
            self.assertNotIn(value, rendered)
        self.assertEqual(json.loads(rendered)["observation_recorded"], True)
        reports = io.StringIO()
        with redirect_stdout(reports):
            self.assertEqual(clipper.main(["r1", "reconcile-status", "--database", str(self.database)]), 0)
        rendered_summary = reports.getvalue()
        self.assertIn("Totale osservazioni: 1", rendered_summary)
        self.assertNotIn(SHA_ALPHA, rendered_summary)


if __name__ == "__main__":
    unittest.main()
