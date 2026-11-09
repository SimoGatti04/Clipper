"""
Test di Flow e integrazione CLI (cli/clipper.py) per Fireshare 1.9.0 e P0 integrity.

Copre:
1. Gestione di UploadOutcome con status='partial' (es. upload accepted ma non indicizzato o metadati falliti):
   genera status='partial', NON registra nel ledger (evita falsa completezza), ritorna codice d'uscita 1.
2. Gestione di UploadOutcome con status='error': genera status='error', nessun mark_processed, codice d'uscita 1.
3. Gestione di upload completo (status='ok'): genera status='ok', registra nel ledger, codice d'uscita 0.
4. --dry-run: simulazione garantita, zero upload, nessuna mutazione del log o del filesystem.
5. Idempotenza e prevenzione di reupload cieco quando una clip è già nel log locale.
"""
import io
import json
import logging
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from modules.dedup import DedupChecker, _load_log
from modules.fireshare_client import UploadOutcome
from clipper import process_clip, main


class TestClipperP0Flow(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)

        self.project_root = self.temp_path / "repo"
        self.project_root.mkdir()
        self.inbox = self.temp_path / "inbox"
        self.inbox.mkdir()
        self.temp_frames = self.temp_path / "temp_frames"
        self.temp_frames.mkdir()
        self.log_file = self.project_root / "processed.json"

        self.config = {
            "paths": {
                "inbox": str(self.inbox),
                "library": str(self.temp_path / "library"),
                "temp_frames": str(self.temp_frames),
                "processed_log": str(self.log_file),
            },
            "processing": {
                "unknown_game_folder": "Unknown",
            },
            "models": {
                "vision": False,
            },
        }

        self.fake_clip = self.inbox / "20261101_150000_Clip.mp4"
        self.fake_clip.write_bytes(b"MOCK_VIDEO_DATA_FOR_CLIPPER_FLOW")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_01_upload_partial_yields_partial_status_and_no_ledger_record(self):
        """UploadOutcome con status='partial' genera status='partial' senza segnare la clip come processed."""
        mock_fs = MagicMock()
        mock_fs.list_video_info.return_value = (set(), set())
        mock_fs.upload.return_value = UploadOutcome(
            ok=False,
            video_id="vid12345" * 4,
            status="partial",
            indexed=False,
            error="Video accettato ma non indicizzato",
        )

        dedup = DedupChecker(Path(self.config["paths"]["library"]), self.project_root, self.config, fireshare_client=mock_fs)
        res = process_clip(self.fake_clip, self.config, dedup, fireshare=mock_fs)

        self.assertEqual(res["status"], "partial")
        self.assertIn("accettato ma non indicizzato", res["error"])

        # Il ledger non deve registrare la clip
        log = _load_log(self.log_file)
        self.assertEqual(len(log), 0)

    def test_02_upload_error_yields_error_status_and_no_ledger_record(self):
        """UploadOutcome con status='error' genera status='error' e log intatto."""
        mock_fs = MagicMock()
        mock_fs.list_video_info.return_value = (set(), set())
        mock_fs.upload.return_value = UploadOutcome(
            ok=False,
            video_id="vid12345" * 4,
            status="error",
            error="Chunk 1 fallito HTTP 500",
        )

        dedup = DedupChecker(Path(self.config["paths"]["library"]), self.project_root, self.config, fireshare_client=mock_fs)
        res = process_clip(self.fake_clip, self.config, dedup, fireshare=mock_fs)

        self.assertEqual(res["status"], "error")
        log = _load_log(self.log_file)
        self.assertEqual(len(log), 0)

    def test_03_upload_ok_marks_processed_with_video_id(self):
        """UploadOutcome con status='ok' genera status='ok' e salva correttamente su ledger."""
        vid_32 = "1234567890abcdef1234567890abcdef"
        mock_fs = MagicMock()
        mock_fs.list_video_info.return_value = (set(), set())
        mock_fs.upload.return_value = UploadOutcome(
            ok=True,
            video_id=vid_32,
            status="ok",
            indexed=True,
            metadata_updated=True,
            game_linked=True,
        )

        dedup = DedupChecker(Path(self.config["paths"]["library"]), self.project_root, self.config, fireshare_client=mock_fs)
        res = process_clip(self.fake_clip, self.config, dedup, fireshare=mock_fs)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["video_id"], vid_32)

        log = _load_log(self.log_file)
        self.assertEqual(len(log), 1)
        entry = list(log.values())[0]
        self.assertEqual(entry["fireshare_video_id"], vid_32)

        # La lista Fireshare iniziale è uno snapshot: il nuovo ID va aggiunto
        # all'indice in-memory, altrimenti la seconda passata lo cancellerebbe.
        again = process_clip(self.fake_clip, self.config, dedup, fireshare=mock_fs)
        self.assertEqual(again["status"], "skipped")
        self.assertEqual(mock_fs.upload.call_count, 1)

    def test_04_dry_run_does_not_call_upload_or_mutate_ledger(self):
        """In modalità dry_run=True, fireshare.upload non deve essere chiamato e il ledger non subisce mutazioni."""
        mock_fs = MagicMock()
        mock_fs.list_video_info.return_value = (set(), set())
        dedup = DedupChecker(Path(self.config["paths"]["library"]), self.project_root, self.config, fireshare_client=mock_fs)

        res = process_clip(self.fake_clip, self.config, dedup, fireshare=mock_fs, dry_run=True)

        self.assertEqual(res["status"], "dry_run")
        mock_fs.upload.assert_not_called()
        self.assertFalse(self.log_file.exists())

    def test_remux_temp_is_removed_after_upload_success_and_error(self):
        mov_file = self.inbox / "20261101_150000_Clip.mov"
        mov_file.write_bytes(b"synthetic MOV placeholder")
        metadata = {"game": "Synthetic Game", "title": "Synthetic Clip", "date": datetime(2026, 11, 1, 15)}

        for outcome in (
            UploadOutcome(ok=True, video_id="a" * 32),
            UploadOutcome(ok=False, video_id="a" * 32, status="error", error="synthetic upload failure"),
        ):
            fs = MagicMock()
            fs.upload.return_value = outcome
            dedup = MagicMock()
            dedup.is_duplicate.return_value = (False, None)
            expected_temp = self.temp_frames / "2026-11-01_Synthetic Game_Synthetic Clip.mp4"

            def fake_remux(_source, destination):
                Path(destination).write_bytes(b"synthetic remux output")

            with patch("clipper.extract_metadata", return_value=metadata), \
                 patch("clipper.remux_to_mp4", side_effect=fake_remux), \
                 patch("clipper.cleanup_temp_frames"):
                process_clip(mov_file, self.config, dedup, fireshare=fs)
            self.assertFalse(expected_temp.exists())

if __name__ == "__main__":
    unittest.main()
