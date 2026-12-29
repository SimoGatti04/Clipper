"""Synthetic-only tests for the bounded unique-content Fireshare probe."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.fireshare_probe import (
    FireshareProbeError,
    probe_one_unique_verified_video,
    validate_probe_arguments,
)
from cli.core.inventory import ImportPolicy, scan_source, select_local_deduplicated_video_candidate, verify_content
from cli.core.volume_identity import VolumeIdentity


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
        self.active = 0
        self.max_active = 0

    def get(self, url, **kwargs):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.calls.append(("GET", url, kwargs))
        try:
            return self.responses.pop(0)
        finally:
            self.active -= 1

    def close(self):
        pass

    def __getattr__(self, name):
        if name.lower() in {"post", "put", "patch", "delete", "head", "options"}:
            raise AssertionError("non-GET request attempted")
        raise AttributeError(name)


class FireshareUniqueProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.database = self.base / "inventory.sqlite3"
        self.roots = {}
        self.files = {}
        self._add_source("a-volume", "a", ImportPolicy.HISTORIC, {
            "alpha.mp4": b"same-content-alpha",
            "bravo.mkv": b"distinct-content-bravo",
            "cover.png": b"same-content-alpha",
            "review.mp4": b"review-only",
            "unverified.mp4": b"unverified-only",
        }, verify=("alpha.mp4", "bravo.mkv", "cover.png", "review.mp4"))
        self._add_source("b-volume", "b", ImportPolicy.HISTORIC, {
            "alpha-copy.mp4": b"same-content-alpha",
            "delta.mp4": b"distinct-content-delta",
        }, verify=("alpha-copy.mp4", "delta.mp4"))
        self._add_source("baseline-volume", "baseline", ImportPolicy.BASELINE, {
            "baseline.mp4": b"baseline-only",
        }, verify=("baseline.mp4",))
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE occurrences SET review_required=1 WHERE volume_id=? AND relative_path=?",
                       ("a-volume", "review.mp4"))
        self.identity_by_root = {
            root.resolve(): VolumeIdentity("fixture-provider", volume, str(root.parent))
            for volume, root in self.roots.items()
        }

    def tearDown(self):
        self.temp.cleanup()

    def _resolver(self, root):
        return self.identity_by_root[Path(root).resolve()]

    def _add_source(self, volume, label, policy, contents, verify=()):
        root = self.base / label / "source"
        root.mkdir(parents=True)
        self.roots[volume] = root
        for name, data in contents.items():
            path = root / name
            path.write_bytes(data)
            self.files[(volume, name)] = path
        resolver = lambda _root, vol=volume: VolumeIdentity("fixture-provider", vol, str(root.parent))
        scan_source(root, volume_id=volume, policy=policy, database_path=self.database,
                    identity_resolver=resolver)
        for name in verify:
            verify_content(volume, name, database_path=self.database, identity_resolver=resolver)

    @staticmethod
    def _capabilities(types=("mp4", "mkv")):
        return {"images_enabled": False, "default_folder": "uploads",
                "supported_video_types": list(types), "supported_image_types": []}

    def _session(self, *, types=("mp4", "mkv"), exists=False):
        return FakeSession([
            FakeResponse(200, self._capabilities(types)),
            FakeResponse(200, {"exists": exists, "video_id": "a" * 32}),
        ])

    def test_selector_is_distinct_sha_groups_and_filters_before_grouping(self):
        selected = [select_local_deduplicated_video_candidate(
            database_path=self.database, supported_video_types=("mp4", "mkv"), candidate_position=i,
        ) for i in range(1, 5)]
        self.assertEqual(len({item.content_sha256 for item in selected[:3]}), 3)
        self.assertIsNone(selected[3])
        alpha = next(item for item in selected[:3]
                     if item.content_sha256 == hashlib.sha256(b"same-content-alpha").hexdigest())
        self.assertEqual(alpha.volume_id, "a-volume")
        self.assertEqual(alpha.relative_path, "alpha.mp4")
        self.assertNotIn("cover.png", [item.relative_path for item in selected[:3]])
        self.assertNotIn("review.mp4", [item.relative_path for item in selected[:3]])
        self.assertNotIn("unverified.mp4", [item.relative_path for item in selected[:3]])
        self.assertNotIn("baseline.mp4", [item.relative_path for item in selected[:3]])

    def test_positions_probe_distinct_groups_with_two_serial_gets_and_no_mutation(self):
        db_before = self.database.read_bytes()
        files_before = {key: path.read_bytes() for key, path in self.files.items()}
        ids = []
        for position in (1, 2, 3):
            session = self._session(exists=(position == 2))
            result = probe_one_unique_verified_video(
                endpoint="https://fireshare.example.test", access_token="fixture-secret",
                database_path=self.database, session=session, identity_resolver=self._resolver,
                candidate_position=position,
            )
            self.assertTrue(result.local_candidate_ready)
            self.assertFalse(result.exact_content_verified)
            self.assertEqual(result.privacy, "unverified")
            self.assertEqual(len(session.calls), 2)
            self.assertEqual(session.max_active, 1)
            self.assertTrue(all(method == "GET" for method, *_ in session.calls))
            ids.append(session.calls[1][2]["params"]["video_id"])
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(self.database.read_bytes(), db_before)
        self.assertEqual({key: path.read_bytes() for key, path in self.files.items()}, files_before)

    def test_capability_filter_and_candidate_failure_stop_before_exists_get(self):
        session = self._session(types=("png",))
        result = probe_one_unique_verified_video(
            endpoint="https://fireshare.example.test", access_token="fixture-secret",
            database_path=self.database, session=session, identity_resolver=self._resolver,
        )
        self.assertEqual(result.outcome, "indeterminate")
        self.assertEqual(result.error_code, "no_supported_video_types")
        self.assertEqual(len(session.calls), 1)

        session = self._session()
        with patch("cli.core.fireshare_probe.candidate_for_verified_occurrence",
                   side_effect=RuntimeError("private path and secret")):
            with self.assertRaises(FireshareProbeError) as caught:
                probe_one_unique_verified_video(
                    endpoint="https://fireshare.example.test", access_token="fixture-secret",
                    database_path=self.database, session=session, identity_resolver=self._resolver,
                )
        self.assertEqual(caught.exception.error_code, "candidate_unavailable")
        self.assertEqual(len(session.calls), 1)

    def test_invalid_position_rejected_before_session_or_local_selection(self):
        with self.assertRaises(FireshareProbeError):
            validate_probe_arguments(endpoint="https://fireshare.example.test", candidate_position=7)
        session = FakeSession([])
        with self.assertRaises(FireshareProbeError):
            probe_one_unique_verified_video(
                endpoint="https://fireshare.example.test", access_token="fixture-secret",
                database_path=self.database, session=session, identity_resolver=self._resolver,
                candidate_position=7,
            )
        self.assertEqual(session.calls, [])

    def test_cli_success_is_sanitized_and_uses_only_two_gets(self):
        class Tty:
            def isatty(self):
                return True
        session = self._session(exists=True)
        output = io.StringIO()
        with patch("sys.stdin", Tty()), patch("sys.stdout", output), \
             patch("getpass.getpass", return_value="hidden-fixture-token"), \
             patch.object(clipper, "resolve_volume_identity", side_effect=self._resolver), \
             patch.object(clipper.requests, "Session", return_value=session):
            status = clipper.main([
                "r1", "remote-unique-probe", "--live-read-only", "--database", str(self.database),
                "--endpoint", "https://fireshare.example.test", "--max-items", "1",
                "--max-local-bytes", str(16 * 1024 * 1024), "--candidate-position", "2",
            ])
        self.assertEqual(status, 0, output.getvalue())
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["result"], "remote_exists_candidate")
        self.assertFalse(payload["exact_content_verified"])
        self.assertFalse(payload["upload_authorized"])
        self.assertEqual(payload["privacy"], "unverified")
        self.assertEqual(len(session.calls), 2)
        text = output.getvalue()
        for value in (str(self.database), "a-volume", "alpha.mp4", "hidden-fixture-token", "https://fireshare"):
            self.assertNotIn(value, text)

    def test_cli_requires_tty_and_never_prints_private_candidate_data(self):
        class NonTty:
            def isatty(self):
                return False
        output = io.StringIO()
        with patch("sys.stdin", NonTty()), patch("sys.stdout", output), \
             patch("getpass.getpass", side_effect=AssertionError("prompt called")), \
             patch.object(clipper.requests, "Session", side_effect=AssertionError("network called")):
            status = clipper.main([
                "r1", "remote-unique-probe", "--live-read-only", "--database", str(self.database),
                "--endpoint", "https://fireshare.example.test", "--max-items", "1",
                "--max-local-bytes", str(16 * 1024 * 1024), "--candidate-position", "1",
            ])
        self.assertEqual(status, 2)
        rendered = output.getvalue()
        for value in (str(self.database), "a-volume", "alpha.mp4", "fixture-secret"):
            self.assertNotIn(value, rendered)
        self.assertEqual(json.loads(rendered)["error_code"], "tty_required")


if __name__ == "__main__":
    unittest.main()
