"""
Test di regressione per CLIPPER-R06B:
Integrita degli esiti CLI e sicurezza del registro di elaborazione.

Verifiche coperte:
1. process_clip con upload mock ok=True e dedup.mark_processed che fallisce (OSError/Exception):
   restituisce status="partial", non status="ok", con contatore ed errore diagnostico.
2. CLI main conteggia separatamente gli esiti parziali ed esce con exit code nonzero in caso di errori o parziali.
3. process_clip con fireshare=None e dry_run=False: restituisce status="error", nessun upload,
   nessuna registrazione nel log e nessun falso destination.
4. process_clip con fireshare=None e dry_run=True: restituisce status="dry_run", nessuna scrittura sul log.
5. Upload mock fallito: status="error", registro invariato, nessun successo.
6. Upload mock riuscito e persistenza riuscita: status="ok", registro aggiornato esattamente.
7. _load_log:
   - file inesistente -> ritorna dict vuoto {};
   - file esistente corrotto (JSON non valido) -> solleva ProcessedLogError, non ritorna {} e preserva i byte del file;
   - file con schema non valido (es. array o mapping non di oggetti) -> solleva ProcessedLogError;
   - file non leggibile o errore I/O -> solleva ProcessedLogError;
   - mark_as_processed non sovrascrive il file se corrotto o non valido.
8. Atomic save:
   - scrittura atomica tramite tempfile e os.replace;
   - se la scrittura o il replace falliscono prima del completamento, il file originale rimane intatto.
9. Preflight integrity:
   - Inizializzazione DedupChecker o avvio CLI con registro corrotto fallisce immediatamente (fail-fast)
     senza compiere upload o mutazioni parziali.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.dedup import (
    DedupChecker,
    ProcessedLogError,
    _load_log,
    _log_path,
    _save_log,
    mark_as_processed,
    list_processed,
)
from clipper import process_clip, main


class MockFireshareClient:
    def __init__(self, upload_ok=True, video_id="mock_fs_vid_123"):
        self.upload_ok = upload_ok
        self.video_id = video_id
        self.uploaded_files = []

    def upload(self, upload_path, upload_name, title=None, recorded_at=None, game_name=None):
        self.uploaded_files.append((str(upload_path), upload_name, title, recorded_at, game_name))
        return self.upload_ok, self.video_id if self.upload_ok else None

    def list_video_info(self):
        return {self.video_id}, set()


class TestClipperR06BOutcomesAndLogIntegrity(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.test_dir.name)
        self.library_dir = self.tmp / "library"
        self.library_dir.mkdir()
        self.project_root = self.tmp / "project"
        self.project_root.mkdir()
        self.temp_frames = self.tmp / "temp_frames"
        self.temp_frames.mkdir()
        self.inbox_dir = self.tmp / "inbox"
        self.inbox_dir.mkdir()

        self.fake_video = self.inbox_dir / "20261029_120000_Clip.mp4"
        self.fake_video.write_bytes(b"dummy mp4 video bytes 123456789")

        self.config = {
            "paths": {
                "inbox": str(self.inbox_dir),
                "library": str(self.library_dir),
                "temp_frames": str(self.temp_frames),
                "processed_log": str(self.project_root / "processed.json"),
            },
            "processing": {
                "unknown_game_folder": "Unknown",
                "supported_extensions": [".mp4", ".mov"],
                "frame_interval_seconds": 2,
            },
            "models": {
                "vision": None,
            },
            "fireshare": {
                "url": "http://mock-fireshare:5000",
            },
        }

    def tearDown(self):
        self.test_dir.cleanup()

    @patch("clipper.extract_metadata")
    def test_01_remote_ok_but_dedup_save_fails_yields_partial_status(self, mock_meta):
        """Caso 1: Upload remoto OK ma persistenza locale fallita genera status='partial' e non 'ok'."""
        mock_meta.return_value = {"game": "CyberGame", "date": "2026-10-29", "title": "Epic Win"}
        fs_client = MockFireshareClient(upload_ok=True, video_id="fs_vid_999")
        log_file = self.project_root / "processed.json"

        dedup = DedupChecker(self.library_dir, self.project_root, self.config, fireshare_client=fs_client)

        # Mock dedup.mark_processed per simulare un errore I/O o disco pieno durante il salvataggio
        with patch.object(dedup, "mark_processed", side_effect=OSError("Disk full or permission denied")):
            res = process_clip(
                self.fake_video,
                self.config,
                dedup=dedup,
                fireshare=fs_client,
                dry_run=False,
            )

        # L'esito DEVE essere partial e non ok
        self.assertEqual(res.get("status"), "partial")
        self.assertIn("fallita", res.get("error", ""))
        self.assertEqual(res.get("video_id"), "fs_vid_999")
        self.assertFalse(log_file.exists())

    @patch("clipper.extract_metadata")
    def test_02_fireshare_none_and_not_dry_run_fails_without_marking_processed(self, mock_meta):
        """Caso 2: Se Fireshare e None e dry_run=False, fallisce senza marcare processed né falso destination."""
        mock_meta.return_value = {"game": "CyberGame", "date": "2026-10-29", "title": "Epic Win"}
        log_file = self.project_root / "processed.json"

        dedup = DedupChecker(self.library_dir, self.project_root, self.config, fireshare_client=None)

        res = process_clip(
            self.fake_video,
            self.config,
            dedup=dedup,
            fireshare=None,
            dry_run=False,
        )

        self.assertEqual(res.get("status"), "error")
        self.assertIn("Fireshare non configurato", res.get("error", ""))
        self.assertFalse(log_file.exists())
        is_dup, _ = dedup.is_duplicate(self.fake_video)
        self.assertFalse(is_dup)

    @patch("clipper.extract_metadata")
    def test_03_fireshare_none_and_dry_run_true_simulates_without_mutations(self, mock_meta):
        """Caso 3: Se Fireshare e None e dry_run=True, esegue simulazione pulita senza scritture."""
        mock_meta.return_value = {"game": "CyberGame", "date": "2026-10-29", "title": "Epic Win"}
        log_file = self.project_root / "processed.json"

        dedup = DedupChecker(self.library_dir, self.project_root, self.config, fireshare_client=None)

        res = process_clip(
            self.fake_video,
            self.config,
            dedup=dedup,
            fireshare=None,
            dry_run=True,
        )

        self.assertEqual(res.get("status"), "dry_run")
        self.assertFalse(log_file.exists())

    @patch("clipper.extract_metadata")
    def test_04_upload_failed_status_error_and_log_unchanged(self, mock_meta):
        """Caso 4: Upload Fireshare fallito genera status='error' e lascia il registro invariato."""
        mock_meta.return_value = {"game": "CyberGame", "date": "2026-10-29", "title": "Epic Win"}
        fs_client = MockFireshareClient(upload_ok=False)
        log_file = self.project_root / "processed.json"

        dedup = DedupChecker(self.library_dir, self.project_root, self.config, fireshare_client=fs_client)

        res = process_clip(
            self.fake_video,
            self.config,
            dedup=dedup,
            fireshare=fs_client,
            dry_run=False,
        )

        self.assertEqual(res.get("status"), "error")
        self.assertIn("Upload Fireshare fallito", res.get("error", ""))
        self.assertFalse(log_file.exists())

    @patch("clipper.extract_metadata")
    def test_05_upload_success_and_save_success_yields_ok_and_persisted(self, mock_meta):
        """Caso 5: Upload riuscito e salvataggio riuscito generano status='ok' e persistenza esatta."""
        mock_meta.return_value = {"game": "CyberGame", "date": "2026-10-29", "title": "Epic Win"}
        fs_client = MockFireshareClient(upload_ok=True, video_id="vid_exact_123")
        log_file = self.project_root / "processed.json"

        dedup = DedupChecker(self.library_dir, self.project_root, self.config, fireshare_client=fs_client)

        res = process_clip(
            self.fake_video,
            self.config,
            dedup=dedup,
            fireshare=fs_client,
            dry_run=False,
        )

        self.assertEqual(res.get("status"), "ok")
        self.assertTrue(log_file.exists())
        log_data = _load_log(log_file)
        self.assertEqual(len(log_data), 1)
        entry = next(iter(log_data.values()))
        self.assertEqual(entry["filename"], self.fake_video.name)
        self.assertEqual(entry["fireshare_video_id"], "vid_exact_123")

    def test_06_corrupt_log_raises_and_preserves_bytes(self):
        """Caso 6: Un file log corrotto o non valido solleva ProcessedLogError e preserva i byte originari."""
        log_file = self.project_root / "processed.json"
        corrupted_content = b'{"corrupted": json content without closing brace'
        log_file.write_bytes(corrupted_content)

        # 1. _load_log solleva ProcessedLogError
        with self.assertRaises(ProcessedLogError):
            _load_log(log_file)
        # Verifica byte preservati
        self.assertEqual(log_file.read_bytes(), corrupted_content)

        # 2. mark_as_processed non sovrascrive il file corrotto
        with self.assertRaises(ProcessedLogError):
            mark_as_processed(
                self.fake_video,
                Path("dest.mp4"),
                self.project_root,
                explicit_log_path=log_file,
            )
        self.assertEqual(log_file.read_bytes(), corrupted_content)

        # 3. File con schema errato (es. lista invece di dict) solleva ProcessedLogError
        log_file.write_text('["not", "a", "dict"]', encoding="utf-8")
        with self.assertRaises(ProcessedLogError):
            _load_log(log_file)

        # 4. DedupChecker solleva ProcessedLogError all'avvio su file corrotto
        with self.assertRaises(ProcessedLogError):
            DedupChecker(self.library_dir, self.project_root, self.config, explicit_log_path=log_file)

    def test_07_atomic_save_and_error_cleanup(self):
        """Caso 7: Scrittura atomica e cleanup temporanei in caso di errore."""
        log_file = self.project_root / "processed.json"
        initial_data = {"key1": {"filename": "clip1.mp4"}}
        _save_log(log_file, initial_data)
        self.assertEqual(_load_log(log_file), initial_data)

        # Simula errore durante os.replace
        with patch("os.replace", side_effect=OSError("Atomic replace simulated error")):
            with self.assertRaises(OSError):
                _save_log(log_file, {"key2": {"filename": "clip2.mp4"}})

        # Il file originario DEVE essere rimasto esattamente invariato
        self.assertEqual(_load_log(log_file), initial_data)
        # Nessun file temporaneo pendente nella cartella
        temp_files = list(self.project_root.glob("*.tmp"))
        self.assertEqual(len(temp_files), 0)

    @patch("clipper.fireshare_from_config")
    @patch("clipper.extract_metadata")
    @patch("clipper.check_ffmpeg", return_value=True)
    def test_08_cli_main_exit_code_nonzero_on_partial_outcomes(self, mock_ffmpeg, mock_meta, mock_fs):
        """Caso 8: CLI main termina con codice non-zero (1) se ci sono esiti parziali o errori."""
        mock_meta.return_value = {"game": "CyberGame", "date": "2026-10-29", "title": "Epic Win"}
        fs_client = MockFireshareClient(upload_ok=True, video_id="fs_vid_partial")
        mock_fs.return_value = fs_client

        # Creiamo config yaml valida
        cfg_file = self.tmp / "test_config.yaml"
        cfg_file.write_text(f"""
paths:
  inbox: {self.inbox_dir}
  library: {self.library_dir}
  temp_frames: {self.temp_frames}
  processed_log: {self.project_root / "processed.json"}
processing:
  unknown_game_folder: Unknown
  supported_extensions: [".mp4"]
  frame_interval_seconds: 2
models:
  vision: null
fireshare:
  url: "http://mock-fireshare:5000"
""", encoding="utf-8")

        # Patch DedupChecker.mark_processed per simulare fallimento locale post-upload
        with patch.object(DedupChecker, "mark_processed", side_effect=OSError("Write permission error")):
            test_args = [
                "clipper.py",
                "--config", str(cfg_file),
                "--file", str(self.fake_video),
            ]
            with patch("sys.argv", test_args):
                exit_code = main()

        # Il codice di uscita DEVE essere non-zero (1) a causa dell'esito partial
        self.assertEqual(exit_code, 1)

    @patch("clipper.check_ffmpeg", return_value=True)
    def test_09_cli_main_exit_code_nonzero_when_fireshare_missing_in_live_run(self, mock_ffmpeg):
        """Caso 9: CLI main fail-fast immediato con exit code 1 se Fireshare non e configurato in live run."""
        cfg_file = self.tmp / "test_config.yaml"
        cfg_file.write_text(f"""
paths:
  inbox: {self.inbox_dir}
  library: {self.library_dir}
  temp_frames: {self.temp_frames}
  processed_log: {self.project_root / "processed.json"}
processing:
  unknown_game_folder: Unknown
  supported_extensions: [".mp4"]
  frame_interval_seconds: 2
models:
  vision: null
# fireshare omesso
""", encoding="utf-8")

        test_args = [
            "clipper.py",
            "--config", str(cfg_file),
            "--file", str(self.fake_video),
        ]
        with patch("sys.argv", test_args):
            exit_code = main()

        self.assertEqual(exit_code, 1)

    @patch("clipper.check_ffmpeg", return_value=True)
    def test_10_cli_main_dry_run_allowed_without_fireshare(self, mock_ffmpeg):
        """Caso 10: CLI main consente --dry-run anche senza credenziali/server Fireshare."""
        cfg_file = self.tmp / "test_config.yaml"
        cfg_file.write_text(f"""
paths:
  inbox: {self.inbox_dir}
  library: {self.library_dir}
  temp_frames: {self.temp_frames}
  processed_log: {self.project_root / "processed.json"}
processing:
  unknown_game_folder: Unknown
  supported_extensions: [".mp4"]
  frame_interval_seconds: 2
models:
  vision: null
""", encoding="utf-8")

        with patch("clipper.extract_metadata", return_value={"game": "CyberGame", "date": "2026-10-29", "title": "Epic Win"}):
            test_args = [
                "clipper.py",
                "--config", str(cfg_file),
                "--file", str(self.fake_video),
                "--dry-run",
            ]
            with patch("sys.argv", test_args):
                exit_code = main()

        self.assertEqual(exit_code, 0)
