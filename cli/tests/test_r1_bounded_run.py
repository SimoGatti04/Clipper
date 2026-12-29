"""Synthetic-only tests for bounded, resumable local content verification."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.inventory import SourceChangedError
from cli.core.volume_identity import VolumeIdentity


class BoundedRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "synthetic-source"
        self.root.mkdir()
        self.database = self.base / "state" / "inventory.sqlite3"
        self.volume_id = "synthetic-volume-not-a-device-id"
        self.files = {
            "a.mp4": b"synthetic video A",
            "b.png": b"synthetic image B",
            "nested/c.mp4": b"synthetic video C",
        }
        for name, content in self.files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args, identity_override=None):
        output, errors = StringIO(), StringIO()
        def resolver(_root):
            if identity_override is not None:
                return identity_override
            stable_id = hashlib.sha256(str(Path(_root).resolve()).encode()).hexdigest()
            return VolumeIdentity("test-provider", stable_id, str(Path(_root).resolve()))

        with patch("cli.clipper.resolve_volume_identity", side_effect=resolver), \
             patch("cli.core.coordinator.resolve_volume_identity", side_effect=resolver), \
             patch("requests.sessions.Session.request", side_effect=AssertionError("network forbidden")), \
             redirect_stdout(output), redirect_stderr(errors):
            try:
                code = clipper.main(list(args))
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        return code, output.getvalue(), errors.getvalue()

    def config(self):
        code, stdout, stderr = self.run_cli(
            "r1", "config", "--root", str(self.root), "--volume-id", self.volume_id,
            "--policy", "historic", "--database", str(self.database),
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("3 file inventariati", stdout)

    def verified_paths(self):
        with sqlite3.connect(self.database) as db:
            return db.execute(
                "SELECT relative_path FROM occurrences WHERE verification_state='verified' ORDER BY relative_path"
            ).fetchall()

    def test_file_limit_is_deterministic_resumable_and_summary_redacted(self):
        self.config()
        before = {name: (self.root / name).read_bytes() for name in self.files}

        first = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", self.volume_id,
            "--database", str(self.database), "--max-hash-files", "2", "--summary-only",
        )
        self.assertEqual(first[0], 0, first[2])
        self.assertIn("verificati in questa esecuzione: 2", first[1])
        self.assertIn("limite file: 1", first[1])
        self.assertNotIn("a.mp4", first[1])
        self.assertNotIn("b.png", first[1])
        self.assertNotIn(self.volume_id, first[1])
        self.assertNotIn("sha256", first[1].lower())
        self.assertEqual([row[0] for row in self.verified_paths()], ["a.mp4", "b.png"])

        second = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", self.volume_id,
            "--database", str(self.database), "--max-hash-files", "2", "--summary-only",
        )
        self.assertEqual(second[0], 0, second[2])
        self.assertIn("verificati in questa esecuzione: 1", second[1])
        self.assertIn("già verificati: 2", second[1])
        self.assertEqual([row[0] for row in self.verified_paths()], ["a.mp4", "b.png", "nested/c.mp4"])

        again = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", self.volume_id,
            "--database", str(self.database), "--summary-only",
        )
        self.assertEqual(again[0], 0, again[2])
        self.assertIn("verificati in questa esecuzione: 0", again[1])
        self.assertIn("già verificati: 3", again[1])
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in self.files})
        with sqlite3.connect(self.database) as db:
            for name, expected in self.files.items():
                actual = db.execute(
                    "SELECT c.sha256 FROM occurrences o JOIN contents c ON c.sha256=o.content_sha256 "
                    "WHERE o.volume_id=? AND o.relative_path=?", (self.volume_id, name),
                ).fetchone()[0]
                self.assertEqual(actual, hashlib.sha256(expected).hexdigest())

    def test_byte_budget_skips_large_files_then_hashes_later_fit_and_zero_fit(self):
        budget_root = self.base / "budget-source"
        budget_root.mkdir()
        (budget_root / "a-large.bin").write_bytes(b"L" * 25)
        (budget_root / "b-small.png").write_bytes(b"B" * 3)
        (budget_root / "c-small.mp4").write_bytes(b"C" * 4)
        budget_id = "synthetic-byte-budget"
        code, _, error = self.run_cli(
            "r1", "config", "--root", str(budget_root), "--volume-id", budget_id,
            "--policy", "historic", "--database", str(self.database),
        )
        self.assertEqual(code, 0, error)

        # The oversized first file is skipped; later sorted files fit the remainder.
        code, output, error = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", budget_id,
            "--database", str(self.database), "--max-hash-bytes", "7", "--summary-only",
        )
        self.assertEqual(code, 0, error)
        self.assertIn("limite byte: 1", output)
        self.assertIn("verificati in questa esecuzione: 2", output)
        with sqlite3.connect(self.database) as db:
            verified = db.execute(
                "SELECT relative_path FROM occurrences WHERE volume_id=? AND verification_state='verified' ORDER BY relative_path",
                (budget_id,),
            ).fetchall()
        self.assertEqual([row[0] for row in verified], ["b-small.png", "c-small.mp4"])

        other_root = self.base / "no-fit-source"
        other_root.mkdir()
        (other_root / "large.bin").write_bytes(b"more than budget")
        other_id = "synthetic-no-fit"
        code, _, error = self.run_cli(
            "r1", "config", "--root", str(other_root), "--volume-id", other_id,
            "--policy", "historic", "--database", str(self.database),
        )
        self.assertEqual(code, 0, error)
        code, output, error = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", other_id,
            "--database", str(self.database), "--max-hash-bytes", "1", "--summary-only",
        )
        self.assertEqual(code, 0, error)
        self.assertIn("verificati in questa esecuzione: 0", output)
        self.assertIn("limite byte: 1", output)
        with sqlite3.connect(self.database) as db:
            state = db.execute(
                "SELECT verification_state FROM occurrences WHERE volume_id=?", (other_id,)
            ).fetchone()[0]
        self.assertEqual(state, "unverified")

    def test_changed_file_is_review_not_success_and_identity_mismatch_fails_closed(self):
        self.config()
        changed = self.root / "a.mp4"
        changed.write_bytes(b"changed synthetic bytes")
        code, output, error = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", self.volume_id,
            "--database", str(self.database), "--max-hash-files", "1", "--summary-only",
        )
        self.assertEqual(code, 0, error)
        self.assertIn("review: 1", output)
        # The changed file may receive an exact local hash, but remains flagged
        # for human review and is never promoted or uploaded automatically.
        self.assertIn("verificati in questa esecuzione: 1", output)
        with sqlite3.connect(self.database) as db:
            reviewed = db.execute(
                "SELECT verification_state, review_required FROM occurrences "
                "WHERE volume_id=? AND relative_path='a.mp4'", (self.volume_id,),
            ).fetchone()
        self.assertEqual(reviewed, ("verified", 1))

        with sqlite3.connect(self.database) as db:
            before_mismatch = db.execute(
                "SELECT relative_path, size, mtime_ns, content_sha256, verification_state, review_required "
                "FROM occurrences WHERE volume_id=? ORDER BY relative_path", (self.volume_id,),
            ).fetchall()
        wrong_identity = VolumeIdentity("test-provider", "different-synthetic-uuid", str(self.root))
        code, output, error = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", self.volume_id,
            "--database", str(self.database), "--summary-only", identity_override=wrong_identity,
        )
        self.assertEqual(code, 1)
        self.assertNotIn(self.volume_id, output + error)
        self.assertNotIn(str(self.root), output + error)
        self.assertIn("SourceIdentityMismatchError", error)
        with sqlite3.connect(self.database) as db:
            after_mismatch = db.execute(
                "SELECT relative_path, size, mtime_ns, content_sha256, verification_state, review_required "
                "FROM occurrences WHERE volume_id=? ORDER BY relative_path", (self.volume_id,),
            ).fetchall()
        self.assertEqual(after_mismatch, before_mismatch)

    def test_item_level_source_change_is_nonzero_not_silent_success(self):
        self.config()
        with patch("cli.core.coordinator.verify_content", side_effect=SourceChangedError("synthetic change")):
            code, output, error = self.run_cli(
                "r1", "run", "--local-only", "--volume-id", self.volume_id,
                "--database", str(self.database), "--max-hash-files", "1",
            )
        self.assertEqual(code, 1)
        self.assertIn("source_changed", output)

    def test_unavailable_source_is_reported_in_summary_without_paths(self):
        self.config()
        import shutil
        shutil.rmtree(self.root)
        code, output, error = self.run_cli(
            "r1", "run", "--local-only", "--volume-id", self.volume_id,
            "--database", str(self.database), "--max-hash-files", "1", "--summary-only",
        )
        self.assertEqual(code, 1)
        self.assertIn("fallimenti: 1", output)
        self.assertNotIn(self.volume_id, output + error)
        self.assertNotIn(str(self.root), output + error)

    def test_nonpositive_limits_are_rejected_before_database_access(self):
        for option in ("--max-hash-files", "--max-hash-bytes"):
            with self.subTest(option=option):
                code, _, error = self.run_cli(
                    "r1", "run", "--local-only", "--volume-id", "unused",
                    "--database", str(self.database), option, "0", "--summary-only",
                )
                self.assertEqual(code, 2)
                self.assertIn("positive integer", error)
                self.assertFalse(self.database.exists())


if __name__ == "__main__":
    unittest.main()
