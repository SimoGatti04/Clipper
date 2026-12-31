"""Synthetic-only tests for F2 read-only generic organization planning."""
from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from cli import clipper
from cli.core.f2_organize import (
    build_proposal,
    group_unknown_by_folder,
    load_classifications,
    plan_organization_from_database,
    save_classifications,
    summarize_organize_plan,
)


class F2OrganizeTests(unittest.TestCase):
    def _make_db(self, root: Path) -> Path:
        db = root / "inventory.sqlite3"
        con = sqlite3.connect(db)
        try:
            con.execute(
                "CREATE TABLE sources (volume_id TEXT PRIMARY KEY, root_path TEXT NOT NULL, "
                "device_id INTEGER NOT NULL, policy TEXT NOT NULL, baseline_complete INTEGER NOT NULL, created_at TEXT NOT NULL)"
            )
            con.execute(
                "CREATE TABLE occurrences (volume_id TEXT NOT NULL, relative_path TEXT NOT NULL, "
                "size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, device_id INTEGER NOT NULL, inode INTEGER NOT NULL, "
                "disposition TEXT NOT NULL, first_seen TEXT NOT NULL, content_sha256 TEXT, "
                "verification_state TEXT NOT NULL, review_required INTEGER NOT NULL, PRIMARY KEY (volume_id, relative_path))"
            )
            con.execute("INSERT INTO sources VALUES ('vol-1', '/tmp/src', 1, 'historic', 1, '2026-01-01T00:00:00Z')")
            rows = [
                ("vol-1", "Example Game 2025-05-10 21-15-00.mp4", "a" * 64),
                ("vol-1", "Example Game 2025-05-10 duplicate.mp4", "a" * 64),  # same SHA -> deduped
                ("vol-1", "IMG_1234.mov", "b" * 64),
                ("vol-1", "screenshot.png", "c" * 64),  # non-video -> ignored
            ]
            for vol, rel, sha in rows:
                con.execute(
                    "INSERT INTO occurrences VALUES (?, ?, 10, 1, 1, 1, 'pending_import', '2026-01-01T00:00:00Z', ?, 'verified', 0)",
                    (vol, rel, sha),
                )
            con.commit()
        finally:
            con.close()
        return db

    def test_build_proposal_uses_only_generic_patterns(self):
        known = build_proposal(
            content_sha256="a" * 64,
            volume_id="vol-1",
            relative_path="Example Game 2025-05-10 21-15-00.mp4",
        )
        self.assertEqual(known.game, "Example Game")
        self.assertEqual(known.game_source, "filename_pattern")
        self.assertEqual(known.date_iso, "2025-05-10")
        self.assertFalse(known.needs_review)

        unknown = build_proposal(
            content_sha256="b" * 64,
            volume_id="vol-1",
            relative_path="IMG_1234.mov",
        )
        self.assertIsNone(unknown.game)
        self.assertEqual(unknown.game_source, "unknown")
        self.assertTrue(unknown.needs_review)

        folder_date_only = build_proposal(
            content_sha256="d" * 64,
            volume_id="vol-1",
            relative_path="archive/folder/21 aprile 2021/5ca4af27-d6dd-43bf-900e-68c743905297.mp4",
        )
        self.assertIsNone(folder_date_only.game)
        self.assertTrue(folder_date_only.needs_review)
        self.assertEqual(folder_date_only.date_iso, "2021-04-21")
        self.assertEqual(folder_date_only.date_source, "estimated_from_folder")

        iso_folder_date = build_proposal(
            content_sha256="e" * 64,
            volume_id="vol-1",
            relative_path="archive/2024-05-08/clip.mp4",
        )
        self.assertIsNone(iso_folder_date.game)
        self.assertEqual(iso_folder_date.date_iso, "2024-05-08")
        self.assertEqual(iso_folder_date.date_source, "estimated_from_folder")

        registered = build_proposal(
            content_sha256="f" * 64,
            volume_id="vol-1",
            relative_path="Sample Title®-2026_10_19-22_15_48.mp4",
        )
        self.assertEqual(registered.game, "Sample Title")
        self.assertEqual(registered.date_iso, "2026-10-19")

    def test_plan_from_database_deduplicates_and_cli_outputs_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = self._make_db(Path(tmp))
            proposals = plan_organization_from_database(db)
            self.assertEqual(len(proposals), 2)
            summary = summarize_organize_plan(proposals)
            self.assertEqual(summary.total_groups, 2)
            self.assertEqual(summary.classified_by_filename, 1)
            self.assertEqual(summary.unknown_game, 1)
            self.assertEqual(summary.with_date, 1)

            out = io.StringIO()
            with redirect_stdout(out):
                code = clipper.main(["r1", "organize-plan", "--database", str(db), "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["summary"]["total_groups"], 2)
            self.assertEqual(len(payload["items"]), 2)

    def test_group_unknown_by_folder_and_persist_classifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = self._make_db(Path(tmp))
            proposals = [
                build_proposal(content_sha256="1" * 64, volume_id="v", relative_path="archive/group-a/sub/c1.mp4"),
                build_proposal(content_sha256="2" * 64, volume_id="v", relative_path="archive/group-a/c2.mp4"),
                build_proposal(content_sha256="3" * 64, volume_id="v", relative_path="archive/group-b/c3.mp4"),
            ]
            groups = group_unknown_by_folder(proposals, depth=2)
            self.assertEqual([(k, len(v)) for k, v in groups], [("archive/group-a", 2), ("archive/group-b", 1)])

            saved = save_classifications(db, [("1" * 64, "Sample Game", "manual_group_review")])
            self.assertEqual(saved, 1)
            loaded = load_classifications(db)
            self.assertEqual(loaded["1" * 64], ("Sample Game", "manual_group_review"))

            out = io.StringIO()
            with redirect_stdout(out):
                code = clipper.main(["r1", "organize-review", "--database", str(db)])
            self.assertEqual(code, 0)
            self.assertIn("già classificati manualmente: 1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
