"""Offline synthetic tests for deriving candidates from eligible inventory rows."""
from __future__ import annotations

import hashlib
import io
import os
import requests
import socket
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cli.core.fireshare_candidate import (
    LocalFireshareCandidateError,
    candidate_for_verified_occurrence,
)
from cli.core.fireshare_identity import PREFIX_LIMIT, derive_fireshare_id_candidate
from cli.core.fireshare_upload import _hashes
from cli.core.inventory import ImportPolicy, scan_source, verify_content
from cli.core.volume_identity import VolumeIdentity


class CountingReader:
    def __init__(self, stream):
        self.stream = stream
        self.bytes_read = 0
        self.requests = []

    def read(self, size):
        self.requests.append(size)
        block = self.stream.read(size)
        self.bytes_read += len(block)
        return block

    def fileno(self):
        return self.stream.fileno()


class FireshareInventoryCandidateTests(unittest.TestCase):
    def setUp(self):
        self.file_data = b"synthetic fixture media"
        self._initialize_fixture(ImportPolicy.HISTORIC)

    def _initialize_fixture(self, policy):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "synthetic-mounted-volume" / "source"
        self.root.mkdir(parents=True)
        self.database = self.base / "private-state" / "inventory.sqlite3"
        self.database.parent.mkdir()
        self.volume_id = "synthetic-volume-id"
        self.identity = VolumeIdentity(
            "fixture-provider", "a49b3c59-51a6-44a0-b460-89f151cb1465", str(self.root.parent)
        )
        (self.root / "sample.mp4").write_bytes(self.file_data)
        self._register(policy)

    def _reset_fixture(self, policy=ImportPolicy.HISTORIC):
        self.temp.cleanup()
        self._initialize_fixture(policy)

    def tearDown(self):
        self.temp.cleanup()

    def resolver(self, _root):
        return self.identity

    def _register(self, policy=ImportPolicy.HISTORIC):
        scan_source(
            self.root, volume_id=self.volume_id, policy=policy,
            database_path=self.database, identity_resolver=self.resolver,
        )
        if policy is ImportPolicy.HISTORIC:
            verify_content(
                self.volume_id, "sample.mp4", database_path=self.database,
                identity_resolver=self.resolver,
            )

    def candidate(self, relative_path="sample.mp4", database_path=None, resolver=None):
        return candidate_for_verified_occurrence(
            volume_id=self.volume_id, relative_path=relative_path,
            database_path=self.database if database_path is None else database_path,
            identity_resolver=self.resolver if resolver is None else resolver,
        )

    def assert_safe_error(self, callback, code):
        with self.assertRaises(LocalFireshareCandidateError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)
        message = str(caught.exception)
        for private in (str(self.root), str(self.database), self.volume_id, "sample.mp4",
                       hashlib.sha256(self.file_data).hexdigest(), self.identity.persistent_id):
            self.assertNotIn(private, message)

    def test_tiny_verified_historic_occurrence_returns_candidate_without_mutation(self):
        before_db = self.database.read_bytes()
        before_file = (self.root / "sample.mp4").read_bytes()
        with patch("socket.socket.connect", side_effect=AssertionError("network forbidden")), \
             patch.object(requests.sessions.Session, "request", side_effect=AssertionError("HTTP forbidden")):
            candidate = self.candidate()
        expected = _hashes(io.BytesIO(self.file_data))[1]
        self.assertEqual(candidate.fireshare_id, expected)
        self.assertEqual(candidate.bytes_consumed, len(self.file_data))
        self.assertEqual(candidate.state, "candidate_only")
        self.assertFalse(candidate.exact_content_verified)
        self.assertEqual((self.root / "sample.mp4").read_bytes(), before_file)
        self.assertEqual(self.database.read_bytes(), before_db)

    def test_large_file_reads_exactly_first_16_mib_and_matches_uploader(self):
        data = b"large synthetic bytes" * ((PREFIX_LIMIT // 21) + 2)
        data = data[:PREFIX_LIMIT + 123]
        path = self.root / "large.mp4"
        path.write_bytes(data)
        scan_source(self.root, volume_id=self.volume_id, database_path=self.database,
                    identity_resolver=self.resolver)
        verify_content(self.volume_id, "large.mp4", database_path=self.database,
                       identity_resolver=self.resolver)
        before_db = self.database.read_bytes()
        before_file_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        real_candidate = derive_fireshare_id_candidate
        measured = {}

        def measured_candidate(stream):
            reader = CountingReader(stream)
            result = real_candidate(reader)
            measured["reader"] = reader
            return result

        with patch("cli.core.fireshare_candidate.derive_fireshare_id_candidate",
                   side_effect=measured_candidate):
            candidate = self.candidate("large.mp4")
        self.assertEqual(candidate.bytes_consumed, PREFIX_LIMIT)
        self.assertEqual(measured["reader"].bytes_read, PREFIX_LIMIT)
        self.assertEqual(measured["reader"].requests, [8 * 1024 * 1024, 8 * 1024 * 1024])
        expected_remote = _hashes(io.BytesIO(data))[1]
        self.assertEqual(candidate.fireshare_id, expected_remote)
        self.assertFalse(candidate.exact_content_verified)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before_file_sha)
        self.assertEqual(self.database.read_bytes(), before_db)

    def test_unavailable_or_replaced_volume_fails_closed(self):
        self.assert_safe_error(
            lambda: self.candidate(resolver=lambda _root: (_ for _ in ()).throw(OSError("private"))),
            "source_identity_unavailable",
        )
        for other in (
            VolumeIdentity("fixture-provider", "different-persistent-id", str(self.root.parent)),
            VolumeIdentity("different-provider", self.identity.persistent_id, str(self.root.parent)),
        ):
            with self.subTest(provider=other.provider):
                self.assert_safe_error(
                    lambda other=other: self.candidate(resolver=lambda _root: other),
                    "source_identity_mismatch",
                )

    def test_identity_mismatch_after_read_discards_candidate(self):
        calls = 0

        def changes_after_first_check(_root):
            nonlocal calls
            calls += 1
            return self.identity if calls == 1 else VolumeIdentity(
                "fixture-provider", "replacement-id", str(self.root.parent)
            )

        self.assert_safe_error(lambda: self.candidate(resolver=changes_after_first_check),
                               "source_identity_mismatch")
        self.assertGreaterEqual(calls, 2)

    def test_unverified_review_baseline_and_missing_identity_are_ineligible(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE occurrences SET verification_state='unverified',content_sha256=NULL")
            db.commit()
        self.assert_safe_error(lambda: self.candidate(), "occurrence_not_eligible")

        # Rebuild the private fixture state, then mark the verified row for review.
        self._reset_fixture()
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE occurrences SET review_required=1")
            db.commit()
        self.assert_safe_error(lambda: self.candidate(), "occurrence_not_eligible")

        self._reset_fixture()
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE sources SET identity_provider=NULL,persistent_volume_id=NULL")
            db.commit()
        self.assert_safe_error(lambda: self.candidate(), "source_identity_unverified")

    def test_missing_canonical_content_row_is_rejected(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE occurrences SET content_sha256=?", ("f" * 64,))
            db.commit()
        self.assert_safe_error(lambda: self.candidate(), "inventory_content_mismatch")

    def test_baseline_and_unregistered_occurrences_are_rejected(self):
        self._reset_fixture(ImportPolicy.BASELINE)
        self.assert_safe_error(lambda: self.candidate(), "occurrence_not_eligible")
        self.assert_safe_error(lambda: self.candidate("not-registered.mp4"), "occurrence_not_registered")

    def test_invalid_paths_and_database_overlap_are_rejected(self):
        for value in ("", "/absolute.mp4", "../escape.mp4", "folder/../escape.mp4", "a//b", "a\\b"):
            with self.subTest(path=value):
                self.assert_safe_error(lambda value=value: self.candidate(value), "invalid_relative_path")
        embedded_db = self.root / "inside.sqlite3"
        embedded_db.write_bytes(self.database.read_bytes())
        self.assert_safe_error(lambda: self.candidate(database_path=embedded_db),
                               "inventory_overlaps_source")

    def test_mtime_change_and_same_path_source_replacement_are_rejected(self):
        path = self.root / "sample.mp4"
        details = path.stat()
        os.utime(path, ns=(details.st_atime_ns, details.st_mtime_ns + 10_000_000_000))
        self.assert_safe_error(lambda: self.candidate(), "source_file_changed")

        self._reset_fixture()
        original = self.root
        moved = original.with_name("old-source-object")
        original.rename(moved)
        original.mkdir()
        (original / "sample.mp4").write_bytes(self.file_data)
        self.assert_safe_error(lambda: self.candidate(), "source_file_changed")

    def test_file_fingerprint_changes_and_symlink_are_rejected(self):
        path = self.root / "sample.mp4"
        path.write_bytes(b"changed bytes with a different size")
        self.assert_safe_error(lambda: self.candidate(), "source_file_changed")

        self._reset_fixture()
        target = self.root / "target.mp4"
        target.write_bytes(b"another synthetic target")
        path = self.root / "sample.mp4"
        path.unlink()
        path.symlink_to(target)
        self.assert_safe_error(lambda: self.candidate(), "source_file_unavailable")

    def test_missing_database_is_not_created_and_no_http_is_used(self):
        missing = self.base / "missing-private" / "not-created.sqlite3"
        with patch("socket.socket.connect", side_effect=AssertionError("network forbidden")), \
             patch.object(requests.sessions.Session, "request", side_effect=AssertionError("HTTP forbidden")):
            self.assert_safe_error(
                lambda: self.candidate(database_path=missing), "inventory_unavailable"
            )
        self.assertFalse(missing.exists())

        malformed = self.base / "malformed.sqlite3"
        malformed.write_bytes(b"not an inventory database")
        before = malformed.read_bytes()
        self.assert_safe_error(
            lambda: self.candidate(database_path=malformed), "inventory_unavailable"
        )
        self.assertEqual(malformed.read_bytes(), before)

    def test_device_id_change_fails_without_rebasing_inventory(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE sources SET device_id=device_id+1")
            db.commit()
        self.assert_safe_error(lambda: self.candidate(), "source_device_changed")


if __name__ == "__main__":
    unittest.main()
