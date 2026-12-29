"""Synthetic-only tests for bounded sequential existence reconciliation."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.fireshare_batch import (
    ReconcileBatchError,
    DEFAULT_SESSION_INTERVAL_SECONDS, DEFAULT_SESSION_ITEMS,
    DEFAULT_SESSION_RUNTIME_SECONDS, MAX_SESSION_ITEMS,
    MAX_SESSION_RUNTIME_SECONDS, MIN_SESSION_INTERVAL_SECONDS,
    read_reconcile_batch_preflight, read_reconcile_session_preflight,
    reconcile_batch_lock, run_reconcile_batch, run_reconcile_session,
    validate_reconcile_batch_options, validate_reconcile_session_options,
)
from cli.core.fireshare_probe import RemoteProbeResult
from cli.core.fireshare_observations import (
    read_existence_observation_summary,
    record_existence_observation,
    select_next_unobserved_video_candidate,
)
from cli.core.inventory import (
    ImportPolicy, migrate_inventory_to_v7, scan_source,
    select_local_deduplicated_video_candidate, verify_content,
)
from cli.core.volume_identity import VolumeIdentity

ENDPOINT = "https://fireshare.example.test"

class FakeResponse:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body

class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.active = 0
        self.max_active = 0

    def get(self, url, **kwargs):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.calls.append(("GET", url, kwargs))
        try:
            if not self.responses:
                raise AssertionError("unexpected HTTP request")
            response = self.responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            return response
        finally:
            self.active -= 1

    def close(self):
        pass

    def __getattr__(self, name):
        if name.lower() in {"post", "put", "patch", "delete", "head", "options"}:
            raise AssertionError("non-GET request attempted")
        raise AttributeError(name)

class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

class Tty:
    def isatty(self):
        return True

class NonTty:
    def isatty(self):
        return False

class FireshareBatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.database = self.base / "inventory.sqlite3"
        self.roots = {}
        self.files = {}
        self._add_source("a-volume", "a", {
            "alpha.mp4": b"synthetic alpha",
            "bravo.mkv": b"synthetic bravo",
            "review.mp4": b"synthetic review",
            "cover.png": b"synthetic alpha",
            "unverified.mp4": b"synthetic unverified",
        }, verify=("alpha.mp4", "bravo.mkv", "review.mp4", "cover.png"))
        self._add_source("b-volume", "b", {
            "alpha-copy.mp4": b"synthetic alpha",
            "charlie.mp4": b"synthetic charlie",
            "delta.mkv": b"synthetic delta",
        }, verify=("alpha-copy.mp4", "charlie.mp4", "delta.mkv"))
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE occurrences SET review_required=1 WHERE volume_id='a-volume' AND relative_path='review.mp4'")
        migrate_inventory_to_v7(self.database)
        self.identity = {
            root.resolve(): VolumeIdentity("fixture-provider", volume, str(root.parent))
            for volume, root in self.roots.items()
        }

    def tearDown(self):
        self.temp.cleanup()

    def _add_source(self, volume, label, contents, verify=()):
        root = self.base / label / "source"
        root.mkdir(parents=True)
        self.roots[volume] = root
        for name, data in contents.items():
            path = root / name
            path.write_bytes(data)
            self.files[(volume, name)] = path
        resolver = lambda _root, vol=volume: VolumeIdentity("fixture-provider", vol, str(root.parent))
        scan_source(
            root, volume_id=volume, policy=ImportPolicy.HISTORIC,
            database_path=self.database, identity_resolver=resolver,
        )
        for name in verify:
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

    def _session(self, lookups):
        responses = []
        for lookup in lookups:
            responses.append(FakeResponse(200, self._caps()))
            if isinstance(lookup, tuple):
                responses.append(FakeResponse(lookup[0], lookup[1]))
            else:
                responses.append(FakeResponse(200, {"exists": bool(lookup)}))
        return FakeSession(responses)

    def _record(self, observation):
        return record_existence_observation(
            database_path=self.database, endpoint=observation.endpoint,
            content_sha256=observation.content_sha256,
            media_kind=observation.media_kind,
            fireshare_id=observation.fireshare_id,
            result=observation.result, checked_at=observation.checked_at,
            error_code=observation.error_code,
        )

    def _run(self, session, **kwargs):
        return run_reconcile_batch(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=session, identity_resolver=self._resolver,
            observation_recorder=self._record, **kwargs,
        )

    def _progress(self):
        return read_reconcile_batch_preflight(
            database_path=self.database, endpoint=ENDPOINT,
            max_items=1, min_interval_seconds=30,
        )

    def _journal_shas(self):
        with closing(sqlite3.connect(self.database)) as db:
            return [row[0] for row in db.execute(
                "SELECT content_sha256 FROM fireshare_existence_observations ORDER BY observation_id"
            )]

    def test_three_items_are_sequential_bounded_and_rate_limited(self):
        clock = FakeClock()
        session = self._session([False, True, False])
        before_media = {key: path.read_bytes() for key, path in self.files.items()}
        result = self._run(
            session, max_items=3, min_interval_seconds=30,
            sleep=clock.sleep, monotonic=clock.monotonic,
        )
        self.assertEqual(result.state, "complete")
        self.assertEqual((result.processed, result.remote_exists_candidate,
                          result.reported_absent_at_check_time), (3, 1, 2))
        self.assertEqual(len(session.calls), 6)
        self.assertEqual(session.max_active, 1)
        self.assertTrue(all(call[0] == "GET" for call in session.calls))
        self.assertEqual(clock.sleeps, [30, 30])
        self.assertEqual(len(set(self._journal_shas())), 3)
        self.assertEqual({key: path.read_bytes() for key, path in self.files.items()}, before_media)

    def test_resume_uses_journal_and_does_not_repeat_a_group(self):
        first = self._run(self._session([False]), max_items=1)
        self.assertEqual((first.state, first.processed), ("complete", 1))
        first_shas = self._journal_shas()
        second = self._run(self._session([True]), max_items=1)
        self.assertEqual((second.state, second.processed), ("complete", 1))
        second_shas = self._journal_shas()
        self.assertEqual(len(second_shas), 2)
        self.assertEqual(len(set(second_shas)), 2)
        self.assertNotEqual(first_shas, second_shas)

    def test_indeterminate_is_journaled_then_batch_stops_and_is_not_retried(self):
        session = self._session([(500, {})])
        result = self._run(session, max_items=3)
        self.assertEqual(result.state, "stopped")
        self.assertEqual((result.processed, result.indeterminate), (1, 1))
        self.assertEqual(result.stopped_error_code, "server_error")
        self.assertEqual(len(session.calls), 2)
        observed = self._journal_shas()
        self.assertEqual(len(observed), 1)
        # The next invocation starts with the next unobserved group, not the
        # indeterminate one.
        second = self._run(self._session([False]), max_items=1)
        self.assertEqual((second.state, second.processed), ("complete", 1))
        self.assertEqual(len(set(self._journal_shas())), 2)
        self.assertNotEqual(self._journal_shas()[0], self._journal_shas()[1])

    def test_missing_source_stops_without_skipping_to_another_file(self):
        selected = select_next_unobserved_video_candidate(
            database_path=self.database, endpoint=ENDPOINT,
            supported_video_types=("mp4", "mkv"),
        )
        self.assertIsNotNone(selected)
        self.files[(selected.volume_id, selected.relative_path)].unlink()
        session = FakeSession([FakeResponse(200, self._caps())])
        result = self._run(session, max_items=3)
        self.assertEqual(result.state, "stopped")
        self.assertEqual(result.processed, 0)
        self.assertIn(result.stopped_error_code, {
            "source_file_unavailable", "source_file_changed", "source_path_changed",
        })
        self.assertEqual(len(session.calls), 1)  # one capability GET, no existence GET or next item
        self.assertEqual(self._journal_shas(), [])

    def test_recorder_failure_after_lookup_stops_batch(self):
        session = self._session([True])
        def failing_recorder(_observation):
            raise RuntimeError("private failure")
        result = run_reconcile_batch(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=session, identity_resolver=self._resolver,
            observation_recorder=failing_recorder, max_items=3,
        )
        self.assertEqual(result.state, "stopped")
        self.assertEqual(result.processed, 0)
        self.assertEqual(result.stopped_error_code, "observation_write_failed")
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(self._journal_shas(), [])

    def test_no_candidate_skips_network(self):
        for offset in range(4):
            selected = select_next_unobserved_video_candidate(
                database_path=self.database, endpoint=ENDPOINT,
                supported_video_types=("mp4", "mkv"),
            )
            self.assertIsNotNone(selected)
            record_existence_observation(
                database_path=self.database, endpoint=ENDPOINT,
                content_sha256=selected.content_sha256, media_kind="video",
                fireshare_id=f"{offset:032x}", result="indeterminate",
                checked_at=f"2026-11-19T00:00:0{offset}+00:00", error_code="manual",
            )
        session = self._session([])
        result = self._run(session, max_items=3)
        self.assertEqual(result.state, "no_candidates")
        self.assertEqual(result.processed, 0)
        self.assertEqual(session.calls, [])

    def test_endpoint_isolation_keeps_group_eligible_for_target_endpoint(self):
        selected = select_next_unobserved_video_candidate(
            database_path=self.database, endpoint=ENDPOINT,
            supported_video_types=("mp4", "mkv"),
        )
        record_existence_observation(
            database_path=self.database, endpoint="https://other.example.test",
            content_sha256=selected.content_sha256, media_kind="video",
            fireshare_id="a" * 32, result="indeterminate",
            checked_at="2026-11-19T00:00:01+00:00", error_code="manual",
        )
        session = self._session([False])
        result = self._run(session, max_items=1)
        self.assertEqual((result.state, result.processed), ("complete", 1))
        with closing(sqlite3.connect(self.database)) as db:
            endpoints = [row[0] for row in db.execute(
                "SELECT endpoint FROM fireshare_existence_observations ORDER BY observation_id"
            )]
        self.assertEqual(endpoints, ["https://other.example.test", ENDPOINT])

    def test_fixed_limits_and_lock_conflict(self):
        for max_items in (0, 4):
            with self.assertRaises(ReconcileBatchError) as caught:
                validate_reconcile_batch_options(
                    endpoint=ENDPOINT, max_items=max_items,
                    min_interval_seconds=30, timeout_seconds=10,
                )
            self.assertEqual(caught.exception.code, "max_items_out_of_range")
        with self.assertRaises(ReconcileBatchError) as caught:
            validate_reconcile_batch_options(
                endpoint=ENDPOINT, max_items=1, min_interval_seconds=29.9,
                timeout_seconds=10,
            )
        self.assertEqual(caught.exception.code, "min_interval_too_small")
        with reconcile_batch_lock(self.database):
            with self.assertRaises(ReconcileBatchError) as caught:
                with reconcile_batch_lock(self.database):
                    self.fail("nested lock unexpectedly acquired")
        self.assertEqual(caught.exception.code, "lock_held")

    def test_lock_rejects_symlink_and_unsafe_permissions(self):
        lock_path = self.database.with_name(self.database.name + ".reconcile.lock")
        target = self.base / "other.lock"
        target.write_text("x")
        lock_path.symlink_to(target)
        with self.assertRaises(ReconcileBatchError) as caught:
            with reconcile_batch_lock(self.database):
                pass
        self.assertEqual(caught.exception.code, "lock_invalid")
        lock_path.unlink()
        lock_path.write_text("x")
        os.chmod(lock_path, 0o644)
        with self.assertRaises(ReconcileBatchError) as caught:
            with reconcile_batch_lock(self.database):
                pass
        self.assertEqual(caught.exception.code, "lock_permissions_invalid")

    def test_dry_run_cli_is_network_free_media_free_and_read_only(self):
        before = self.database.read_bytes()
        before_media = {key: path.read_bytes() for key, path in self.files.items()}
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
             patch("sys.stdin", NonTty()), redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--max-items", "3",
            ])
        self.assertEqual(status, 0, output.getvalue())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["mode"], "dry_run")
        self.assertEqual(payload["local_video_groups"], 4)
        self.assertEqual(payload["never_observed_groups"], 4)
        self.assertEqual(payload["latest_indeterminate"], 0)
        self.assertFalse(payload["token_required"])
        self.assertFalse(payload["exact_content_verified"])
        self.assertFalse(payload["upload_authorized"])
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual({key: path.read_bytes() for key, path in self.files.items()}, before_media)
        self.assertFalse(self.database.with_name(self.database.name + ".reconcile.lock").exists())
        rendered = output.getvalue()
        for private in (str(self.database), "a-volume", "alpha.mp4", ENDPOINT):
            self.assertNotIn(private, rendered)

    def test_cli_gates_before_token_or_network(self):
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
             redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--execute",
            ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"],
                         "execute_requires_live_read_only_and_record_observations")
        for extra in (["--live-read-only"], ["--record-observations"]):
            output = io.StringIO()
            with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
                 patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
                 redirect_stdout(output):
                status = clipper.main([
                    "r1", "reconcile-batch", "--database", str(self.database),
                    "--endpoint", ENDPOINT, "--execute", *extra,
                ])
            self.assertEqual(status, 2)
            self.assertEqual(json.loads(output.getvalue())["error_code"],
                             "execute_requires_live_read_only_and_record_observations")

        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
             patch("sys.stdin", NonTty()), redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--execute", "--live-read-only",
                "--record-observations",
            ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "tty_required")

    def test_cli_execute_one_item_is_sanitized_and_journals_once(self):
        session = self._session([False])
        output = io.StringIO()
        with patch("sys.stdin", Tty()), patch("sys.stdout", output), \
             patch("getpass.getpass", return_value="hidden-fixture-token"), \
             patch.object(clipper, "resolve_volume_identity", side_effect=self._resolver), \
             patch.object(clipper.requests, "Session", return_value=session):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--execute", "--live-read-only",
                "--record-observations", "--max-items", "1",
                "--min-interval-seconds", "30", "--timeout-seconds", "10",
            ])
        self.assertEqual(status, 0, output.getvalue())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["result"], "complete")
        self.assertEqual(payload["processed"], 1)
        self.assertEqual(payload["reported_absent_at_check_time"], 1)
        self.assertFalse(payload["exact_content_verified"])
        self.assertFalse(payload["upload_authorized"])
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 1)
        text = output.getvalue()
        for private in (str(self.database), "a-volume", "alpha.mp4", "hidden-fixture-token", ENDPOINT):
            self.assertNotIn(private, text)

    def test_v6_and_no_tty_fail_closed(self):
        v6 = self.base / "v6.sqlite3"
        root = self.base / "v6" / "source"
        root.mkdir(parents=True)
        (root / "old.mp4").write_bytes(b"old")
        resolver = lambda _root: VolumeIdentity("fixture-provider", "v6-volume", str(root.parent))
        scan_source(root, volume_id="v6-volume", policy=ImportPolicy.HISTORIC,
                    database_path=v6, identity_resolver=resolver)
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(v6), "--endpoint", ENDPOINT,
            ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "schema_v7_required")

    def test_cli_no_candidates_does_not_prompt_or_use_network(self):
        for offset in range(4):
            selected = select_next_unobserved_video_candidate(
                database_path=self.database, endpoint=ENDPOINT,
                supported_video_types=("mp4", "mkv"),
            )
            self.assertIsNotNone(selected)
            record_existence_observation(
                database_path=self.database, endpoint=ENDPOINT,
                content_sha256=selected.content_sha256, media_kind="video",
                fireshare_id=f"{offset:032x}", result="indeterminate",
                checked_at=f"2026-11-19T00:00:0{offset}+00:00", error_code="manual",
            )
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
             patch("sys.stdin", NonTty()), redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--execute", "--live-read-only",
                "--record-observations", "--max-items", "3",
            ])
        self.assertEqual(status, 0, output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["result"], "no_candidates")

    def test_cli_v6_real_mode_fails_before_token_or_network(self):
        v6 = self.base / "v6-real.sqlite3"
        root = self.base / "v6-real" / "source"
        root.mkdir(parents=True)
        (root / "old.mp4").write_bytes(b"old")
        resolver = lambda _root: VolumeIdentity("fixture-provider", "v6-real-volume", str(root.parent))
        scan_source(root, volume_id="v6-real-volume", policy=ImportPolicy.HISTORIC,
                    database_path=v6, identity_resolver=resolver)
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
             redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(v6), "--endpoint", ENDPOINT,
                "--execute", "--live-read-only", "--record-observations",
            ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "schema_v7_required")

    def test_cli_rejects_invalid_max_and_interval(self):
        with self.assertRaises(SystemExit):
            with redirect_stderr(io.StringIO()):
                clipper.main([
                    "r1", "reconcile-batch", "--database", str(self.database),
                    "--endpoint", ENDPOINT, "--max-items", "4",
                ])
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-batch", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--min-interval-seconds", "29.9",
            ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "min_interval_too_small")

    def test_shared_lock_blocks_single_recording_probe_before_prompt(self):
        with reconcile_batch_lock(self.database):
            with patch("sys.stdin", Tty()), \
                 patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
                 patch("getpass.getpass", side_effect=AssertionError("token prompt used")):
                output = io.StringIO()
                with redirect_stdout(output):
                    status = clipper.main([
                        "r1", "remote-unique-probe", "--live-read-only",
                        "--record-observation", "--next-unobserved",
                        "--database", str(self.database), "--endpoint", ENDPOINT,
                        "--max-items", "1", "--max-local-bytes", str(16 * 1024 * 1024),
                    ])
        self.assertEqual(status, 2)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["error_code"], "lock_held")
        self.assertFalse(payload["observation_recorded"])
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 0)

    def test_session_hard_bounds_and_defaults(self):
        valid = validate_reconcile_session_options(
            endpoint=ENDPOINT, max_items=100, max_runtime_seconds=1800,
            min_interval_seconds=5, timeout_seconds=10,
        )
        self.assertEqual(valid, ENDPOINT)
        self.assertEqual(MAX_SESSION_ITEMS, 100)
        self.assertEqual(MAX_SESSION_RUNTIME_SECONDS, 1800)
        self.assertEqual(MIN_SESSION_INTERVAL_SECONDS, 5)
        self.assertEqual(DEFAULT_SESSION_INTERVAL_SECONDS, 10)
        self.assertEqual(DEFAULT_SESSION_ITEMS, 10)
        self.assertEqual(DEFAULT_SESSION_RUNTIME_SECONDS, 900)
        cases = [
            (101, 900, 10, 10, "max_items_out_of_range"),
            (True, 900, 10, 10, "max_items_out_of_range"),
            (1, 1801, 10, 10, "runtime_out_of_range"),
            (1, float("nan"), 10, 10, "runtime_out_of_range"),
            (1, float("inf"), 10, 10, "runtime_out_of_range"),
            (1, -1, 10, 10, "runtime_out_of_range"),
            (1, True, 10, 10, "runtime_out_of_range"),
            (1, 900, 4.999, 10, "min_interval_too_small"),
            (1, 900, float("nan"), 10, "min_interval_too_small"),
            (1, 900, float("inf"), 10, "min_interval_too_small"),
            (1, 900, -1, 10, "min_interval_too_small"),
            (1, 900, True, 10, "min_interval_too_small"),
            (1, 900, 10, 10.01, "timeout_out_of_range"),
            (1, 900, 10, float("nan"), "timeout_out_of_range"),
            (1, 900, 10, float("inf"), "timeout_out_of_range"),
            (1, 900, 10, -1, "timeout_out_of_range"),
            (1, 900, 10, True, "timeout_out_of_range"),
        ]
        for items, runtime, interval, timeout, code in cases:
            with self.subTest(code=code), self.assertRaises((ReconcileBatchError, clipper.FireshareProbeError)) as caught:
                validate_reconcile_session_options(
                    endpoint=ENDPOINT, max_items=items,
                    max_runtime_seconds=runtime,
                    min_interval_seconds=interval, timeout_seconds=timeout,
                )
            self.assertEqual(getattr(caught.exception, "code", getattr(caught.exception, "error_code", None)), code)

    @staticmethod
    def _fake_success_probe(**_kwargs):
        return RemoteProbeResult(
            stage="existence_check", outcome="reported_absent_at_check_time",
            capability_state="available", lookup_state="reported_absent_at_check_time",
            privacy="unverified", local_candidate_ready=True,
            observation_recorded=True,
        )

    def test_session_respects_100_item_cap_and_10_second_spacing(self):
        clock = FakeClock()
        calls = []
        def fake_probe(**kwargs):
            calls.append(kwargs)
            clock.now += 1
            return self._fake_success_probe(**kwargs)
        result = run_reconcile_session(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=object(), observation_recorder=self._record,
            identity_resolver=self._resolver, max_items=100,
            max_runtime_seconds=1800, min_interval_seconds=10,
            timeout_seconds=10, sleep=clock.sleep, monotonic=clock.monotonic,
            probe=fake_probe,
        )
        self.assertEqual(result.state, "limit_reached")
        self.assertEqual(result.processed, 100)
        self.assertEqual(len(calls), 100)
        self.assertEqual(clock.sleeps, [9] * 99)
        self.assertTrue(all(call["max_items"] == 1 and call["next_unobserved"] for call in calls))

    def test_session_actual_probe_processes_100_distinct_groups(self):
        database = self.base / "bulk.sqlite3"
        root = self.base / "bulk" / "source"
        root.mkdir(parents=True)
        for index in range(100):
            (root / f"bulk-{index:03d}.mp4").write_bytes(f"synthetic-bulk-{index}".encode())
        def resolver(_root):
            return VolumeIdentity("fixture-provider", "bulk-volume", str(root.parent))
        scan_source(
            root, volume_id="bulk-volume", policy=ImportPolicy.HISTORIC,
            database_path=database, identity_resolver=resolver,
        )
        for index in range(100):
            verify_content(
                "bulk-volume", f"bulk-{index:03d}.mp4",
                database_path=database, identity_resolver=resolver,
            )
        migrate_inventory_to_v7(database)
        session = FakeSession(
            [FakeResponse(200, self._caps()), FakeResponse(200, {"exists": False})] * 100
        )
        clock = FakeClock()
        result = run_reconcile_session(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=database,
            session=session, identity_resolver=resolver,
            observation_recorder=lambda observation: record_existence_observation(
                database_path=database, endpoint=observation.endpoint,
                content_sha256=observation.content_sha256,
                media_kind=observation.media_kind,
                fireshare_id=observation.fireshare_id,
                result=observation.result, checked_at=observation.checked_at,
                error_code=observation.error_code,
            ),
            max_items=100, max_runtime_seconds=1800,
            min_interval_seconds=5, timeout_seconds=10,
            sleep=clock.sleep, monotonic=clock.monotonic,
        )
        self.assertEqual(result.state, "limit_reached")
        self.assertEqual(result.processed, 100)
        self.assertEqual(len(session.calls), 200)
        self.assertEqual(session.max_active, 1)
        with closing(sqlite3.connect(database)) as db:
            observations = db.execute(
                "SELECT content_sha256 FROM fireshare_existence_observations"
            ).fetchall()
        self.assertEqual(len(observations), 100)
        self.assertEqual(len({row[0] for row in observations}), 100)

    def test_session_accepts_explicit_5_second_spacing(self):
        clock = FakeClock()
        starts = []
        def fake_probe(**kwargs):
            starts.append(clock.now)
            clock.now += 1
            return self._fake_success_probe(**kwargs)
        result = run_reconcile_session(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=object(), observation_recorder=self._record,
            identity_resolver=self._resolver, max_items=3,
            max_runtime_seconds=900, min_interval_seconds=5,
            timeout_seconds=10, sleep=clock.sleep, monotonic=clock.monotonic,
            probe=fake_probe,
        )
        self.assertEqual(result.processed, 3)
        self.assertEqual(starts, [0, 5, 10])
        self.assertEqual(clock.sleeps, [4, 4])

    def test_session_slow_lookup_does_not_add_fixed_interval(self):
        clock = FakeClock()
        starts = []
        def fake_probe(**kwargs):
            starts.append(clock.now)
            clock.now += 30
            return self._fake_success_probe(**kwargs)
        result = run_reconcile_session(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=object(), observation_recorder=self._record,
            identity_resolver=self._resolver, max_items=3,
            max_runtime_seconds=900, min_interval_seconds=10,
            timeout_seconds=10, sleep=clock.sleep, monotonic=clock.monotonic,
            probe=fake_probe,
        )
        self.assertEqual(result.processed, 3)
        self.assertEqual(starts, [0, 30, 60])
        self.assertEqual(clock.sleeps, [])

    def test_session_runtime_budget_stops_before_starting_next_candidate(self):
        clock = FakeClock()
        starts = []
        def fake_probe(**kwargs):
            starts.append(clock.now)
            clock.now += 5
            return self._fake_success_probe(**kwargs)
        result = run_reconcile_session(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=object(), observation_recorder=self._record,
            identity_resolver=self._resolver, max_items=20,
            max_runtime_seconds=100, min_interval_seconds=60,
            timeout_seconds=10, sleep=clock.sleep, monotonic=clock.monotonic,
            probe=fake_probe,
        )
        self.assertEqual(result.state, "limit_reached")
        self.assertEqual(result.processed, 2)
        self.assertEqual(starts, [0, 60])
        self.assertLessEqual(result.elapsed_seconds, 100)

    def test_session_status_failures_stop_without_retry(self):
        cases = [
            ("capability_401", [FakeResponse(401, {})], 1, 0, "auth_or_permission_denied"),
            ("exists_401", [FakeResponse(200, self._caps()), FakeResponse(401, {})],
             2, 1, "auth_or_permission_denied"),
            ("exists_429", [FakeResponse(200, self._caps()), FakeResponse(429, {})],
             2, 1, "unexpected_http_status"),
            ("exists_503", [FakeResponse(200, self._caps()), FakeResponse(503, {})],
             2, 1, "server_error"),
            ("exists_timeout", [FakeResponse(200, self._caps()),
                                clipper.requests.Timeout("private timeout detail")],
             2, 1, "timeout"),
        ]
        for label, responses, call_count, processed, code in cases:
            with self.subTest(label=label):
                before_count = read_existence_observation_summary(
                    database_path=self.database,
                ).total_observations
                session = FakeSession(responses)
                clock = FakeClock()
                result = self._run_session(session, max_items=3, clock=clock)
                self.assertEqual(result.state, "stopped")
                self.assertEqual(result.processed, processed)
                self.assertEqual(result.stopped_error_code, code)
                self.assertEqual(len(session.calls), call_count)
                self.assertEqual(clock.sleeps, [])
                self.assertNotIn("private timeout detail", repr(result))
                after_count = read_existence_observation_summary(
                    database_path=self.database,
                ).total_observations
                self.assertEqual(after_count, before_count + (1 if processed else 0))

    def test_session_interruption_is_sanitized_and_keeps_completed_count(self):
        clock = FakeClock()
        calls = []
        def interrupt_second(**kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return self._fake_success_probe(**kwargs)
        result = run_reconcile_session(
            endpoint=ENDPOINT, access_token="secret-do-not-show", database_path=self.database,
            session=object(), observation_recorder=self._record,
            identity_resolver=self._resolver, max_items=3,
            max_runtime_seconds=300, min_interval_seconds=60,
            timeout_seconds=10, sleep=clock.sleep, monotonic=clock.monotonic,
            probe=interrupt_second,
        )
        self.assertEqual(result.state, "interrupted")
        self.assertEqual(result.processed, 1)
        self.assertEqual(result.stopped_error_code, "interrupted")
        self.assertNotIn("secret-do-not-show", repr(result))

    def test_session_interrupt_then_resume_uses_journal_not_same_group(self):
        first_session = FakeSession([
            FakeResponse(200, self._caps()), FakeResponse(200, {"exists": False}),
            KeyboardInterrupt(),
        ])
        clock = FakeClock()
        first = self._run_session(first_session, max_items=3, clock=clock)
        self.assertEqual(first.state, "interrupted")
        self.assertEqual(first.processed, 1)
        self.assertEqual(len(first_session.calls), 3)
        journal_after_interrupt = self._journal_shas()
        self.assertEqual(len(journal_after_interrupt), 1)

        resumed_session = self._session([True])
        resumed = self._run_session(resumed_session, max_items=1)
        self.assertEqual(resumed.state, "limit_reached")
        self.assertEqual(resumed.processed, 1)
        journal_after_resume = self._journal_shas()
        self.assertEqual(len(journal_after_resume), 2)
        self.assertEqual(len(set(journal_after_resume)), 2)
        self.assertEqual(len(resumed_session.calls), 2)

    def test_session_stops_on_indeterminate_and_journals_once(self):
        session = self._session([(500, {})])
        clock = FakeClock()
        result = self._run_session(session, max_items=5, clock=clock)
        self.assertEqual(result.state, "stopped")
        self.assertEqual(result.processed, 1)
        self.assertEqual(result.indeterminate, 1)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(read_existence_observation_summary(database_path=self.database).total_observations, 1)

    def _run_session(self, session, *, max_items=1, clock=None):
        clock = clock or FakeClock()
        return run_reconcile_session(
            endpoint=ENDPOINT, access_token="fixture-secret", database_path=self.database,
            session=session, identity_resolver=self._resolver,
            observation_recorder=self._record, max_items=max_items,
            max_runtime_seconds=900, min_interval_seconds=10, timeout_seconds=10,
            sleep=clock.sleep, monotonic=clock.monotonic,
        )

    def test_session_dry_run_cli_has_no_network_prompt_or_writes(self):
        before = self.database.read_bytes()
        output = io.StringIO()
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
             patch("sys.stdin", NonTty()), redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-session", "--database", str(self.database),
                "--endpoint", ENDPOINT,
            ])
        self.assertEqual(status, 0, output.getvalue())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["max_items"], 10)
        self.assertEqual(payload["max_runtime_seconds"], 900)
        self.assertEqual(payload["min_interval_seconds"], 10)
        self.assertEqual(payload["never_observed_groups"], 4)
        self.assertEqual(self.database.read_bytes(), before)
        for private in (str(self.database), "a-volume", "alpha.mp4", ENDPOINT):
            self.assertNotIn(private, output.getvalue())

    def test_session_cli_requires_all_gates_and_explicit_execute_limits(self):
        cases = [
            ["--execute"],
            ["--execute", "--live-read-only"],
            ["--execute", "--record-observations"],
            ["--execute", "--live-read-only", "--record-observations"],
        ]
        for flags in cases:
            output = io.StringIO()
            with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
                 patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
                 redirect_stdout(output):
                status = clipper.main([
                    "r1", "reconcile-session", "--database", str(self.database),
                    "--endpoint", ENDPOINT, *flags,
                ])
            self.assertEqual(status, 2)
            self.assertNotIn("fixture-secret", output.getvalue())
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO("")), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
             patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
             redirect_stdout(output):
            status = clipper.main([
                "r1", "reconcile-session", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--execute", "--live-read-only",
                "--record-observations", "--max-items", "2",
                "--max-runtime-seconds", "600",
            ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "tty_required")

    def test_session_cli_lock_conflict_fails_before_token_or_network(self):
        output = io.StringIO()
        with reconcile_batch_lock(self.database):
            with patch("sys.stdin", Tty()), \
                 patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
                 patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
                 redirect_stdout(output):
                status = clipper.main([
                    "r1", "reconcile-session", "--database", str(self.database),
                    "--endpoint", ENDPOINT, "--execute", "--live-read-only",
                    "--record-observations", "--max-items", "1",
                    "--max-runtime-seconds", "120",
                ])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "lock_held")
        self.assertNotIn(str(self.database), output.getvalue())

    def test_session_cli_rejects_hard_cap_and_low_interval_before_token_or_network(self):
        cases = [
            (["--max-items", "101"], "max_items_out_of_range"),
            (["--min-interval-seconds", "4.999"], "min_interval_too_small"),
        ]
        for extra, code in cases:
            output = io.StringIO()
            with patch.object(clipper.requests, "Session", side_effect=AssertionError("network used")), \
                 patch("getpass.getpass", side_effect=AssertionError("token prompt used")), \
                 patch("sys.stdin", NonTty()), redirect_stdout(output):
                status = clipper.main([
                    "r1", "reconcile-session", "--database", str(self.database),
                    "--endpoint", ENDPOINT, *extra,
                ])
            self.assertEqual(status, 2)
            self.assertEqual(json.loads(output.getvalue())["error_code"], code)
            self.assertNotIn(str(self.database), output.getvalue())

    def test_session_execute_cli_one_item_uses_fake_gets_and_lock(self):
        session = self._session([True])
        output = io.StringIO()
        with patch("sys.stdin", Tty()), patch("sys.stdout", output), \
             patch("getpass.getpass", return_value="fixture-token"), \
             patch.object(clipper, "resolve_volume_identity", side_effect=self._resolver), \
             patch.object(clipper.requests, "Session", return_value=session):
            status = clipper.main([
                "r1", "reconcile-session", "--database", str(self.database),
                "--endpoint", ENDPOINT, "--execute", "--live-read-only",
                "--record-observations", "--max-items", "1",
                "--max-runtime-seconds", "120", "--min-interval-seconds", "60",
            ])
        self.assertEqual(status, 0, output.getvalue())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["result"], "limit_reached")
        self.assertEqual(payload["processed"], 1)
        self.assertEqual(len(session.calls), 2)
        self.assertFalse(payload["exact_content_verified"])
        self.assertFalse(payload["upload_authorized"])
        self.assertNotIn("fixture-token", output.getvalue())

    def test_observation_journal_preserves_privacy_and_no_upload_authority(self):
        self._run(self._session([True]), max_items=1)
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT privacy,exact_content_verified,upload_authorized,result "
                "FROM fireshare_existence_observations"
            ).fetchone()
        self.assertEqual(row, ("unverified", 0, 0, "remote_exists_candidate"))
