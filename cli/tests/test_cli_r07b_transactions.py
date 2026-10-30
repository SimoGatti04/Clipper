"""
Test di regressione CLIPPER-R07B per l'integrita transazionale di --fix.

Tutti i test usano esclusivamente directory, media, NFO e registri sintetici in
temporary directory. Nessun servizio live viene contattato.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import modules.dedup as dedup_module
from modules import game_fixer
from modules.dedup import ProcessedLogError, _load_log
from modules.game_fixer import (
    FixOperationError,
    FixRollbackIncomplete,
    _build_updated_log_data,
    fix_game_name,
)

import clipper


OLD_GAME = "Score! World Goals"
NEW_GAME = "Rematch"


def _snapshot(root: Path) -> dict:
    """Path, tipo e bytes di un albero sintetico, inclusi file nascosti."""
    root = Path(root)
    result = {}

    def record(path: Path) -> None:
        rel = str(path.relative_to(root)) if path != root else "."
        if path.is_symlink():
            result[rel] = ("symlink", os.readlink(path))
        elif path.is_dir():
            result[rel] = ("dir",)
        elif path.is_file():
            result[rel] = ("file", path.read_bytes())
        else:
            result[rel] = ("other",)

    if not os.path.lexists(root):
        return result
    record(root)
    if root.is_dir() and not root.is_symlink():
        for path in sorted(root.rglob("*")):
            record(path)
    return result


def _path_state(path: Path):
    if not os.path.lexists(path):
        return ("missing",)
    if path.is_symlink():
        return ("symlink", os.readlink(path))
    if path.is_dir():
        return ("dir", _snapshot(path))
    if path.is_file():
        return ("file", path.read_bytes())
    return ("other",)


def _make_fixture(base: Path, *, merge: bool = False, valid_log: bool = True):
    lib = base / "library"
    project = base / "project"
    lib.mkdir(parents=True)
    project.mkdir()

    old_folder = lib / OLD_GAME
    old_season = old_folder / "Season 01"
    old_season.mkdir(parents=True)
    old_clip = old_season / f"{OLD_GAME} S01E01 {OLD_GAME}.mp4"
    old_nfo = old_season / f"{OLD_GAME} S01E01 {OLD_GAME}.nfo"
    old_clip.write_bytes(b"synthetic video bytes")
    old_nfo.write_text(
        f"<title>{OLD_GAME}</title><showtitle>{OLD_GAME}</showtitle><episode>1</episode>",
        encoding="utf-8",
    )
    tvshow = old_folder / "tvshow.nfo"
    tvshow.write_text(f"<title>{OLD_GAME}</title>", encoding="utf-8")

    if merge:
        (lib / NEW_GAME).mkdir()
        second_clip = old_season / f"{OLD_GAME} S01E02 {OLD_GAME}.mp4"
        second_nfo = old_season / f"{OLD_GAME} S01E02 {OLD_GAME}.nfo"
        second_clip.write_bytes(b"synthetic second video")
        second_nfo.write_text(
            f"<title>{OLD_GAME}</title><showtitle>{OLD_GAME}</showtitle><episode>2</episode>",
            encoding="utf-8",
        )

    log_path = project / "processed.json"
    log_bytes = json.dumps(
        {
            "clip::31": {
                "filename": old_clip.name,
                "destination": str(old_clip),
                "processed_at": "2026-10-29T00:00:00",
            }
        },
        indent=4,
    ).encode("utf-8") + b"\n"
    log_path.write_bytes(log_bytes)

    return SimpleNamespace(
        base=base,
        lib=lib,
        project=project,
        log=log_path,
        log_bytes=log_bytes,
        old_folder=old_folder,
        new_folder=lib / NEW_GAME,
        old_season=old_season,
        old_clip=old_clip,
        old_nfo=old_nfo,
        tvshow=tvshow,
        config={"paths": {"library": str(lib), "processed_log": str(log_path)}},
    )


class R07BTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def assert_no_temp_files(self, *roots: Path):
        for root in roots:
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if path.is_file() and path.name.endswith(".tmp"):
                    self.fail(f"File temporaneo residuo: {path}")

    def assert_fixture_unchanged(self, fixture, before_lib, before_log):
        self.assertEqual(_snapshot(fixture.lib), before_lib)
        self.assertEqual(_path_state(fixture.log), before_log)
        self.assert_no_temp_files(fixture.base)

    def _run_main_fix(self, fixture, answer="s"):
        config_path = fixture.base / "config.yaml"
        config_path.write_text(
            "paths:\n"
            f"  library: {json.dumps(str(fixture.lib))}\n"
            f"  processed_log: {json.dumps(str(fixture.log))}\n",
            encoding="utf-8",
        )
        argv = [
            "clipper.py",
            "--config", str(config_path),
            "--processed-log", str(fixture.log),
            "--fix", OLD_GAME, NEW_GAME,
        ]
        with ExitStack() as stack:
            stack.enter_context(patch("sys.argv", argv))
            stack.enter_context(patch("builtins.input", return_value=answer))
            mock_poster = stack.enter_context(patch("clipper.download_game_poster"))
            mock_scan = stack.enter_context(patch("clipper.trigger_and_wait_scan", return_value=True))
            mock_refresh = stack.enter_context(patch("clipper.refresh_series_episodes", return_value=0))
            mock_cleanup = stack.enter_context(patch("clipper.cleanup_empty_seasons", return_value=0))
            with self.assertLogs("clipper", level="INFO") as captured:
                rc = clipper.main()
        return rc, "\n".join(captured.output), {
            "poster": mock_poster,
            "scan": mock_scan,
            "refresh": mock_refresh,
            "cleanup": mock_cleanup,
        }


class TestProcessedLogPreflight(R07BTestBase):
    def test_01_load_log_rejects_invalid_utf8_schema_and_symlink(self):
        invalid_utf8 = self.tmp / "invalid_utf8.json"
        invalid_utf8.write_bytes(b'{"entry": "\xff"}')
        with self.assertRaises(ProcessedLogError):
            _load_log(invalid_utf8)
        self.assertEqual(invalid_utf8.read_bytes(), b'{"entry": "\xff"}')

        invalid_schema = self.tmp / "invalid_schema.json"
        invalid_schema.write_text(
            json.dumps({"entry": {"destination": 123}}), encoding="utf-8"
        )
        before = invalid_schema.read_bytes()
        with self.assertRaises(ProcessedLogError):
            _load_log(invalid_schema)
        self.assertEqual(invalid_schema.read_bytes(), before)

        target = self.tmp / "target.json"
        target.write_text("{}", encoding="utf-8")
        symlink = self.tmp / "link.json"
        symlink.symlink_to(target)
        with self.assertRaises(ProcessedLogError):
            _load_log(symlink)

        dangling = self.tmp / "dangling.json"
        dangling.symlink_to(self.tmp / "missing.json")
        with self.assertRaises(ProcessedLogError):
            _load_log(dangling)

    def test_02_rename_and_merge_preflight_never_mutate_on_invalid_logs(self):
        cases = ("malformed_json", "invalid_utf8", "bad_schema", "nonregular", "permission")
        for operation in ("rename", "merge"):
            for case in cases:
                with self.subTest(operation=operation, case=case):
                    fixture = _make_fixture(self.tmp / f"{operation}-{case}", merge=(operation == "merge"))
                    before_lib = _snapshot(fixture.lib)

                    if case == "malformed_json":
                        fixture.log.write_bytes(b'{"truncated":')
                    elif case == "invalid_utf8":
                        fixture.log.write_bytes(b'{"entry": "\xff"}')
                    elif case == "bad_schema":
                        fixture.log.write_text(
                            json.dumps({"entry": {"destination": 123}}), encoding="utf-8"
                        )
                    elif case == "nonregular":
                        fixture.log.unlink()
                        fixture.log.mkdir()

                    expected_log = _path_state(fixture.log)
                    if case == "permission":
                        fixture.log.chmod(0)

                    try:
                        with self.assertRaises(ProcessedLogError):
                            fix_game_name(
                                OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                                config=fixture.config, explicit_log_path=fixture.log,
                            )
                    finally:
                        if case == "permission":
                            fixture.log.chmod(0o600)

                    self.assert_fixture_unchanged(fixture, before_lib, expected_log)


    def test_02a_log_update_is_bounded_to_the_selected_folder(self):
        fixture = _make_fixture(self.tmp / "log-path-boundary")
        sibling_destination = str(fixture.lib / f"{OLD_GAME} 2" / "clip.mp4")
        selected_destination = str(fixture.old_clip)
        data = {
            "selected": {"destination": selected_destination},
            "sibling_with_common_prefix": {"destination": sibling_destination},
            "without_destination": {"filename": "legacy.mp4"},
        }

        updated = _build_updated_log_data(data, fixture.old_folder, fixture.new_folder)

        self.assertIsNotNone(updated)
        self.assertTrue(updated["selected"]["destination"].startswith(str(fixture.new_folder)))
        self.assertEqual(updated["sibling_with_common_prefix"], data["sibling_with_common_prefix"])
        self.assertEqual(updated["without_destination"], data["without_destination"])


class TestTransactionFailureInjection(R07BTestBase):
    def test_03_rename_nfo_failure_after_replace_rolls_back_bytes(self):
        fixture = _make_fixture(self.tmp / "rename-nfo-after-replace")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_atomic = game_fixer._atomic_write_bytes
        fired = [False]

        def fail_after_replace(target, content):
            real_atomic(target, content)
            if target.name == "tvshow.nfo" and not fired[0]:
                fired[0] = True
                raise OSError("simulated post-replace failure")

        with patch.object(game_fixer, "_atomic_write_bytes", side_effect=fail_after_replace):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_04_rename_move_failure_rolls_back_prior_move_and_nfo(self):
        fixture = _make_fixture(self.tmp / "rename-move-failure")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_move = game_fixer.shutil.move
        calls = [0]

        def fail_second_move(src, dst):
            calls[0] += 1
            if calls[0] == 2:
                raise OSError("simulated second move failure")
            return real_move(src, dst)

        with patch.object(game_fixer.shutil, "move", side_effect=fail_second_move):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_05_rename_directory_failure_rolls_back_file_moves(self):
        fixture = _make_fixture(self.tmp / "rename-dir-failure")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_rename = Path.rename

        def fail_folder_rename(path_obj, target):
            if path_obj == fixture.old_folder and Path(target) == fixture.new_folder:
                raise OSError("simulated directory rename failure")
            return real_rename(path_obj, target)

        with patch.object(Path, "rename", fail_folder_rename):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_06_log_replace_after_success_is_rolled_back_byte_exact(self):
        fixture = _make_fixture(self.tmp / "rename-log-replace-after")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_replace = dedup_module.os.replace
        fired = [False]

        def fail_after_log_replace(src, dst):
            real_replace(src, dst)
            if Path(dst) == fixture.log and not fired[0]:
                fired[0] = True
                raise OSError("simulated replace-after failure")

        with patch.object(dedup_module.os, "replace", side_effect=fail_after_log_replace):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_07_log_fsync_failure_cleans_temp_and_rolls_back(self):
        fixture = _make_fixture(self.tmp / "rename-log-fsync")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_fsync = dedup_module.os.fsync
        calls = [0]

        def fail_log_fsync(fd):
            calls[0] += 1
            if calls[0] == 3:
                raise OSError("simulated fsync failure on log")
            return real_fsync(fd)

        with patch.object(dedup_module.os, "fsync", side_effect=fail_log_fsync):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_08_merge_move_failure_rolls_back_prior_move_and_created_dirs(self):
        fixture = _make_fixture(self.tmp / "merge-move-failure", merge=True)
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_move = game_fixer.shutil.move
        calls = [0]

        def fail_second_move(src, dst):
            calls[0] += 1
            if calls[0] == 2:
                raise OSError("simulated merge move failure")
            return real_move(src, dst)

        with patch.object(game_fixer.shutil, "move", side_effect=fail_second_move):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_09aa_merge_log_fsync_failure_cleans_temp_and_rolls_back(self):
        fixture = _make_fixture(self.tmp / "merge-log-fsync", merge=True)
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_fsync = dedup_module.os.fsync
        calls = [0]
        fired = [False]

        def fail_log_fsync(fd):
            calls[0] += 1
            if calls[0] == 3:
                fired[0] = True
                raise OSError("simulated merge fsync failure on log")
            return real_fsync(fd)

        with patch.object(dedup_module.os, "fsync", side_effect=fail_log_fsync):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(fired[0])
        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_09_merge_log_replace_after_success_rolls_back_all_moves(self):
        fixture = _make_fixture(self.tmp / "merge-log-replace-after", merge=True)
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_replace = dedup_module.os.replace
        fired = [False]

        def fail_after_log_replace(src, dst):
            real_replace(src, dst)
            if Path(dst) == fixture.log and not fired[0]:
                fired[0] = True
                raise OSError("simulated merge log replace-after failure")

        with patch.object(dedup_module.os, "replace", side_effect=fail_after_log_replace):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(fired[0])
        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_09a_merge_nfo_failure_after_replace_rolls_back_prior_move(self):
        fixture = _make_fixture(self.tmp / "merge-nfo-after", merge=True)
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_atomic = game_fixer._atomic_write_bytes
        fired = [False]

        def fail_after_merge_nfo_replace(target, content):
            real_atomic(target, content)
            if target.name == fixture.old_nfo.name and not fired[0]:
                fired[0] = True
                raise OSError("simulated merge NFO replace-after failure")

        with patch.object(game_fixer, "_atomic_write_bytes", side_effect=fail_after_merge_nfo_replace):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(fired[0])
        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_09b_merge_rejects_existing_destination_without_overwrite(self):
        fixture = _make_fixture(self.tmp / "merge-destination-collision", merge=True)
        collision = fixture.new_folder / "Season 01" / "Rematch S01E01 Rematch.mp4"
        collision.parent.mkdir()
        collision.write_bytes(b"pre-existing destination sentinel")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)

        with patch.object(game_fixer, "_next_episode_number", return_value=1):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertIn("Destinazione del move gia esistente", str(ctx.exception.primary))
        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)
        self.assertEqual(collision.read_bytes(), b"pre-existing destination sentinel")

    def test_09c_rename_rejects_existing_destination_and_rolls_back_nfo(self):
        fixture = _make_fixture(self.tmp / "rename-destination-collision")
        collision = fixture.old_season / "Rematch S01E01 Rematch.mp4"
        collision.write_bytes(b"pre-existing rename sentinel")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)

        with self.assertRaises(FixOperationError) as ctx:
            fix_game_name(
                OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                config=fixture.config, explicit_log_path=fixture.log,
            )

        self.assertIn("Destinazione del move gia esistente", str(ctx.exception.primary))
        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)
        self.assertEqual(collision.read_bytes(), b"pre-existing rename sentinel")

    def test_09d_move_that_mutates_then_raises_is_recovered(self):
        fixture = _make_fixture(self.tmp / "move-after-failure")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)
        real_move = game_fixer.shutil.move
        calls = [0]

        def move_then_fail_once(src, dst):
            calls[0] += 1
            result = real_move(src, dst)
            if calls[0] == 1:
                raise OSError("simulated failure after completed move")
            return result

        with patch.object(game_fixer.shutil, "move", side_effect=move_then_fail_once):
            with self.assertRaises(FixOperationError) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertTrue(ctx.exception.rollback_result.complete)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)

    def test_10_incomplete_rollback_is_explicit_and_preserves_log(self):
        fixture = _make_fixture(self.tmp / "rollback-incomplete", merge=True)
        before_log = _path_state(fixture.log)
        real_move = game_fixer.shutil.move
        calls = [0]

        def flaky_move(src, dst):
            calls[0] += 1
            if calls[0] == 1:
                return real_move(src, dst)
            if calls[0] == 2:
                raise OSError("simulated primary move failure")
            raise OSError("simulated rollback compensation failure")

        with patch.object(game_fixer.shutil, "move", side_effect=flaky_move):
            with self.assertRaises(FixRollbackIncomplete) as ctx:
                fix_game_name(
                    OLD_GAME, NEW_GAME, fixture.lib, fixture.project,
                    config=fixture.config, explicit_log_path=fixture.log,
                )

        self.assertFalse(ctx.exception.rollback_result.complete)
        self.assertEqual(_path_state(fixture.log), before_log)
        self.assert_no_temp_files(fixture.base)
        # Lo stato non viene falsamente dichiarato ripristinato: almeno un file
        # sintetico resta nella nuova destinazione.
        self.assertTrue(any(path.is_file() for path in fixture.new_folder.rglob("*")))


class TestCliFixFlow(R07BTestBase):
    def test_11_cli_cancel_restores_exact_state(self):
        fixture = _make_fixture(self.tmp / "cli-cancel")
        before_lib = _snapshot(fixture.lib)
        before_log = _path_state(fixture.log)

        rc, output, mocks = self._run_main_fix(fixture, answer="n")

        self.assertEqual(rc, 0)
        self.assertIn("Annullato — ripristino eseguito.", output)
        self.assert_fixture_unchanged(fixture, before_lib, before_log)
        mocks["poster"].assert_not_called()
        mocks["scan"].assert_not_called()

    def test_12_cli_confirm_commits_rename_and_log_update(self):
        fixture = _make_fixture(self.tmp / "cli-confirm")
        rc, output, mocks = self._run_main_fix(fixture, answer="s")

        self.assertEqual(rc, 0)
        self.assertIn("Confermato.", output)
        self.assertTrue(fixture.new_folder.is_dir())
        self.assertFalse(fixture.old_folder.exists())
        updated = json.loads(fixture.log.read_text(encoding="utf-8"))
        destination = updated["clip::31"]["destination"]
        self.assertTrue(destination.startswith(str(fixture.new_folder)))
        mocks["poster"].assert_called_once()
        mocks["scan"].assert_called_once()
        self.assert_no_temp_files(fixture.base)

    def test_13_cli_incomplete_rollback_exits_nonzero_and_stops(self):
        fixture = _make_fixture(self.tmp / "cli-rollback-incomplete", merge=True)
        real_move = game_fixer.shutil.move
        calls = [0]

        def flaky_move(src, dst):
            calls[0] += 1
            if calls[0] == 1:
                return real_move(src, dst)
            if calls[0] == 2:
                raise OSError("simulated primary failure")
            raise OSError("simulated rollback failure")

        with patch.object(game_fixer.shutil, "move", side_effect=flaky_move):
            rc, output, mocks = self._run_main_fix(fixture, answer="s")

        self.assertNotEqual(rc, 0)
        self.assertIn("ROLLBACK_INCOMPLETE / MANUAL_RECOVERY_REQUIRED", output)
        self.assertNotIn("Annullato — ripristino eseguito.", output)
        mocks["scan"].assert_not_called()

    def test_14_cli_commit_cleanup_failure_is_not_reported_as_success(self):
        fixture = _make_fixture(self.tmp / "cli-commit-cleanup", merge=True)

        with patch.object(game_fixer.shutil, "rmtree", side_effect=OSError("simulated cleanup failure")):
            rc, output, mocks = self._run_main_fix(fixture, answer="s")

        self.assertNotEqual(rc, 0)
        self.assertIn("COMMIT_INCOMPLETE / MANUAL_RECOVERY_REQUIRED", output)
        self.assertNotIn("Confermato.", output)
        mocks["scan"].assert_not_called()
        self.assert_no_temp_files(fixture.base)


if __name__ == "__main__":
    unittest.main()
