"""Synthetic real-entrypoint coverage for local R1 CLI commands."""
import hashlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.volume_identity import VolumeIdentity


REPOSITORY = Path(__file__).resolve().parents[2]


class TestR1CLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.database = self.base / "state" / "inventory.sqlite3"
        self.baseline_root = self.base / "baseline-source"
        self.baseline_root.mkdir()
        (self.baseline_root / "clip.mp4").write_bytes(b"synthetic video")
        (self.baseline_root / "shot.png").write_bytes(b"synthetic image")
        self.historic_root = self.base / "historic-source"
        self.historic_root.mkdir()
        (self.historic_root / "old.mp4").write_bytes(b"historic synthetic video")
        self.fixture_identities = {}

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args):
        command = ["clipper", *args]
        stdout, stderr = StringIO(), StringIO()
        if "--root" in args and "--volume-id" in args:
            root = Path(args[args.index("--root") + 1]).resolve()
            volume_id = args[args.index("--volume-id") + 1]
            self.fixture_identities[root] = VolumeIdentity(
                "test-provider", f"test-identity-for-{volume_id}", str(root.parent)
            )

        def identity_resolver(root):
            resolved = Path(root).resolve()
            try:
                return self.fixture_identities[resolved]
            except KeyError as error:
                raise AssertionError("CLI test attempted to inspect an unregistered fixture") from error

        with patch("cli.clipper.resolve_volume_identity", side_effect=identity_resolver), \
             patch("cli.core.coordinator.resolve_volume_identity", side_effect=identity_resolver), \
             redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                returncode = clipper.main(args)
            except SystemExit as error:
                returncode = error.code if isinstance(error.code, int) else 1
        return subprocess.CompletedProcess(command, returncode, stdout.getvalue(), stderr.getvalue())

    def config(self, root, volume_id, policy):
        return self.run_cli(
            "r1", "config", "--root", str(root), "--volume-id", volume_id,
            "--policy", policy, "--database", str(self.database),
        )

    def test_baseline_status_and_plan_use_real_cli_and_are_read_only(self):
        configured = self.config(self.baseline_root, "test-volume-baseline", "baseline")
        self.assertEqual(configured.returncode, 0, configured.stderr)
        self.assertIn("2 file inventariati", configured.stdout)
        self.assertIn("nessun upload", configured.stdout)
        before = self.database.read_bytes()
        source_before = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in self.baseline_root.iterdir()}

        status = self.run_cli("r1", "status", "--database", str(self.database))
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("test-volume-baseline [baseline]: 2 file", status.stdout)
        self.assertIn("2 baseline, 0 pending import", status.stdout)
        self.assertIn("sorgenti non scansionate", status.stdout)

        plan = self.run_cli("r1", "plan", "--database", str(self.database))
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertIn("PIANO LOCALE PARZIALE", plan.stdout)
        self.assertIn("nessun accesso alle sorgenti, rete o Fireshare", plan.stdout)
        self.assertIn("0 record pending import", plan.stdout)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(source_before, {p.name: (p.stat().st_size, p.stat().st_mtime_ns)
                                        for p in self.baseline_root.iterdir()})

    def test_summary_only_sanitizes_top_level_error_details(self):
        sensitive = ("/private/media/source/clip.mp4", "sha256-secret-value", "volume-secret-id")
        output = StringIO()
        error = OSError(" ".join(sensitive))
        with patch("cli.clipper.run_local_only", side_effect=error), \
             redirect_stdout(output), redirect_stderr(output):
            code = clipper.main([
                "r1", "run", "--volume-id", "volume-secret-id", "--local-only",
                "--summary-only", "--database", str(self.database),
            ])
        self.assertNotEqual(code, 0)
        text = output.getvalue()
        self.assertIn("OSError", text)
        for value in sensitive:
            self.assertNotIn(value, text)
        self.assertIn("dettagli omessi", text)

    def test_historic_policy_and_rerun_persist_without_duplicate_records(self):
        first = self.config(self.historic_root, "test-volume-historic", "historic")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("storico", first.stdout)
        self.assertIn("1 pending import", first.stdout)
        second = self.config(self.historic_root, "test-volume-historic", "historic")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("0 nuovi/versioni", second.stdout)
        self.assertIn("1 invariati", second.stdout)
        status = self.run_cli("r1", "status", "--volume-id", "test-volume-historic",
                              "--database", str(self.database))
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("test-volume-historic [historic]: 1 file", status.stdout)
        self.assertIn("0 baseline, 1 pending import", status.stdout)
        plan = self.run_cli("r1", "plan", "--volume-id", "test-volume-historic",
                            "--database", str(self.database))
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertIn("old.mp4", plan.stdout)
        self.assertIn("UNVERIFIED", plan.stdout)

    def test_deduplicated_plan_summary_is_read_only_aggregate_and_sanitized(self):
        (self.historic_root / "same-a.mp4").write_bytes(b"same synthetic clip")
        (self.historic_root / "same-b.mp4").write_bytes(b"same synthetic clip")
        (self.historic_root / "unique.mp4").write_bytes(b"unique synthetic clip")
        configured = self.config(self.historic_root, "dedup-volume-private", "historic")
        self.assertEqual(configured.returncode, 0, configured.stderr)
        verified = self.run_cli("r1", "run", "--local-only", "--volume-id", "dedup-volume-private",
                                "--database", str(self.database))
        self.assertEqual(verified.returncode, 0, verified.stderr)

        before_db = self.database.read_bytes()
        source_before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                         for path in self.historic_root.iterdir()}
        legacy = self.run_cli("r1", "plan", "--database", str(self.database))
        self.assertEqual(legacy.returncode, 0, legacy.stderr)
        self.assertIn("PIANO LOCALE PARZIALE", legacy.stdout)
        self.assertNotIn("PIANO LOCALE DEDUPLICATO", legacy.stdout)
        with patch("socket.socket.connect", side_effect=AssertionError("network must not be used")):
            result = self.run_cli("r1", "plan", "--deduplicated-summary", "--database", str(self.database))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PIANO LOCALE DEDUPLICATO", result.stdout)
        self.assertIn("eleggibili historic pending import: 4", result.stdout)
        self.assertIn("Contenuti distinti (un rappresentante per SHA-256): 3", result.stdout)
        self.assertIn("occorrenze locali ridondanti: 1", result.stdout)
        self.assertIn("Gruppi duplicati: 1; gruppi tra sorgenti: 0", result.stdout)
        self.assertIn("Escluse: 0 review, 0 non verificate, 0 baseline, 0 non historic", result.stdout)
        self.assertIn("Stato remoto sconosciuto", result.stdout)
        private_values = (
            "dedup-volume-private", "old.mp4", "same-a.mp4", "same-b.mp4", "unique.mp4",
            hashlib.sha256(b"same synthetic clip").hexdigest(),
            hashlib.sha256(b"unique synthetic clip").hexdigest(),
            hashlib.sha256(b"historic synthetic video").hexdigest(),
        )
        for value in private_values:
            self.assertNotIn(value, result.stdout)
            self.assertNotIn(value, result.stderr)
        self.assertEqual(self.database.read_bytes(), before_db)
        self.assertEqual(source_before, {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                                         for path in self.historic_root.iterdir()})

    def test_deduplicated_plan_summary_fails_closed_for_missing_or_ambiguous_input(self):
        missing = self.base / "missing-state" / "inventory.sqlite3"
        result = self.run_cli("r1", "plan", "--deduplicated-summary", "--database", str(missing))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(missing.exists())
        self.assertIn("dettagli omessi", result.stderr)
        self.assertNotIn(str(missing), result.stderr)
        ambiguous = self.run_cli("r1", "plan", "--deduplicated-summary", "--volume-id", "private-volume",
                                 "--database", str(self.database))
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertIn("non supporta --volume-id", ambiguous.stderr)
        self.assertNotIn("private-volume", ambiguous.stderr)
        malformed = self.base / "malformed-state.sqlite3"
        malformed.write_bytes(b"not a sqlite database")
        malformed_before = malformed.read_bytes()
        malformed_result = self.run_cli("r1", "plan", "--deduplicated-summary",
                                        "--database", str(malformed))
        self.assertNotEqual(malformed_result.returncode, 0)
        self.assertIn("dettagli omessi", malformed_result.stderr)
        self.assertNotIn(str(malformed), malformed_result.stderr)
        self.assertEqual(malformed.read_bytes(), malformed_before)

    def test_read_only_commands_do_not_create_missing_database(self):
        missing = self.base / "not-created" / "inventory.sqlite3"
        for command in ("status", "plan"):
            result = self.run_cli("r1", command, "--database", str(missing))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Nessuna sorgente registrata", result.stdout)
            self.assertFalse(missing.exists())

    def test_local_only_run_hashes_pending_and_marks_exact_local_duplicate(self):
        first = self.config(self.historic_root, "run-volume-one", "historic")
        self.assertEqual(first.returncode, 0, first.stderr)
        (self.historic_root / "shot.png").write_bytes(b"synthetic screenshot")
        # Register a second volume with one byte-identical file.
        second_root = self.base / "second-source"
        second_root.mkdir()
        (second_root / "copy.mp4").write_bytes((self.historic_root / "old.mp4").read_bytes())
        second = self.config(second_root, "run-volume-two", "historic")
        self.assertEqual(second.returncode, 0, second.stderr)

        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.historic_root.iterdir()}
        run_one = self.run_cli("r1", "run", "--local-only", "--volume-id", "run-volume-one",
                               "--database", str(self.database))
        self.assertEqual(run_one.returncode, 0, run_one.stderr)
        self.assertIn("old.mp4 | verified_pending", run_one.stdout)
        self.assertIn("shot.png | verified_pending", run_one.stdout)
        self.assertIn("remote=unknown", run_one.stdout)
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.historic_root.iterdir()})

        run_two = self.run_cli("r1", "run", "--local-only", "--volume-id", "run-volume-two",
                               "--database", str(self.database))
        self.assertEqual(run_two.returncode, 0, run_two.stderr)
        self.assertIn("copy.mp4 | duplicate_exact_hash_local", run_two.stdout)

        changed_bytes = self.historic_root / "old.mp4"
        changed_bytes.write_bytes(b"changed synthetic video")
        changed = self.run_cli("r1", "run", "--local-only", "--volume-id", "run-volume-one",
                               "--database", str(self.database))
        self.assertEqual(changed.returncode, 0, changed.stderr)
        self.assertIn("old.mp4 | review_required", changed.stdout)


    def test_duplicates_reports_exact_groups_read_only_and_excludes_review_history(self):
        self.historic_root.joinpath("same-a.mp4").write_bytes(b"same verified synthetic bytes")
        self.historic_root.joinpath("old.mp4").write_bytes(b"same verified synthetic bytes")
        first = self.config(self.historic_root, "duplicate-source-a", "historic")
        self.assertEqual(first.returncode, 0, first.stderr)
        second_root = self.base / "duplicate-source-b"
        second_root.mkdir()
        second_root.joinpath("same-c.mp4").write_bytes(b"same verified synthetic bytes")
        second_root.joinpath("unique.mp4").write_bytes(b"different synthetic bytes")
        second = self.config(second_root, "duplicate-source-b", "historic")
        self.assertEqual(second.returncode, 0, second.stderr)
        for volume_id in ("duplicate-source-a", "duplicate-source-b"):
            result = self.run_cli("r1", "run", "--local-only", "--volume-id", volume_id,
                                  "--database", str(self.database))
            self.assertEqual(result.returncode, 0, result.stderr)

        before = self.database.read_bytes()
        with patch("socket.socket.connect", side_effect=AssertionError("network must not be used")):
            result = self.run_cli("r1", "duplicates", "--database", str(self.database))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Gruppi duplicati: 1; copie extra: 2; gruppi tra sorgenti: 1", result.stdout)
        self.assertIn("history esclusa", result.stdout)
        self.assertIn("stato remoto sconosciuto", result.stdout)
        for sensitive in ("duplicate-source-a", "duplicate-source-b", "same-a.mp4", "same-c.mp4"):
            self.assertNotIn(sensitive, result.stdout)
        self.assertEqual(self.database.read_bytes(), before)

        import sqlite3
        connection = sqlite3.connect(self.database)
        try:
            connection.execute(
                "UPDATE occurrences SET review_required=1 WHERE volume_id=? AND relative_path=?",
                ("duplicate-source-b", "same-c.mp4"),
            )
            connection.execute(
                "INSERT INTO occurrence_history(volume_id,relative_path,size,mtime_ns,device_id,inode,"
                "disposition,first_seen,content_sha256,verification_state,review_required,archived_at) "
                "SELECT volume_id,relative_path,size,mtime_ns,device_id,inode,disposition,first_seen,"
                "content_sha256,verification_state,0,'2026-11-18T00:00:00Z' FROM occurrences "
                "WHERE volume_id=? AND relative_path=?",
                ("duplicate-source-b", "same-c.mp4"),
            )
            connection.execute(
                "INSERT INTO occurrences(volume_id,relative_path,size,mtime_ns,device_id,inode,disposition,"
                "first_seen,verification_state,review_required) "
                "SELECT volume_id,'not-hashed.mp4',0,0,device_id,inode,'pending_import',first_seen,'unverified',0 "
                "FROM occurrences WHERE volume_id=? LIMIT 1",
                ("duplicate-source-b",),
            )
            connection.commit()
        finally:
            connection.close()
        result = self.run_cli("r1", "duplicates", "--database", str(self.database))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("verificati da rivedere esclusi: 1", result.stdout)
        self.assertIn("non verificati/senza hash: 1", result.stdout)
        self.assertIn("pending import: 5", result.stdout)
        self.assertIn("Gruppi duplicati: 1; copie extra: 1; gruppi tra sorgenti: 0", result.stdout)

    def test_duplicates_empty_database_is_zero_and_unavailable_or_malformed_fails_sanitized(self):
        empty_root = self.base / "empty-source"
        empty_root.mkdir()
        created = self.config(empty_root, "empty-source", "historic")
        self.assertEqual(created.returncode, 0, created.stderr)
        empty = self.run_cli("r1", "duplicates", "--database", str(self.database))
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertIn("Gruppi duplicati: 0; copie extra: 0; gruppi tra sorgenti: 0", empty.stdout)

        unavailable = self.base / "private-path-must-not-leak" / "inventory.sqlite3"
        missing = self.run_cli("r1", "duplicates", "--database", str(unavailable))
        self.assertEqual(missing.returncode, 1)
        self.assertNotIn(str(unavailable), missing.stderr)
        self.assertIn("database non leggibile o schema non valido", missing.stderr)
        self.assertFalse(unavailable.exists())

        malformed = self.base / "malformed.sqlite3"
        malformed.write_bytes(b"not a sqlite database")
        bad = self.run_cli("r1", "duplicates", "--database", str(malformed))
        self.assertEqual(bad.returncode, 1)
        self.assertNotIn(str(malformed), bad.stderr)
        self.assertNotIn("not a sqlite database", bad.stderr)

    def test_duplicates_command_help_is_available(self):
        result = self.run_cli("r1", "duplicates", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("database SQLite esistente", result.stdout)

    def test_unavailable_registered_source_does_not_mutate_database(self):
        configured = self.config(self.historic_root, "missing-source", "historic")
        self.assertEqual(configured.returncode, 0, configured.stderr)
        before = self.database.read_bytes()
        import shutil
        shutil.rmtree(self.historic_root)
        result = self.run_cli("r1", "run", "--local-only", "--volume-id", "missing-source",
                              "--database", str(self.database))
        self.assertEqual(result.returncode, 1)
        self.assertIn("source_unavailable", result.stdout)
        self.assertEqual(self.database.read_bytes(), before)

    def test_run_requires_explicit_local_only_without_writing_database(self):
        result = self.run_cli("r1", "run", "--volume-id", "not-registered",
                              "--database", str(self.database))
        self.assertEqual(result.returncode, 2)
        self.assertIn("--local-only", result.stderr)
        self.assertFalse(self.database.exists())

    def test_noninteractive_config_missing_choices_fails_without_prompt_or_database(self):
        result = self.run_cli("r1", "config", "--database", str(self.database))
        self.assertEqual(result.returncode, 2)
        self.assertIn("--root", result.stderr)
        self.assertIn("--volume-id", result.stderr)
        self.assertIn("--policy", result.stderr)
        self.assertFalse(self.database.exists())

    def test_legacy_help_remains_available(self):
        result = subprocess.run(
            [sys.executable, "-m", "cli", "--help"], cwd=REPOSITORY,
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--dry-run", result.stdout)
        self.assertIn("--list-processed", result.stdout)


if __name__ == "__main__":
    unittest.main()
