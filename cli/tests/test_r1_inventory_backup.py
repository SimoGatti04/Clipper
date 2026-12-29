"""Offline tests for explicit v6->v7 migration with a verified SQLite backup."""
from __future__ import annotations

import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cli.core.inventory import ImportPolicy, scan_source, verify_content
from cli.core.inventory_backup import MigrationWorkflowError, run_v7_migration_workflow
from cli.core.volume_identity import VolumeIdentity


class InventoryBackupWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "synthetic-volume" / "source"
        self.root.mkdir(parents=True)
        self.database = self.base / "state" / "inventory.sqlite3"
        self.database.parent.mkdir()
        self.backups = self.base / "safe-backups"
        self.backups.mkdir()
        self.media = self.root / "clip.mp4"
        self.payload = b"synthetic video content" * 17
        self.media.write_bytes(self.payload)
        self.identity = VolumeIdentity("synthetic-provider", "synthetic-persistent", str(self.root.parent))
        scan_source(self.root, volume_id="synthetic", policy=ImportPolicy.HISTORIC,
                    database_path=self.database, identity_resolver=lambda _: self.identity)
        verify_content("synthetic", "clip.mp4", database_path=self.database,
                       identity_resolver=lambda _: self.identity)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA user_version=6")
            db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def _counts(self, path):
        with closing(sqlite3.connect(path)) as db:
            return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in (
                "sources", "contents", "occurrences", "occurrence_history",
                "fireshare_upload_operations", "fireshare_reconciliation_observations",
            ))

    def test_preflight_is_read_only_and_apply_keeps_verified_backup(self):
        original_db = self.database.read_bytes()
        original_media = self.media.read_bytes()
        preflight = run_v7_migration_workflow(self.database, apply=False, backup_dir=self.backups)
        self.assertEqual(preflight.state, "preflight_ready")
        self.assertIsNone(preflight.backup_path)
        self.assertEqual(list(self.backups.iterdir()), [])
        self.assertEqual(self.database.read_bytes(), original_db)

        expected_counts = self._counts(self.database)
        result = run_v7_migration_workflow(self.database, apply=True, backup_dir=self.backups)
        backup = Path(result.backup_path)
        self.assertEqual(result.state, "migrated")
        self.assertTrue(backup.is_file())
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o600)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (6,))
        self.assertEqual(self._counts(backup), expected_counts)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (7,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM fireshare_existence_observations").fetchone(), (0,))
        self.assertEqual(self._counts(self.database), expected_counts)
        self.assertEqual(self.media.read_bytes(), original_media)
        self.assertEqual(len(list(self.backups.iterdir())), 1)

    def test_backup_integrity_failure_blocks_migration_and_retains_artifact(self):
        with patch("cli.core.inventory_backup._integrity_and_counts",
                   side_effect=MigrationWorkflowError("backup_verification_failed")):
            with self.assertRaises(MigrationWorkflowError) as caught:
                run_v7_migration_workflow(self.database, apply=True, backup_dir=self.backups)
        self.assertEqual(caught.exception.code, "backup_verification_failed")
        self.assertEqual(self._version(), 6)
        self.assertEqual(len(list(self.backups.iterdir())), 1)

    def test_backup_destination_collision_is_never_overwritten(self):
        class FixedId:
            hex = "fixed"
        target = self.backups / "inventory-v6-fixed.sqlite3"
        target.write_bytes(b"pre-existing backup")
        with patch("cli.core.inventory_backup.uuid.uuid4", return_value=FixedId()):
            with self.assertRaises(MigrationWorkflowError) as caught:
                run_v7_migration_workflow(self.database, apply=True, backup_dir=self.backups)
        self.assertEqual(caught.exception.code, "backup_creation_failed")
        self.assertEqual(target.read_bytes(), b"pre-existing backup")
        self.assertEqual(self._version(), 6)

    def test_migration_interruption_keeps_backup_and_source_v6(self):
        with patch("cli.core.inventory_backup.migrate_inventory_to_v7",
                   side_effect=RuntimeError("private path should not escape")):
            with self.assertRaises(MigrationWorkflowError) as caught:
                run_v7_migration_workflow(self.database, apply=True, backup_dir=self.backups)
        self.assertEqual(caught.exception.code, "migration_failed_backup_retained")
        self.assertEqual(self._version(), 6)
        self.assertEqual(len(list(self.backups.iterdir())), 1)

    def test_already_v7_noop_unknown_malformed_and_missing_fail_closed(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA user_version=7")
            from cli.core.inventory import _V7_EXISTENCE_TABLE_SQL, _V7_EXISTENCE_TRIGGER_SQL
            db.execute(_V7_EXISTENCE_TABLE_SQL)
            for statement in _V7_EXISTENCE_TRIGGER_SQL.values():
                db.execute(statement)
            db.commit()
        result = run_v7_migration_workflow(self.database, apply=True, backup_dir=self.backups)
        self.assertEqual(result.state, "already_current")
        self.assertEqual(result.backup_path, None)
        self.assertEqual(list(self.backups.iterdir()), [])

        unknown = self.base / "unknown.sqlite3"
        with closing(sqlite3.connect(unknown)) as db:
            db.execute("PRAGMA user_version=88")
        with self.assertRaises(MigrationWorkflowError) as caught:
            run_v7_migration_workflow(unknown, apply=True, backup_dir=self.backups)
        self.assertEqual(caught.exception.code, "inventory_unreadable")
        malformed = self.base / "malformed.sqlite3"
        malformed.write_bytes(b"not a database")
        with self.assertRaises(MigrationWorkflowError):
            run_v7_migration_workflow(malformed, apply=True, backup_dir=self.backups)
        missing = self.base / "missing.sqlite3"
        with self.assertRaises(MigrationWorkflowError) as caught:
            run_v7_migration_workflow(missing, apply=True, backup_dir=self.backups)
        self.assertEqual(caught.exception.code, "inventory_unavailable")
        self.assertFalse(missing.exists())

    def test_cli_requires_explicit_apply_and_sanitizes_failures(self):
        from cli import clipper
        from contextlib import redirect_stderr, redirect_stdout
        import io

        before = self.database.read_bytes()
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(clipper.main(["r1", "migrate-v7", "--database", str(self.database),
                                           "--backup-dir", str(self.backups)]), 0)
        self.assertIn("PRECHECK PASS", output.getvalue())
        self.assertEqual(self.database.read_bytes(), before)
        error = io.StringIO()
        with redirect_stderr(error), patch("cli.core.inventory_backup._integrity_and_counts",
                                           side_effect=MigrationWorkflowError("backup_verification_failed")):
            self.assertEqual(clipper.main(["r1", "migrate-v7", "--database", str(self.database),
                                           "--backup-dir", str(self.backups), "--apply"]), 2)
        self.assertIn("backup_verification_failed", error.getvalue())
        self.assertNotIn(str(self.database), error.getvalue())
        self.assertNotIn(str(self.backups), error.getvalue())
        self.assertEqual(self._version(), 6)

    def test_cli_help_exposes_explicit_apply_and_preflight_default(self):
        from cli import clipper
        from contextlib import redirect_stdout
        import io
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as help_exit:
            clipper.main(["r1", "migrate-v7", "--help"])
        self.assertEqual(help_exit.exception.code, 0)
        self.assertIn("--apply", out.getvalue())
        self.assertIn("--backup-dir", out.getvalue())

    def _version(self):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("PRAGMA user_version").fetchone()[0]


if __name__ == "__main__":
    unittest.main()
