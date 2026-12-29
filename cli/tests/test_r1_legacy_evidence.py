"""Synthetic tests for safe, offline P0 evidence staging."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cli.core.inventory import ImportPolicy, scan_source, verify_content
from cli.core.legacy_evidence import LegacyEvidenceError, import_legacy_evidence


class TestLegacyEvidence(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "state.sqlite3"
        self.processed = self.root / "processed.json"
        self.journal = self.root / "uploads.json"
        self._write_inputs()

    def tearDown(self):
        self.temp.cleanup()

    def _write_inputs(self, state="finalized"):
        self.processed.write_text(json.dumps({
            "old-name.mp4::3": {
                "filename": "old-name.mp4", "size": 3, "processed_at": "2024-01-02T03:04:05",
                "destination": "Games/Example", "fireshare_video_id": "remote-1"
            },
            "another.mp4::3": {"filename": "another.mp4", "size": 3, "fireshare_video_id": "remote-1"},
        }), encoding="utf-8")
        self.journal.write_text(json.dumps({"remote-1": {
            "video_id": "remote-1", "filename": "old-name.mp4", "size": 3,
            "title": "Old title", "recorded_at": None, "game_name": None, "state": state,
        }}), encoding="utf-8")

    def _rows(self):
        with sqlite3.connect(self.db) as db:
            return db.execute("SELECT kind,legacy_key,legacy_state,reconciliation_state,payload_json FROM legacy_evidence ORDER BY kind,legacy_key").fetchall()

    def test_stages_pending_unverified_and_idempotent_without_mutating_inputs(self):
        originals = (self.processed.read_bytes(), self.journal.read_bytes())
        first = import_legacy_evidence(self.processed, self.journal, database_path=self.db)
        second = import_legacy_evidence(self.processed, self.journal, database_path=self.db)
        self.assertFalse(first.idempotent)
        self.assertTrue(second.idempotent)
        rows = self._rows()
        journal = [row for row in rows if row[0] == "upload_journal"][0]
        self.assertEqual(journal[2], "finalized")
        self.assertEqual(journal[3], "pending_reconciliation")
        self.assertEqual(len([row for row in rows if row[0] == "processed"]), 2)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM contents").fetchone()[0], 0)
        self.assertEqual(self.processed.read_bytes(), originals[0])
        self.assertEqual(self.journal.read_bytes(), originals[1])
        self.assertIsNone(json.loads(journal[4]).get("sha256"))

    def test_each_journal_state_remains_unverified(self):
        for state in ("pending", "accepted", "finalized"):
            self._write_inputs(state)
            result = import_legacy_evidence(self.processed, self.journal, database_path=self.db)
            with sqlite3.connect(self.db) as db:
                row = db.execute("SELECT legacy_state,reconciliation_state FROM legacy_evidence WHERE import_id=? AND kind='upload_journal'", (result.import_id,)).fetchone()
            self.assertEqual(row, (state, "pending_reconciliation"))
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM legacy_imports").fetchone()[0], 3)

    def test_malformed_input_does_not_change_committed_rows(self):
        import_legacy_evidence(self.processed, self.journal, database_path=self.db)
        before = self._rows()
        self.journal.write_text('{"broken":', encoding="utf-8")
        with self.assertRaises(LegacyEvidenceError):
            import_legacy_evidence(self.processed, self.journal, database_path=self.db)
        self.assertEqual(self._rows(), before)

    def test_conflicting_journal_identity_fails_closed(self):
        self.journal.write_text(json.dumps({"key": {
            "video_id": "different", "filename": "x", "size": 1, "title": "x",
            "recorded_at": None, "game_name": None, "state": "finalized"
        }}), encoding="utf-8")
        with self.assertRaisesRegex(LegacyEvidenceError, "inconsistent identity"):
            import_legacy_evidence(self.processed, self.journal, database_path=self.db)
        self.assertFalse(self.db.exists())

    def test_v2_database_migrates_without_losing_inventory_or_hashes(self):
        source = self.root / "source"
        source.mkdir()
        media = source / "clip.mp4"
        media.write_bytes(b"verified synthetic bytes")
        scan_source(source, volume_id="volume-1", policy=ImportPolicy.HISTORIC, database_path=self.db)
        verify_content("volume-1", "clip.mp4", database_path=self.db)
        with sqlite3.connect(self.db) as db:
            db.execute("DROP TABLE legacy_evidence")
            db.execute("DROP TABLE legacy_imports")
            db.execute("PRAGMA user_version=2")
        result = import_legacy_evidence(self.processed, self.journal, database_path=self.db)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT policy FROM sources WHERE volume_id='volume-1'").fetchone()[0], "historic")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM contents").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT verification_state FROM occurrences WHERE relative_path='clip.mp4'").fetchone()[0], "verified")
        self.assertGreater(result.import_id, 0)


if __name__ == "__main__":
    unittest.main()
