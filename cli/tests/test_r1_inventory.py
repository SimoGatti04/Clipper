"""Safe synthetic tests for the first R1 source-inventory slice."""
import hashlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cli.core.inventory import (
    DatabaseError,
    ImportPolicy,
    InventoryScanError,
    SourcePolicyError,
    SourceChangedError,
    SourceUnavailableError,
    SourceIdentityMismatchError,
    _Snapshot,
    read_local_deduplicated_plan_summary,
    scan_source,
    select_local_deduplicated_candidates,
    verify_content,
)
from cli.core.volume_identity import VolumeIdentity


class TestR1Inventory(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.source = self.base / "source"
        self.source.mkdir()
        self.database = self.base / "state" / "inventory.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def rows(self):
        db = sqlite3.connect(self.database)
        try:
            return db.execute(
                "SELECT relative_path, disposition FROM occurrences ORDER BY relative_path"
            ).fetchall()
        finally:
            db.close()

    def test_baseline_is_durable_idempotent_and_skips_unsafe_entries(self):
        video = self.source / "clips" / "capture.mp4"
        image = self.source / "clips" / "capture.png"
        video.parent.mkdir()
        video.write_bytes(b"synthetic video")
        image.write_bytes(b"synthetic image")
        (self.source / ".hidden").mkdir()
        (self.source / ".hidden" / "private.mp4").write_bytes(b"hidden")
        (video.parent / "still.partial").write_bytes(b"incomplete")
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "not-a-source.mp4").write_bytes(b"outside")
        link = self.source / "escape"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            link = None

        before = {path: path.read_bytes() for path in (video, image, self.source / ".hidden" / "private.mp4",
                                                         video.parent / "still.partial", outside / "not-a-source.mp4")}
        first = scan_source(self.source, volume_id="fixture-volume-A", policy=ImportPolicy.BASELINE,
                            database_path=self.database)
        second = scan_source(self.source, volume_id="fixture-volume-A", database_path=self.database)

        self.assertTrue(first.initial)
        self.assertEqual(first.added, 2)
        self.assertEqual(first.discovered, 2)
        self.assertEqual({item.relative_path for item in first.entries}, {"clips/capture.mp4", "clips/capture.png"})
        self.assertTrue(all(item.disposition == "baseline" for item in first.entries))
        self.assertFalse(second.initial)
        self.assertEqual((second.added, second.unchanged, second.discovered), (0, 2, 2))
        self.assertEqual(self.rows(), [("clips/capture.mp4", "baseline"), ("clips/capture.png", "baseline")])
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        if link is not None:
            self.assertTrue(link.is_symlink())

    def test_failed_initial_scan_does_not_register_a_partial_baseline(self):
        (self.source / "clip.mp4").write_bytes(b"fixture")
        with patch("cli.core.inventory._walk", side_effect=InventoryScanError("simulated scan failure")):
            with self.assertRaises(InventoryScanError):
                scan_source(self.source, volume_id="fixture-volume-incomplete", policy=ImportPolicy.BASELINE,
                            database_path=self.database)
        self.assertFalse(self.database.exists())

    def test_volume_id_is_explicit_and_not_inferred_from_root(self):
        with self.assertRaises(ValueError):
            scan_source(self.source, volume_id=str(self.source), policy=ImportPolicy.BASELINE,
                        database_path=self.database)

    def test_historic_policy_is_persisted_and_new_files_are_pending(self):
        (self.source / "old.mp4").write_bytes(b"old fixture")
        first = scan_source(self.source, volume_id="fixture-volume-B", policy=ImportPolicy.HISTORIC,
                            database_path=self.database)
        self.assertEqual(first.entries[0].disposition, "pending_import")
        (self.source / "new.png").write_bytes(b"new fixture")
        second = scan_source(self.source, volume_id="fixture-volume-B", database_path=self.database)
        self.assertEqual(second.added, 1)
        self.assertEqual({item.relative_path: item.disposition for item in second.entries},
                         {"old.mp4": "pending_import", "new.png": "pending_import"})
        with self.assertRaises(SourcePolicyError):
            scan_source(self.source, volume_id="fixture-volume-B", policy=ImportPolicy.BASELINE,
                        database_path=self.database)

    def test_missing_source_and_incomplete_scan_preserve_committed_inventory(self):
        clip = self.source / "keep.mp4"
        clip.write_bytes(b"keep")
        scan_source(self.source, volume_id="fixture-volume-C", policy=ImportPolicy.BASELINE,
                    database_path=self.database)
        committed = self.rows()

        missing = self.base / "not-mounted"
        with self.assertRaises(SourceUnavailableError):
            scan_source(missing, volume_id="fixture-volume-C", database_path=self.database)
        self.assertEqual(self.rows(), committed)

        with patch("cli.core.inventory._walk", side_effect=InventoryScanError("simulated permission failure")):
            with self.assertRaises(InventoryScanError):
                scan_source(self.source, volume_id="fixture-volume-C", database_path=self.database)
        self.assertEqual(self.rows(), committed)

    def test_verify_content_reads_at_most_inventory_size_and_rejects_concurrent_growth(self):
        clip = self.source / "growing.mp4"
        original = b"0123456789"
        clip.write_bytes(original)
        scan_source(self.source, volume_id="bounded-grow", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        real_fdopen = os.fdopen
        counters = {"bytes": 0, "reads": 0}

        class GrowingStream:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def fileno(self):
                return self.stream.fileno()

            def read(self, size):
                block = self.stream.read(size)
                counters["bytes"] += len(block)
                counters["reads"] += 1
                if counters["reads"] == 1:
                    with clip.open("ab") as changed:
                        changed.write(b"extra bytes beyond budget")
                return block

        with patch("cli.core.inventory.os.fdopen", side_effect=lambda fd, mode: GrowingStream(real_fdopen(fd, mode))):
            with self.assertRaises(SourceChangedError):
                verify_content("bounded-grow", "growing.mp4", database_path=self.database, chunk_size=4)
        self.assertLessEqual(counters["bytes"], len(original))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertIsNone(db.execute("SELECT content_sha256 FROM occurrences WHERE relative_path='growing.mp4'").fetchone()[0])

    def test_verify_content_rejects_concurrent_shrink_without_persisting_hash(self):
        clip = self.source / "shrinking.mp4"
        original = b"0123456789"
        clip.write_bytes(original)
        scan_source(self.source, volume_id="bounded-shrink", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        real_fdopen = os.fdopen
        counters = {"bytes": 0, "reads": 0}

        class ShrinkingStream:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def fileno(self):
                return self.stream.fileno()

            def read(self, size):
                block = self.stream.read(size)
                counters["bytes"] += len(block)
                counters["reads"] += 1
                if counters["reads"] == 1:
                    with clip.open("r+b") as changed:
                        changed.truncate(2)
                return block

        with patch("cli.core.inventory.os.fdopen", side_effect=lambda fd, mode: ShrinkingStream(real_fdopen(fd, mode))):
            with self.assertRaises(SourceChangedError):
                verify_content("bounded-shrink", "shrinking.mp4", database_path=self.database, chunk_size=4)
        self.assertLessEqual(counters["bytes"], len(original))
        with closing(sqlite3.connect(self.database)) as db:
            self.assertIsNone(db.execute("SELECT content_sha256 FROM occurrences WHERE relative_path='shrinking.mp4'").fetchone()[0])

    def test_verify_content_hashes_normal_file_exactly(self):
        clip = self.source / "normal.mp4"
        data = b"stable synthetic media bytes"
        clip.write_bytes(data)
        scan_source(self.source, volume_id="bounded-normal", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        result = verify_content("bounded-normal", "normal.mp4", database_path=self.database, chunk_size=3)
        self.assertEqual(result.sha256, hashlib.sha256(data).hexdigest())

    def test_same_persistent_volume_rebases_device_only_and_preserves_verified_content(self):
        clip = self.source / "clip.mp4"
        clip.write_bytes(b"unchanged bytes")
        identity = VolumeIdentity("fixture", "volume-uuid-a", str(self.source))
        resolver = lambda _root: identity
        scan_source(self.source, volume_id="stable-volume", policy=ImportPolicy.HISTORIC,
                    database_path=self.database, identity_resolver=resolver)
        verified = verify_content("stable-volume", "clip.mp4", database_path=self.database,
                                  identity_resolver=resolver)
        with closing(sqlite3.connect(self.database)) as db:
            original = db.execute("SELECT size,mtime_ns,device_id,inode,content_sha256,verification_state,review_required "
                                  "FROM occurrences").fetchone()
        simulated = _Snapshot("clip.mp4", original[0], original[1], original[2] + 1000, original[3])
        with patch("cli.core.inventory._walk", return_value=([simulated], [])), \
             patch("cli.core.inventory._verify_snapshot"):
            result = scan_source(self.source, volume_id="stable-volume", database_path=self.database,
                                 identity_resolver=resolver)
        self.assertEqual((result.added, result.unchanged), (0, 1))
        with closing(sqlite3.connect(self.database)) as db:
            rebased = db.execute("SELECT size,mtime_ns,device_id,inode,content_sha256,verification_state,review_required "
                                 "FROM occurrences").fetchone()
            history_count = db.execute("SELECT count(*) FROM occurrence_history").fetchone()[0]
        self.assertEqual(rebased, (original[0], original[1], original[2] + 1000, original[3],
                                   verified.sha256, "verified", 0))
        self.assertEqual(history_count, 0)

        clip.write_bytes(b"changed bytes, different size")
        changed = scan_source(self.source, volume_id="stable-volume", database_path=self.database,
                              identity_resolver=resolver)
        self.assertTrue(changed.entries[0].review_required)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM occurrence_history").fetchone()[0], 1)
            before = db.execute("SELECT * FROM occurrences").fetchone()
            source_before = db.execute("SELECT * FROM sources").fetchone()
        other = VolumeIdentity("fixture", "different-volume-uuid", str(self.source))
        with self.assertRaises(SourceIdentityMismatchError):
            scan_source(self.source, volume_id="stable-volume", database_path=self.database,
                        identity_resolver=lambda _root: other)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT * FROM occurrences").fetchone(), before)
            self.assertEqual(db.execute("SELECT * FROM sources").fetchone(), source_before)

    def test_changed_path_preserves_verified_version_and_requires_review(self):
        clip = self.source / "clip.mp4"
        clip.write_bytes(b"version one")
        scan_source(self.source, volume_id="fixture-volume-D", policy=ImportPolicy.BASELINE,
                    database_path=self.database)
        old = verify_content("fixture-volume-D", "clip.mp4", database_path=self.database)
        self.assertEqual(old.sha256, hashlib.sha256(b"version one").hexdigest())

        clip.write_bytes(b"version two is longer")
        changed = scan_source(self.source, volume_id="fixture-volume-D", database_path=self.database)
        self.assertEqual(changed.added, 1)
        self.assertTrue(changed.entries[0].review_required)
        self.assertEqual(changed.entries[0].verification_state, "unverified")
        db = sqlite3.connect(self.database)
        try:
            history = db.execute("SELECT content_sha256, verification_state FROM occurrence_history").fetchone()
            current = db.execute("SELECT content_sha256, disposition, review_required FROM occurrences").fetchone()
        finally:
            db.close()
        self.assertEqual(history, (old.sha256, "verified"))
        self.assertEqual(current, (None, "pending_import", 1))

        new = verify_content("fixture-volume-D", "clip.mp4", database_path=self.database)
        self.assertNotEqual(new.sha256, old.sha256)
        self.assertTrue(new.review_required)
        rescan = scan_source(self.source, volume_id="fixture-volume-D", database_path=self.database)
        self.assertEqual((rescan.added, rescan.unchanged), (0, 1))
        self.assertTrue(rescan.entries[0].review_required)

    def test_full_hash_shares_exact_content_across_volumes_only(self):
        second_root = self.base / "second-source"
        second_root.mkdir()
        first_file = self.source / "same-name.mp4"
        second_file = second_root / "renamed.mp4"
        first_file.write_bytes(b"identical bytes")
        second_file.write_bytes(b"identical bytes")
        scan_source(self.source, volume_id="fixture-volume-E1", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        scan_source(second_root, volume_id="fixture-volume-E2", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        first_hash = verify_content("fixture-volume-E1", "same-name.mp4", database_path=self.database)
        second_hash = verify_content("fixture-volume-E2", "renamed.mp4", database_path=self.database)
        self.assertEqual(first_hash.sha256, second_hash.sha256)

        third_root = self.base / "third-source"
        third_root.mkdir()
        (third_root / "same-name.mp4").write_bytes(b"different bytes")
        scan_source(third_root, volume_id="fixture-volume-E3", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        third_hash = verify_content("fixture-volume-E3", "same-name.mp4", database_path=self.database)
        self.assertNotEqual(first_hash.sha256, third_hash.sha256)
        db = sqlite3.connect(self.database)
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM contents").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM occurrences WHERE content_sha256 = ?",
                                        (first_hash.sha256,)).fetchone()[0], 2)
        finally:
            db.close()

    def test_baseline_is_not_bulk_hashed_but_can_be_explicitly_verified(self):
        clip = self.source / "baseline.mp4"
        clip.write_bytes(b"do not hash automatically")
        result = scan_source(self.source, volume_id="fixture-volume-F", policy=ImportPolicy.BASELINE,
                             database_path=self.database)
        self.assertEqual(result.entries[0].disposition, "baseline")
        db = sqlite3.connect(self.database)
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM contents").fetchone()[0], 0)
        finally:
            db.close()
        verified = verify_content("fixture-volume-F", "baseline.mp4", database_path=self.database)
        self.assertFalse(verified.review_required)
        db = sqlite3.connect(self.database)
        try:
            self.assertEqual(db.execute("SELECT disposition, verification_state FROM occurrences").fetchone(),
                             ("baseline", "verified"))
        finally:
            db.close()

    def test_file_mutating_during_hash_is_not_marked_verified(self):
        clip = self.source / "changing.mp4"
        clip.write_bytes(b"a" * 4096)
        scan_source(self.source, volume_id="fixture-volume-G2", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        original_fdopen = os.fdopen
        mutated = False

        class MutatingStream:
            def __init__(self, stream):
                self.stream = stream
            def __enter__(self):
                self.stream.__enter__()
                return self
            def __exit__(self, *args):
                return self.stream.__exit__(*args)
            def fileno(self):
                return self.stream.fileno()
            def read(self, size=-1):
                nonlocal mutated
                block = self.stream.read(size)
                if block and not mutated:
                    mutated = True
                    clip.write_bytes(b"replacement")
                return block

        with patch("cli.core.inventory.os.fdopen", side_effect=lambda *a, **kw: MutatingStream(original_fdopen(*a, **kw))):
            with self.assertRaises(SourceChangedError):
                verify_content("fixture-volume-G2", "changing.mp4", database_path=self.database)
        db = sqlite3.connect(self.database)
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM contents").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT verification_state, content_sha256 FROM occurrences").fetchone(),
                             ("unverified", None))
        finally:
            db.close()

    def test_explicit_hash_finds_same_fingerprint_change_and_preserves_old_identity(self):
        clip = self.source / "same-fingerprint.mp4"
        clip.write_bytes(b"before")
        scan_source(self.source, volume_id="fixture-volume-G3", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        old = verify_content("fixture-volume-G3", "same-fingerprint.mp4", database_path=self.database)
        original_stat = clip.stat()
        clip.write_bytes(b"after!")
        os.utime(clip, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

        new = verify_content("fixture-volume-G3", "same-fingerprint.mp4", database_path=self.database)
        self.assertNotEqual(new.sha256, old.sha256)
        self.assertTrue(new.review_required)
        db = sqlite3.connect(self.database)
        try:
            self.assertEqual(db.execute("SELECT content_sha256 FROM occurrence_history").fetchone(),
                             (old.sha256,))
            self.assertEqual(db.execute("SELECT content_sha256, verification_state, review_required, disposition "
                                        "FROM occurrences").fetchone(),
                             (new.sha256, "verified", 1, "pending_import"))
        finally:
            db.close()

    def test_deduplicated_plan_selects_one_group_representative_read_only(self):
        baseline_root = self.base / "baseline-source"
        baseline_root.mkdir()
        (baseline_root / "baseline.mp4").write_bytes(b"baseline bytes")
        scan_source(baseline_root, volume_id="fixture-baseline", policy=ImportPolicy.BASELINE,
                    database_path=self.database)
        (baseline_root / "baseline-new.mp4").write_bytes(b"nonhistoric pending bytes")
        scan_source(baseline_root, volume_id="fixture-baseline", database_path=self.database)
        verify_content("fixture-baseline", "baseline-new.mp4", database_path=self.database)

        source_a = self.base / "source-a"
        source_a.mkdir()
        files_a = {
            "dup-b.mp4": b"same content",
            "dup-a.mp4": b"same content",
            "cross-a.mp4": b"cross-source content",
            "unique-a.mp4": b"unique a",
            "review.mp4": b"review content",
            "unverified.mp4": b"unverified content",
        }
        for name, payload in files_a.items():
            (source_a / name).write_bytes(payload)
        source_b = self.base / "source-b"
        source_b.mkdir()
        (source_b / "cross-b.mp4").write_bytes(b"cross-source content")
        (source_b / "unique-b.mp4").write_bytes(b"unique b")
        scan_source(source_a, volume_id="fixture-a", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        scan_source(source_b, volume_id="fixture-b", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        for name in ("dup-a.mp4", "dup-b.mp4", "cross-a.mp4", "unique-a.mp4", "review.mp4"):
            verify_content("fixture-a", name, database_path=self.database)
        verify_content("fixture-b", "cross-b.mp4", database_path=self.database)
        verify_content("fixture-b", "unique-b.mp4", database_path=self.database)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("UPDATE occurrences SET review_required=1 WHERE volume_id='fixture-a' "
                       "AND relative_path='review.mp4'")
            db.execute(
                "INSERT INTO occurrence_history(volume_id, relative_path, size, mtime_ns, device_id, inode, "
                "disposition, first_seen, content_sha256, verification_state, review_required, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("fixture-a", "0-history-first.mp4", 12, 1, 1, 1, "pending_import",
                 "2026-01-01T00:00:00+00:00", hashlib.sha256(b"same content").hexdigest(),
                 "verified", 0, "2026-01-02T00:00:00+00:00"),
            )
            db.commit()

        before = self.database.read_bytes()
        with patch("cli.core.inventory._root_path", side_effect=AssertionError("source opened")), \
             patch("socket.socket.connect", side_effect=AssertionError("network used")):
            summary = read_local_deduplicated_plan_summary(database_path=self.database)
            candidates = select_local_deduplicated_candidates(database_path=self.database)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(
            (summary.active_occurrences, summary.eligible_occurrences, summary.unique_content_groups,
             summary.redundant_local_occurrences, summary.duplicate_groups, summary.cross_source_groups),
            (10, 6, 4, 2, 2, 1),
        )
        self.assertEqual(
            (summary.excluded_review_required, summary.excluded_unverified,
             summary.excluded_baseline, summary.excluded_non_historic),
            (1, 1, 1, 1),
        )
        self.assertEqual(
            summary.active_occurrences,
            summary.eligible_occurrences + summary.excluded_review_required + summary.excluded_unverified
            + summary.excluded_baseline + summary.excluded_non_historic,
        )
        expected = {
            (hashlib.sha256(b"same content").hexdigest(), "fixture-a", "dup-a.mp4"),
            (hashlib.sha256(b"cross-source content").hexdigest(), "fixture-a", "cross-a.mp4"),
            (hashlib.sha256(b"unique a").hexdigest(), "fixture-a", "unique-a.mp4"),
            (hashlib.sha256(b"unique b").hexdigest(), "fixture-b", "unique-b.mp4"),
        }
        self.assertEqual({(item.content_sha256, item.volume_id, item.relative_path)
                          for item in candidates}, expected)
        self.assertEqual(list(candidates), sorted(
            candidates, key=lambda item: (item.content_sha256.encode(), item.volume_id.encode(),
                                          item.relative_path.encode()),
        ))
        self.assertEqual(len({item.content_sha256 for item in candidates}), len(candidates))

    def test_deduplicated_plan_rejects_missing_or_malformed_database_without_creation(self):
        missing = self.base / "missing" / "inventory.sqlite3"
        for reader in (read_local_deduplicated_plan_summary, select_local_deduplicated_candidates):
            with self.subTest(reader=reader.__name__, kind="missing"):
                with self.assertRaises(DatabaseError):
                    reader(database_path=missing)
                self.assertFalse(missing.exists())
        malformed = self.base / "malformed.sqlite3"
        malformed.write_bytes(b"not a sqlite database")
        for reader in (read_local_deduplicated_plan_summary, select_local_deduplicated_candidates):
            with self.subTest(reader=reader.__name__, kind="malformed"):
                with self.assertRaises(DatabaseError):
                    reader(database_path=malformed)
        self.assertFalse((self.base / "missing").exists())

    def test_schema_v1_database_migrates_without_losing_inventory(self):
        clip = self.source / "legacy-row.mp4"
        clip.write_bytes(b"existing")
        details = clip.stat()
        self.database.parent.mkdir(parents=True)
        db = sqlite3.connect(self.database)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("CREATE TABLE sources (volume_id TEXT PRIMARY KEY, root_path TEXT NOT NULL, "
                       "device_id INTEGER NOT NULL, policy TEXT NOT NULL CHECK(policy IN ('baseline','historic')), "
                       "baseline_complete INTEGER NOT NULL CHECK(baseline_complete = 1), created_at TEXT NOT NULL)")
            db.execute("CREATE TABLE occurrences (volume_id TEXT NOT NULL REFERENCES sources(volume_id), "
                       "relative_path TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, "
                       "device_id INTEGER NOT NULL, inode INTEGER NOT NULL, disposition TEXT NOT NULL "
                       "CHECK(disposition IN ('baseline','pending_import')), first_seen TEXT NOT NULL, "
                       "PRIMARY KEY(volume_id, relative_path))")
            db.execute("INSERT INTO sources VALUES (?, ?, ?, ?, 1, ?)",
                       ("fixture-volume-v1", str(self.source), details.st_dev, "historic", "2026-01-01T00:00:00+00:00"))
            db.execute("INSERT INTO occurrences VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("fixture-volume-v1", "legacy-row.mp4", details.st_size, details.st_mtime_ns,
                        details.st_dev, details.st_ino, "pending_import", "2026-01-01T00:00:00+00:00"))
            db.execute("PRAGMA user_version = 1")
            db.commit()
        finally:
            db.close()
        result = scan_source(self.source, volume_id="fixture-volume-v1", database_path=self.database)
        self.assertEqual((result.added, result.unchanged), (0, 1))
        identity = verify_content("fixture-volume-v1", "legacy-row.mp4", database_path=self.database)
        self.assertEqual(identity.sha256, hashlib.sha256(b"existing").hexdigest())

    def test_file_change_before_hash_does_not_create_identity_or_delete_record(self):
        clip = self.source / "unstable.mp4"
        clip.write_bytes(b"first")
        scan_source(self.source, volume_id="fixture-volume-G", policy=ImportPolicy.HISTORIC,
                    database_path=self.database)
        clip.write_bytes(b"changed size")
        with self.assertRaises(SourceChangedError):
            verify_content("fixture-volume-G", "unstable.mp4", database_path=self.database)
        db = sqlite3.connect(self.database)
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM contents").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM occurrences").fetchone()[0], 1)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
