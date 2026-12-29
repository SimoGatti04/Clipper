"""Offline tests for the explicitly gated, read-only one-item Fireshare probe."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from cli.core.fireshare_identity import PREFIX_LIMIT
from cli.core import fireshare_candidate as candidate_module
from cli.core.fireshare_identity import derive_fireshare_id_candidate
from cli.core.fireshare_probe import (
    FireshareProbeError,
    probe_known_remote_video,
    probe_one_verified_video,
    validate_probe_arguments,
)
from cli.core.inventory import ImportPolicy, scan_source, verify_content
from cli.core.volume_identity import VolumeIdentity


class FakeResponse:
    def __init__(self, status_code, body=None, json_error=False, headers=None):
        self.status_code = status_code
        self._body = body
        self._json_error = json_error
        self.headers = headers or {}

    def json(self):
        if self._json_error:
            raise ValueError("private response detail")
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response

    def close(self):
        return None

    def __getattr__(self, method):
        if method.lower() in {"post", "put", "patch", "delete", "head", "options"}:
            raise AssertionError(f"forbidden HTTP method used: {method}")
        raise AttributeError(method)


class FireshareProbeOfflineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "synthetic-mount" / "source"
        self.root.mkdir(parents=True)
        self.database = self.base / "state" / "inventory.sqlite3"
        self.database.parent.mkdir()
        self.volume_id = "fixture-volume-private"
        self.identity = VolumeIdentity("fixture-provider", "fixture-persistent-id", str(self.root.parent))
        self.video = self.root / "clip.mp4"
        self.video_bytes = b"synthetic video bytes" * 1024
        self.video.write_bytes(self.video_bytes)
        self.image = self.root / "cover.png"
        self.image.write_bytes(b"synthetic image bytes")
        scan_source(
            self.root, volume_id=self.volume_id, policy=ImportPolicy.HISTORIC,
            database_path=self.database, identity_resolver=self.resolver,
        )
        for name in ("clip.mp4", "cover.png"):
            verify_content(
                self.volume_id, name, database_path=self.database, identity_resolver=self.resolver,
            )

    def tearDown(self):
        self.temp.cleanup()

    def resolver(self, _root):
        return self.identity

    @staticmethod
    def caps_body():
        return {"default_folder": "uploads", "images_enabled": False,
                "supported_video_types": ["mp4"], "supported_image_types": []}

    def run_probe(self, session, **kwargs):
        return probe_one_verified_video(
            endpoint="https://fireshare.example.test", access_token="synthetic-secret-token",
            volume_id=self.volume_id, database_path=self.database, session=session,
            identity_resolver=self.resolver, **kwargs,
        )

    def run_positive_control(self, session, *, watch_url="https://fireshare.example.test/w/0123456789abcdef0123456789abcdef", **kwargs):
        return probe_known_remote_video(
            endpoint="https://fireshare.example.test", access_token="synthetic-secret-token",
            watch_url=watch_url, session=session, **kwargs,
        )

    def test_remote_positive_control_reports_known_present_reference_only(self):
        private_id = "0123456789abcdef0123456789abcdef"
        watch_url = f"https://fireshare.example.test/w/{private_id}"
        session = FakeSession([
            FakeResponse(200, self.caps_body()),
            FakeResponse(200, {"exists": True, "video_id": private_id, "title": "private-title",
                               "url": f"/w/{private_id}", "private-marker": "must-not-escape"}),
        ])
        with patch.object(candidate_module, "candidate_for_verified_occurrence",
                          side_effect=AssertionError("local inventory accessed")), \
             patch("cli.core.fireshare_probe._readonly_connection",
                   side_effect=AssertionError("SQLite accessed")):
            result = self.run_positive_control(session, watch_url=watch_url)
        self.assertEqual(result.outcome, "remote_reference_present_at_check_time")
        self.assertFalse(result.local_candidate_ready)
        self.assertFalse(result.exact_content_verified)
        self.assertEqual(result.privacy, "unverified")
        self.assertEqual([call[0] for call in session.calls], ["GET", "GET"])
        self.assertTrue(session.calls[0][1].endswith("/api/upload/token"))
        self.assertTrue(session.calls[1][1].endswith("/api/upload/token/exists"))
        self.assertEqual(session.calls[1][2]["params"], {"video_id": private_id})
        for _, _, options in session.calls:
            self.assertEqual(options["headers"]["Authorization"], "Bearer synthetic-secret-token")
            self.assertTrue(options["verify"])
            self.assertFalse(options["allow_redirects"])
            self.assertLessEqual(options["timeout"], 10)
        self.assertEqual(len(session.responses), 0)

    def test_remote_positive_control_absence_is_only_time_bounded_observation(self):
        session = FakeSession([FakeResponse(200, self.caps_body()), FakeResponse(200, {"exists": False})])
        result = self.run_positive_control(session)
        self.assertEqual(result.outcome, "reported_absent_at_check_time")
        self.assertFalse(result.local_candidate_ready)
        self.assertFalse(result.exact_content_verified)
        self.assertEqual(result.privacy, "unverified")
        self.assertEqual(len(session.calls), 2)

    def test_remote_positive_control_rejects_bad_reference_before_any_get(self):
        bad_links = (
            "not-a-url", "http://fireshare.example.test/w/0123456789abcdef0123456789abcdef",
            "https://other.example.test/w/0123456789abcdef0123456789abcdef",
            "https://user@fireshare.example.test/w/0123456789abcdef0123456789abcdef",
            "https://fireshare.example.test/w/not-an-id",
            "https://fireshare.example.test/w/0123456789abcdef0123456789abcdef?x=private",
            "https://fireshare.example.test/video/0123456789abcdef0123456789abcdef",
        )
        for watch_url in bad_links:
            with self.subTest(watch_url="redacted"), self.assertRaises(FireshareProbeError) as caught:
                self.run_positive_control(FakeSession([]), watch_url=watch_url)
            self.assertEqual(caught.exception.error_code, "invalid_watch_link")
            self.assertNotIn(watch_url, str(caught.exception))

    def test_remote_positive_control_fails_closed_without_extra_get(self):
        failures = [
            FakeResponse(401, {}), FakeResponse(403, {}), FakeResponse(404, {}),
            FakeResponse(500, {}), FakeResponse(302, {}, headers={"Location": "https://evil.test"}),
            FakeResponse(200, {}, json_error=True), FakeResponse(200, {"bad": "schema"}),
            requests.Timeout("private token and URL"), requests.ConnectionError("private response data"),
        ]
        for response in failures:
            with self.subTest(response=type(response).__name__, status=getattr(response, "status_code", None)):
                session = FakeSession([response])
                result = self.run_positive_control(session)
                self.assertEqual(result.outcome, "indeterminate")
                self.assertEqual(result.lookup_state, "not_run")
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(session.calls[0][0], "GET")
        for response in (
            FakeResponse(401, {}), FakeResponse(403, {}), FakeResponse(404, {}),
            FakeResponse(500, {}), FakeResponse(200, {}, json_error=True),
            FakeResponse(200, {"exists": "true"}), requests.Timeout("private ID"),
        ):
            session = FakeSession([FakeResponse(200, self.caps_body()), response])
            result = self.run_positive_control(session)
            self.assertEqual(result.outcome, "indeterminate")
            self.assertEqual(len(session.calls), 2)
            self.assertTrue(all(call[0] == "GET" for call in session.calls))

    def test_positive_control_cli_hides_watch_link_and_token_and_emits_safe_flags(self):
        from cli import clipper
        private_id = "0123456789abcdef0123456789abcdef"
        watch_url = f"https://fireshare.example.test/w/{private_id}"
        token = "synthetic-super-secret-token"
        session = FakeSession([
            FakeResponse(200, self.caps_body()),
            FakeResponse(200, {"exists": True, "video_id": private_id, "title": "private-title"}),
        ])
        class TTY:
            def isatty(self):
                return True
        stdout, stderr = io.StringIO(), io.StringIO()
        args = ["r1", "remote-positive-control", "--live-read-only", "--endpoint",
                "https://fireshare.example.test", "--max-items", "1"]
        with patch("sys.stdin", TTY()), patch("sys.stdout", stdout), patch("sys.stderr", stderr), \
             patch("getpass.getpass", side_effect=[watch_url, token]), \
             patch.object(clipper.requests, "Session", return_value=session):
            self.assertEqual(clipper.main(args), 0)
        rendered = stdout.getvalue() + stderr.getvalue()
        for private_value in (watch_url, private_id, token, "private-title"):
            self.assertNotIn(private_value, rendered)
        body = json.loads(stdout.getvalue())
        self.assertEqual(body["result"], "remote_reference_present_at_check_time")
        self.assertFalse(body["local_candidate_ready"])
        self.assertFalse(body["exact_content_verified"])
        self.assertFalse(body["upload_authorized"])
        self.assertEqual(body["privacy"], "unverified")
        self.assertEqual(len(session.calls), 2)

    def test_positive_control_cli_sanitizes_remote_errors_and_private_response(self):
        from cli import clipper
        private_id = "abcdef0123456789abcdef0123456789"
        watch_url = f"https://fireshare.example.test/w/{private_id}"
        token = "hidden-token-marker"
        session = FakeSession([
            FakeResponse(200, self.caps_body()),
            FakeResponse(500, {"title": "secret-title-marker", "detail": "secret-body-marker"}),
        ])
        class TTY:
            def isatty(self):
                return True
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdin", TTY()), patch("sys.stdout", stdout), patch("sys.stderr", stderr), \
             patch("getpass.getpass", side_effect=[watch_url, token]), \
             patch.object(clipper.requests, "Session", return_value=session):
            self.assertEqual(clipper.main([
                "r1", "remote-positive-control", "--live-read-only", "--endpoint",
                "https://fireshare.example.test", "--max-items", "1",
            ]), 2)
        rendered = stdout.getvalue() + stderr.getvalue()
        for private_value in (watch_url, private_id, token, "secret-title-marker", "secret-body-marker"):
            self.assertNotIn(private_value, rendered)
        body = json.loads(stdout.getvalue())
        self.assertEqual(body["result"], "indeterminate")
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(all(call[0] == "GET" for call in session.calls))

    def test_positive_control_invalid_flags_and_non_tty_stop_before_prompt_or_network(self):
        from cli import clipper
        for args in (
            ["r1", "remote-positive-control", "--endpoint", "https://fireshare.example.test", "--max-items", "1"],
            ["r1", "remote-positive-control", "--live-read-only", "--endpoint",
             "https://fireshare.example.test", "--max-items", "2"],
        ):
            with patch("getpass.getpass", side_effect=AssertionError("prompted")), \
                 patch.object(clipper.requests, "Session", side_effect=AssertionError("session created")), \
                 patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                clipper.main(args)
        with patch("sys.stdin", type("TTY", (), {"isatty": lambda self: True})()), \
             patch("sys.stdout", io.StringIO()) as stdout, patch("sys.stderr", io.StringIO()), \
             patch("getpass.getpass", side_effect=["https://evil.example.test/w/0123456789abcdef0123456789abcdef",
                                                     AssertionError("token prompt should not run")]), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("session created")):
            self.assertEqual(clipper.main([
                "r1", "remote-positive-control", "--live-read-only", "--endpoint",
                "https://fireshare.example.test", "--max-items", "1",
            ]), 2)
            self.assertEqual(json.loads(stdout.getvalue())["error_code"], "invalid_watch_link")
        with patch("sys.stdin", io.StringIO()), patch("sys.stdout", io.StringIO()), \
             patch("sys.stderr", io.StringIO()), patch("getpass.getpass", side_effect=AssertionError("prompted")), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("session created")):
            self.assertEqual(clipper.main([
                "r1", "remote-positive-control", "--live-read-only", "--endpoint",
                "https://fireshare.example.test", "--max-items", "1",
            ]), 2)

    def test_candidate_positions_select_distinct_stable_eligible_videos(self):
        extras = {}
        for name, payload in (
            ("a.mp4", b"video-a"), ("b.mp4", b"video-b"), ("c.mp4", b"video-c"),
            ("b0-review.mp4", b"review-video"), ("b1-unverified.mp4", b"unverified-video"),
        ):
            path = self.root / name
            extras[name] = payload * 2048
            path.write_bytes(extras[name])
        scan_source(
            self.root, volume_id=self.volume_id, policy=ImportPolicy.HISTORIC,
            database_path=self.database, identity_resolver=self.resolver,
        )
        for name in ("a.mp4", "b.mp4", "c.mp4", "b0-review.mp4"):
            verify_content(self.volume_id, name, database_path=self.database, identity_resolver=self.resolver)
        import sqlite3
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "UPDATE occurrences SET review_required=1 WHERE volume_id=? AND relative_path=?",
                (self.volume_id, "b0-review.mp4"),
            )

        before_db = self.database.read_bytes()
        before_files = {name: (self.root / name).read_bytes() for name in (*extras, "clip.mp4", "cover.png")}
        expected = [
            derive_fireshare_id_candidate(io.BytesIO(extras[name])).fireshare_id
            for name in ("a.mp4", "b.mp4", "c.mp4")
        ]
        observed = []
        for position in (1, 2, 3, 1):
            session = FakeSession([
                FakeResponse(200, self.caps_body()), FakeResponse(200, {"exists": False}),
            ])
            result = self.run_probe(session, candidate_position=position)
            self.assertEqual(result.outcome, "reported_absent_at_check_time")
            self.assertFalse(result.exact_content_verified)
            self.assertEqual([call[0] for call in session.calls], ["GET", "GET"])
            self.assertEqual(session.calls[1][2]["params"].keys(), {"video_id"})
            observed.append(session.calls[1][2]["params"]["video_id"])
        self.assertEqual(observed, [expected[0], expected[1], expected[2], expected[0]])
        self.assertEqual(len(set(observed[:3])), 3)
        self.assertEqual(self.database.read_bytes(), before_db)
        self.assertEqual(before_files, {name: (self.root / name).read_bytes() for name in before_files})

    def test_candidate_position_bounds_and_missing_position_fail_closed(self):
        for invalid in (0, 7, True, 1.5):
            session = FakeSession([])
            with self.subTest(position=invalid):
                with self.assertRaises(FireshareProbeError) as caught:
                    self.run_probe(session, candidate_position=invalid)
                self.assertEqual(caught.exception.error_code, "candidate_position_out_of_range")
                self.assertEqual(session.calls, [])

        session = FakeSession([FakeResponse(200, self.caps_body())])
        with self.assertRaises(FireshareProbeError) as caught:
            self.run_probe(session, candidate_position=6)
        self.assertEqual(caught.exception.stage, "local_selection")
        self.assertEqual(caught.exception.error_code, "no_eligible_video")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0][0], "GET")

    def test_candidate_then_exists_is_two_serial_gets_and_read_only(self):
        before_db = self.database.read_bytes()
        before_media = self.video.read_bytes()
        session = FakeSession([FakeResponse(200, self.caps_body()), FakeResponse(200, {"exists": True})])
        result = self.run_probe(session)
        self.assertEqual(result.outcome, "remote_exists_candidate")
        self.assertTrue(result.local_candidate_ready)
        self.assertFalse(result.exact_content_verified)
        self.assertEqual(result.privacy, "unverified")
        self.assertEqual(len(session.calls), 2)
        self.assertEqual([call[0] for call in session.calls], ["GET", "GET"])
        first, second = session.calls
        self.assertTrue(first[1].endswith("/api/upload/token"))
        self.assertTrue(second[1].endswith("/api/upload/token/exists"))
        for _, _, options in session.calls:
            self.assertEqual(options["headers"]["Authorization"], "Bearer synthetic-secret-token")
            self.assertIs(options["verify"], True)
            self.assertIs(options["allow_redirects"], False)
            self.assertLessEqual(options["timeout"], 10)
        self.assertEqual(set(second[2]["params"]), {"video_id"})
        self.assertEqual(self.database.read_bytes(), before_db)
        self.assertEqual(self.video.read_bytes(), before_media)
        self.assertEqual(len(session.responses), 0)

    def test_reported_absence_is_not_upload_authorization(self):
        session = FakeSession([FakeResponse(200, self.caps_body()), FakeResponse(200, {"exists": False})])
        result = self.run_probe(session)
        self.assertEqual(result.outcome, "reported_absent_at_check_time")
        self.assertFalse(result.exact_content_verified)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual([call[0] for call in session.calls], ["GET", "GET"])

    def test_capability_failures_stop_before_local_candidate_and_second_get(self):
        cases = [
            FakeResponse(401, {}), FakeResponse(403, {}), FakeResponse(404, {}),
            FakeResponse(500, {}), FakeResponse(302, {}, headers={"Location": "https://evil.test"}),
            FakeResponse(200, {}, json_error=True), FakeResponse(200, {"bad": "schema"}),
            requests.Timeout("must not escape"), requests.ConnectionError("private URL"),
        ]
        for first in cases:
            with self.subTest(response=type(first).__name__, status=getattr(first, "status_code", None)):
                session = FakeSession([first])
                with patch("cli.core.fireshare_probe._one_verified_video") as select_video:
                    result = self.run_probe(session)
                    select_video.assert_not_called()
                self.assertEqual(result.outcome, "indeterminate")
                self.assertEqual(result.stage, "capabilities")
                self.assertEqual(result.lookup_state, "not_run")
                self.assertEqual(len(session.calls), 1)
                self.assertEqual(result.privacy, "unverified")

    def test_existence_errors_are_indeterminate_and_stop_after_two_gets(self):
        failures = [
            FakeResponse(401, {}), FakeResponse(403, {}), FakeResponse(404, {}),
            FakeResponse(500, {}), FakeResponse(200, {}, json_error=True),
            FakeResponse(200, {"exists": "yes"}), requests.Timeout("private detail"),
            requests.ConnectionError("private endpoint"),
        ]
        for final_response in failures:
            with self.subTest(response=type(final_response).__name__,
                              status=getattr(final_response, "status_code", None)):
                session = FakeSession([FakeResponse(200, self.caps_body()), final_response])
                result = self.run_probe(session)
                self.assertEqual(result.outcome, "indeterminate")
                self.assertEqual(result.stage, "existence_check")
                self.assertEqual(result.lookup_state, "indeterminate")
                self.assertEqual(len(session.calls), 2)
                self.assertTrue(all(call[0] == "GET" for call in session.calls))

    def test_only_one_eligible_video_is_selected_and_image_is_ignored(self):
        # Deterministic ordering puts cover.png first; suffix/type filtering must choose clip.mp4.
        session = FakeSession([FakeResponse(200, self.caps_body()), FakeResponse(200, {"exists": False})])
        result = self.run_probe(session)
        self.assertTrue(result.local_candidate_ready)
        params = session.calls[1][2]["params"]
        self.assertEqual(set(params), {"video_id"})
        expected = derive_fireshare_id_candidate(io.BytesIO(self.video_bytes)).fireshare_id
        self.assertEqual(params["video_id"], expected)

    def test_review_required_occurrence_is_not_selected(self):
        import sqlite3
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "UPDATE occurrences SET review_required=1 WHERE volume_id=? AND relative_path=?",
                (self.volume_id, "clip.mp4"),
            )
        session = FakeSession([FakeResponse(200, self.caps_body())])
        with self.assertRaises(FireshareProbeError) as caught:
            self.run_probe(session)
        self.assertEqual(caught.exception.stage, "local_selection")
        self.assertEqual(caught.exception.error_code, "no_eligible_video")
        self.assertEqual(len(session.calls), 1)

    def test_actual_candidate_read_is_bounded_to_16_mib(self):
        bigbase = self.base / "large-fixture"
        root = bigbase / "synthetic-mount" / "source"
        root.mkdir(parents=True)
        database = bigbase / "state" / "inventory.sqlite3"
        database.parent.mkdir()
        volume_id = "large-fixture-volume"
        identity = VolumeIdentity("fixture-provider", "large-fixture-id", str(root.parent))
        media = root / "large.mp4"
        media.write_bytes(b"X" * (PREFIX_LIMIT + 7))
        resolver = lambda _root: identity
        scan_source(root, volume_id=volume_id, policy=ImportPolicy.HISTORIC,
                    database_path=database, identity_resolver=resolver)
        verify_content(volume_id, "large.mp4", database_path=database, identity_resolver=resolver)
        requested = []
        returned = []

        class Recorder:
            def __init__(self, stream):
                self.stream = stream
            def read(self, size):
                requested.append(size)
                data = self.stream.read(size)
                returned.append(len(data))
                return data
            def fileno(self):
                return self.stream.fileno()

        def recording_candidate(stream, **kwargs):
            return derive_fireshare_id_candidate(Recorder(stream), **kwargs)

        session = FakeSession([FakeResponse(200, self.caps_body()), FakeResponse(200, {"exists": False})])
        with patch.object(candidate_module, "derive_fireshare_id_candidate", side_effect=recording_candidate):
            result = probe_one_verified_video(
                endpoint="https://fireshare.example.test", access_token="synthetic-secret-token",
                volume_id=volume_id, database_path=database, session=session,
                identity_resolver=resolver,
            )
        self.assertTrue(result.local_candidate_ready)
        self.assertEqual(sum(returned), PREFIX_LIMIT)
        self.assertLessEqual(sum(requested), PREFIX_LIMIT)
        self.assertLessEqual(max(requested), PREFIX_LIMIT)

    def test_explicit_flag_is_required_and_help_is_offline(self):
        from cli import clipper
        with patch.object(clipper.requests, "Session", side_effect=AssertionError("network client created")):
            with patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    clipper.main(["r1", "remote-probe", "--help"])
            self.assertEqual(caught.exception.code, 0)
            with patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    clipper.main([
                        "r1", "remote-probe", "--volume-id", "fixture", "--database", str(self.database),
                        "--endpoint", "https://fireshare.example.test", "--max-items", "1",
                        "--max-local-bytes", str(PREFIX_LIMIT),
                    ])
            self.assertEqual(caught.exception.code, 2)
            with patch("sys.stderr", io.StringIO()), patch("getpass.getpass", side_effect=AssertionError("prompted")):
                with self.assertRaises(SystemExit) as caught:
                    clipper.main([
                        "r1", "remote-probe", "--live-read-only", "--volume-id", "fixture",
                        "--database", str(self.database), "--endpoint", "https://fireshare.example.test",
                        "--max-items", "1", "--max-local-bytes", str(PREFIX_LIMIT),
                        "--candidate-position", "7",
                    ])
            self.assertEqual(caught.exception.code, 2)

    def test_no_second_get_after_local_selection_or_candidate_error(self):
        session = FakeSession([FakeResponse(200, self.caps_body())])
        with patch("cli.core.fireshare_probe.candidate_for_verified_occurrence",
                   side_effect=Exception("private path secret")):
            with self.assertRaises(FireshareProbeError) as caught:
                self.run_probe(session)
        self.assertEqual(caught.exception.stage, "local_candidate")
        self.assertEqual(caught.exception.error_code, "candidate_unavailable")
        self.assertEqual(len(session.calls), 1)
        self.assertNotIn(str(self.root), str(caught.exception))

    def test_args_fail_before_network_or_candidate_read(self):
        for kwargs, code in [
            ({"endpoint": "http://bad.test"}, "invalid_endpoint"),
            ({"endpoint": "https://x.test/path"}, "invalid_endpoint"),
            ({"endpoint": "https://user:pw@x.test"}, "invalid_endpoint"),
            ({"endpoint": "https://x.test", "max_items": 2}, "max_items_must_be_one"),
            ({"endpoint": "https://x.test", "max_local_bytes": PREFIX_LIMIT + 1},
             "local_byte_limit_must_be_16_mib"),
            ({"endpoint": "https://x.test", "timeout_seconds": 10.01}, "timeout_out_of_range"),
        ]:
            with self.subTest(code=code):
                args = {"max_items": 1, "max_local_bytes": PREFIX_LIMIT, "timeout_seconds": 10}
                args.update(kwargs)
                with self.assertRaises(FireshareProbeError) as caught:
                    validate_probe_arguments(**args)
                self.assertEqual(caught.exception.error_code, code)

    def test_missing_database_cli_fails_before_prompt_or_network(self):
        from cli import clipper
        missing = self.base / "missing.sqlite3"
        output = io.StringIO()
        with patch.object(clipper.sys.stdin, "isatty", return_value=True), \
             patch.object(clipper.getpass, "getpass", side_effect=AssertionError("prompt must not run")), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network client created")), \
             patch("sys.stdout", output):
            code = clipper.main([
                "r1", "remote-probe", "--live-read-only", "--volume-id", self.volume_id,
                "--database", str(missing), "--endpoint", "https://fireshare.example.test",
                "--max-items", "1", "--max-local-bytes", str(PREFIX_LIMIT),
            ])
        self.assertEqual(code, 2)
        self.assertFalse(missing.exists())
        self.assertEqual(json.loads(output.getvalue())["error_code"], "inventory_unavailable")

    def test_no_tty_cli_fails_before_constructing_session(self):
        from cli import clipper

        with patch.object(clipper.sys.stdin, "isatty", return_value=False), \
             patch.object(clipper.getpass, "getpass", side_effect=AssertionError("prompt must not run")), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network client created")):
            output = io.StringIO()
            with patch("sys.stdout", output):
                code = clipper.main([
                    "r1", "remote-probe", "--live-read-only", "--volume-id", self.volume_id,
                    "--database", str(self.database), "--endpoint", "https://fireshare.example.test",
                    "--max-items", "1", "--max-local-bytes", str(PREFIX_LIMIT),
                ])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output.getvalue())["error_code"], "tty_required")

    def test_invalid_endpoint_fails_before_token_prompt_or_network(self):
        from cli import clipper
        output = io.StringIO()
        with patch.object(clipper.sys.stdin, "isatty", return_value=True), \
             patch.object(clipper.getpass, "getpass", side_effect=AssertionError("prompt must not run")), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network client created")), \
             patch("sys.stdout", output):
            code = clipper.main([
                "r1", "remote-probe", "--live-read-only", "--volume-id", self.volume_id,
                "--database", str(self.database), "--endpoint", "http://fireshare.example.test",
                "--max-items", "1", "--max-local-bytes", str(PREFIX_LIMIT),
            ])
        self.assertEqual(code, 2)
        result = json.loads(output.getvalue())
        self.assertEqual(result["error_code"], "invalid_endpoint")
        self.assertNotIn("fireshare.example.test", output.getvalue())

    def test_cli_result_does_not_emit_token_endpoint_identity_path_or_candidate_id(self):
        from cli import clipper

        session = FakeSession([FakeResponse(200, self.caps_body()), FakeResponse(200, {"exists": True})])
        token = "synthetic-secret-token"
        output = io.StringIO()
        with patch.object(clipper.sys.stdin, "isatty", return_value=True), \
             patch.object(clipper.getpass, "getpass", return_value=token), \
             patch.object(clipper.requests, "Session", return_value=session), \
             patch.object(clipper, "resolve_volume_identity", side_effect=self.resolver), \
             patch("sys.stdout", output):
            code = clipper.main([
                "r1", "remote-probe", "--live-read-only", "--volume-id", self.volume_id,
                "--database", str(self.database), "--endpoint", "https://fireshare.example.test",
                "--max-items", "1", "--max-local-bytes", str(PREFIX_LIMIT),
            ])
        self.assertEqual(code, 0)
        rendered = output.getvalue()
        result = json.loads(rendered)
        prefix_id = derive_fireshare_id_candidate(io.BytesIO(self.video_bytes)).fireshare_id
        forbidden = [token, self.volume_id, str(self.root), str(self.database),
                     str(self.identity.persistent_id), hashlib.sha256(self.video_bytes).hexdigest(),
                     prefix_id, "fireshare.example.test"]
        self.assertTrue(all(item not in rendered for item in forbidden))
        self.assertEqual(result["privacy"], "unverified")
        self.assertFalse(result["exact_content_verified"])
        self.assertFalse(result["upload_authorized"])

    def test_missing_database_is_not_created_or_reported_with_path(self):
        missing = self.base / "does-not-exist.sqlite3"
        session = FakeSession([FakeResponse(200, self.caps_body())])
        with self.assertRaises(FireshareProbeError):
            probe_one_verified_video(
                endpoint="https://fireshare.example.test", access_token="token",
                volume_id=self.volume_id, database_path=missing, session=session,
                identity_resolver=self.resolver,
            )
        self.assertFalse(missing.exists())
        self.assertEqual(len(session.calls), 1)


if __name__ == "__main__":
    unittest.main()
