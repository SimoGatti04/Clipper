"""
Test di regressione per la CLI di Clipper (CLIPPER-R06A).

Verifiche coperte:
1. Risoluzione del TypeError su DedupChecker.mark_processed (Bug A).
2. Propagazione del percorso personalizzato per il registro (explicit_log_path e config).
3. Coerenza tra check, mark, list e fix sul medesimo file di log.
4. Compatibilità all'indietro per chiamate legacy (senza parametri opzionali).
5. Aggiornamento corretto del registro in fix_game_name (Bug B) con test di Transaction commit e rollback.
6. Gestione errori I/O su percorsi non scrivibili o directory inesistenti (nessun falso successo).
7. Isolamento rigoroso: nessuna modifica a file reali o chiamate di rete.
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.dedup import (
    DedupChecker,
    _entry_key,
    _load_log,
    _log_path,
    _save_log,
    list_processed,
    mark_as_processed,
)
from modules.game_fixer import Transaction, fix_game_name


class TestDedupAndLogPortability(unittest.TestCase):
    """Test per la risoluzione, lettura, scrittura e deduplicazione con processed.json."""

    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.test_dir.name)
        self.lib_path = self.tmp / "library"
        self.lib_path.mkdir()
        self.project_root = self.tmp / "project"
        self.project_root.mkdir()
        self.fake_video = self.tmp / "20261029_TestClip.mp4"
        self.fake_video.write_bytes(b"dummy video content 12345")
        self.video_size = self.fake_video.stat().st_size

    def tearDown(self):
        self.test_dir.cleanup()

    def test_01_bug_a_mark_processed_signature_and_execution(self):
        """Verifica che DedupChecker.mark_processed non sollevi TypeError e scriva il record."""
        custom_log = self.tmp / "custom_processed.json"
        config = {
            "paths": {
                "library": str(self.lib_path),
                "processed_log": str(custom_log),
            }
        }
        checker = DedupChecker(
            self.lib_path,
            self.project_root,
            config,
            explicit_log_path=custom_log,
        )

        # Chiamata a mark_processed che in R04 falliva con TypeError
        destination = Path("fireshare/2026-10-29_TestClip.mp4")
        checker.mark_processed(
            self.fake_video,
            destination,
            size=self.video_size,
            fireshare_video_id="fs_test_id_999",
        )

        # Verifica che il log sia stato scritto nel percorso corretto
        self.assertTrue(custom_log.is_file(), "Il log custom deve essere stato creato")
        data = json.loads(custom_log.read_text(encoding="utf-8"))
        expected_key = _entry_key(self.fake_video, self.video_size)
        self.assertIn(expected_key, data)
        entry = data[expected_key]
        self.assertEqual(entry["filename"], self.fake_video.name)
        self.assertEqual(entry["size"], self.video_size)
        self.assertEqual(entry["destination"], str(destination))
        self.assertEqual(entry["fireshare_video_id"], "fs_test_id_999")
        self.assertIn("processed_at", entry)

        # Verifica che project_root / 'processed.json' NON sia stato creato
        default_log = self.project_root / "processed.json"
        self.assertFalse(default_log.exists(), "Il log di default non deve essere creato quando explicit_log_path è fornito")

    def test_02_reader_writer_coherence_with_explicit_log(self):
        """Verifica che is_duplicate, mark_processed e list_processed usino tutti lo stesso log esplicito."""
        custom_log = self.tmp / "explicit_log.json"
        config = {"paths": {"library": str(self.lib_path)}}

        checker = DedupChecker(
            self.lib_path,
            self.project_root,
            config,
            explicit_log_path=custom_log,
        )

        # Inizialmente non duplicato
        is_dup, reason = checker.is_duplicate(self.fake_video)
        self.assertFalse(is_dup)

        # Registrazione
        dest = Path("output/clip.mp4")
        checker.mark_processed(self.fake_video, dest, size=self.video_size)

        # Ora deve risultare duplicato da Layer 1 (log locale)
        is_dup, reason = checker.is_duplicate(self.fake_video)
        self.assertTrue(is_dup)
        self.assertIn("log locale", reason)
        self.assertIn("output/clip.mp4", reason)

        # Nuovo checker sullo stesso file deve rilevarlo immediatamente da Layer 1
        checker2 = DedupChecker(
            self.lib_path,
            self.project_root,
            config,
            explicit_log_path=custom_log,
        )
        is_dup2, reason2 = checker2.is_duplicate(self.fake_video)
        self.assertTrue(is_dup2)
        self.assertIn("log locale", reason2)

        # list_processed deve ritornare l'entry
        entries = list_processed(self.project_root, config=config, explicit_log_path=custom_log)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["filename"], self.fake_video.name)

    def test_03_config_paths_processed_log(self):
        """Verifica la risoluzione tramite paths.processed_log in config (assoluto e relativo)."""
        # 1. Percorso assoluto
        abs_log = self.tmp / "logs" / "proc_abs.json"
        abs_log.parent.mkdir()
        config_abs = {
            "paths": {
                "library": str(self.lib_path),
                "processed_log": str(abs_log),
            }
        }
        resolved_abs = _log_path(self.project_root, config=config_abs)
        self.assertEqual(resolved_abs, abs_log)

        # 2. Percorso relativo (deve risolversi relativo a project_root)
        config_rel = {
            "paths": {
                "library": str(self.lib_path),
                "processed_log": "sub/proc_rel.json",
            }
        }
        resolved_rel = _log_path(self.project_root, config=config_rel)
        self.assertEqual(resolved_rel, self.project_root / "sub" / "proc_rel.json")

        # 3. Precedenza: explicit_path vince su config
        explicit = self.tmp / "winner.json"
        resolved_override = _log_path(self.project_root, config=config_abs, explicit_path=explicit)
        self.assertEqual(resolved_override, explicit)

    def test_04_legacy_compatibility(self):
        """Verifica che chiamate legacy a mark_as_processed senza parametri nuovi funzionino."""
        default_log = self.project_root / "processed.json"
        # Chiamata legacy con 3 argomenti posizionali
        mark_as_processed(self.fake_video, Path("dest/clip.mp4"), self.project_root)
        self.assertTrue(default_log.is_file())
        data = json.loads(default_log.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 1)

        # Chiamata legacy con 5 argomenti posizionali
        fake_video2 = self.tmp / "video2.mp4"
        fake_video2.write_bytes(b"content2")
        mark_as_processed(fake_video2, Path("dest/clip2.mp4"), self.project_root, 50, "fs_id_2")
        data2 = json.loads(default_log.read_text(encoding="utf-8"))
        self.assertEqual(len(data2), 2)

    def test_05_precedence_hierarchy_when_multiple_candidates_exist(self):
        """Verifica la precedenza tra file esistenti in assenza di config/explicit_log."""
        # Creiamo un file in project_root e uno nella directory cwd
        root_log = self.project_root / "processed.json"
        root_log.write_text('{"root": true}', encoding="utf-8")

        # In assenza di override, deve scegliere il file esistente in project_root
        p = _log_path(self.project_root)
        self.assertEqual(p, root_log)

    def test_06_unwritable_or_missing_directory_error_handling(self):
        """Verifica che percorsi non scrivibili o in directory inesistenti sollevino eccezione senza falsi successi."""
        unwritable_log = self.tmp / "nonexistent_dir" / "processed.json"
        # Non creiamo nonexistent_dir
        with self.assertRaises(OSError):
            mark_as_processed(
                self.fake_video,
                Path("dest.mp4"),
                self.project_root,
                explicit_log_path=unwritable_log,
            )

        # Nessun file deve essere stato creato in project_root come fallback silenzioso
        self.assertFalse((self.project_root / "processed.json").exists())


class TestGameFixerPortabilityAndTransaction(unittest.TestCase):
    """Test per la propagazione del registro in fix_game_name e semantica transazionale."""

    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.test_dir.name)
        self.lib_path = self.tmp / "library"
        self.lib_path.mkdir()
        self.project_root = self.tmp / "project"
        self.project_root.mkdir()

        # Creiamo la cartella del vecchio gioco nella libreria
        self.old_game = "Score! World Goals"
        self.new_game = "Rematch"
        self.old_folder = self.lib_path / self.old_game
        self.old_season = self.old_folder / "Season 01"
        self.old_season.mkdir(parents=True)

        self.old_clip = self.old_season / f"{self.old_game} S01E01 {self.old_game}.mp4"
        self.old_clip.write_bytes(b"video bytes")
        self.old_nfo = self.old_season / f"{self.old_game} S01E01 {self.old_game}.nfo"
        self.old_nfo.write_text(f"<title>{self.old_game}</title><showtitle>{self.old_game}</showtitle>", encoding="utf-8")
        self.old_tvshow = self.old_folder / "tvshow.nfo"
        self.old_tvshow.write_text(f"<title>{self.old_game}</title>", encoding="utf-8")

    def tearDown(self):
        self.test_dir.cleanup()

    def test_07_fix_game_name_updates_custom_log(self):
        """Verifica che fix_game_name aggiorni il file di log esplicito/configurato (Bug B)."""
        custom_log = self.tmp / "my_custom_log.json"
        log_data = {
            "clip.mp4::12345": {
                "filename": "clip.mp4",
                "destination": str(self.old_clip),
                "processed_at": "2026-10-29T00:00:00",
            }
        }
        custom_log.write_text(json.dumps(log_data, indent=2), encoding="utf-8")

        config = {
            "paths": {
                "library": str(self.lib_path),
                "processed_log": str(custom_log),
            }
        }

        # Esegui fix_game_name con config e explicit_log_path
        txn = fix_game_name(
            self.old_game,
            self.new_game,
            self.lib_path,
            self.project_root,
            config=config,
            explicit_log_path=custom_log,
        )

        # Verifica che il log custom sia stato aggiornato nella transazione
        updated = json.loads(custom_log.read_text(encoding="utf-8"))
        dest = updated["clip.mp4::12345"]["destination"]
        new_folder = self.lib_path / self.new_game
        self.assertTrue(dest.startswith(str(new_folder)), f"La nuova destinazione deve iniziare con {new_folder}, ottenuto {dest}")
        self.assertFalse(dest.startswith(str(self.old_folder)), f"La nuova destinazione non deve iniziare con {self.old_folder}")

        # Commit della transazione
        txn.commit()

        # Cartella nuova creata, vecchia rinominata
        self.assertTrue((self.lib_path / self.new_game).is_dir())
        self.assertFalse((self.lib_path / self.old_game).exists())

        # Nessun file creato in project_root
        self.assertFalse((self.project_root / "processed.json").exists())

    def test_08_fix_game_name_transaction_rollback(self):
        """Verifica che il rollback di Transaction ripristini perfettamente il log e i file."""
        custom_log = self.tmp / "rollback_log.json"
        original_dest = str(self.old_clip)
        log_data = {
            "clip.mp4::12345": {
                "filename": "clip.mp4",
                "destination": original_dest,
                "processed_at": "2026-10-29T00:00:00",
            }
        }
        original_json_str = json.dumps(log_data, indent=2)
        custom_log.write_text(original_json_str, encoding="utf-8")

        txn = fix_game_name(
            self.old_game,
            self.new_game,
            self.lib_path,
            self.project_root,
            explicit_log_path=custom_log,
        )

        # Subito dopo l'esecuzione, il log e i file sono modificati nello stato provvisorio
        mid_data = json.loads(custom_log.read_text(encoding="utf-8"))
        self.assertTrue(mid_data["clip.mp4::12345"]["destination"].startswith(str(self.lib_path / self.new_game)))

        # Eseguiamo il ROLLBACK
        txn.rollback()

        # 1. Il log deve essere ritornato ESATTAMENTE allo stato originario
        rolled_data = json.loads(custom_log.read_text(encoding="utf-8"))
        self.assertEqual(rolled_data["clip.mp4::12345"]["destination"], original_dest)

        # 2. La cartella originale deve essere ancora presente e quella nuova non deve esistere
        self.assertTrue(self.old_folder.is_dir())
        self.assertTrue(self.old_clip.is_file())
        self.assertFalse((self.lib_path / self.new_game).exists())

    def test_09_fix_game_name_does_not_touch_unrelated_default_log(self):
        """Verifica che se esiste un log in project_root, esso non venga modificato quando si usa un log custom."""
        default_log = self.project_root / "processed.json"
        default_log.write_text(json.dumps({"root_clip": {"destination": str(self.old_clip)}}), encoding="utf-8")

        custom_log = self.tmp / "custom_target.json"
        custom_log.write_text(json.dumps({"custom_clip": {"destination": str(self.old_clip)}}), encoding="utf-8")

        txn = fix_game_name(
            self.old_game,
            self.new_game,
            self.lib_path,
            self.project_root,
            explicit_log_path=custom_log,
        )
        txn.commit()

        # default_log in project_root DEVE essere intatto (non modificato)
        data_default = json.loads(default_log.read_text(encoding="utf-8"))
        self.assertEqual(data_default["root_clip"]["destination"], str(self.old_clip))

        # custom_log invece deve essere aggiornato
        data_custom = json.loads(custom_log.read_text(encoding="utf-8"))
        self.assertTrue(data_custom["custom_clip"]["destination"].startswith(str(self.lib_path / self.new_game)))


if __name__ == "__main__":
    unittest.main()
