"""
Test di Ledger (cli/modules/dedup.py) per Fireshare 1.9.0 e P0 integrity.
"""
import importlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from modules.dedup import (
        DedupChecker,
        ProcessedLogError,
        _load_log,
        mark_as_processed,
)

class TestDedupP0Ledger(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.temp_path = Path(self.temp_dir.name)
        self.project_root = self.temp_path / "repo"
        self.project_root.mkdir()
        self.library_dir = self.temp_path / "library"
        self.library_dir.mkdir()
        self.log_file = self.project_root / "processed.json"
        self.fake_video = self.temp_path / "20261101_120000_Clip.mp4"
        self.fake_video.write_bytes(b"SAMPLE_VIDEO_DATA_FOR_LEDGER")
        self.video_size = self.fake_video.stat().st_size

    def tearDown(self):
        self.temp_dir.cleanup()


    def test_concurrent_processes_merge_processed_entries(self):
        videos = [self.temp_path / f"synthetic-{index}.mp4" for index in range(2)]
        for video in videos:
            video.write_bytes(b"synthetic")
        script = (
            "import sys; from pathlib import Path; "
            "from modules.dedup import mark_as_processed; "
            "p=Path(sys.argv[3]); "
            "mark_as_processed(p, Path('fireshare')/p.name, Path(sys.argv[2]), "
            "size=p.stat().st_size, explicit_log_path=Path(sys.argv[1]))"
        )
        processes = [
            subprocess.Popen([sys.executable, "-c", script, str(self.log_file),
                              str(self.project_root), str(video)], cwd=Path(__file__).parents[1])
            for video in videos
        ]
        self.assertEqual([process.wait(timeout=15) for process in processes], [0, 0])
        data = json.loads(self.log_file.read_text(encoding="utf-8"))
        self.assertEqual(len(data), 2)
        self.assertEqual({entry["filename"] for entry in data.values()}, {video.name for video in videos})

    def test_01_no_deletion_when_fireshare_unreachable_or_last_list_failed(self):
        vid_32 = "a" * 32
        mark_as_processed(
            self.fake_video,
            Path("fireshare/2026-11-01_Clip.mp4"),
            self.project_root,
            size=self.video_size,
            fireshare_video_id=vid_32,
            explicit_log_path=self.log_file,
        )
        before_bytes = self.log_file.read_bytes()

        mock_client = MagicMock()
        mock_client.last_list_success = False
        mock_client.list_video_info.return_value = (set(), set())

        checker = DedupChecker(
            self.library_dir,
            self.project_root,
            config={},
            fireshare_client=mock_client,
            explicit_log_path=self.log_file,
        )

        is_dup, reason = checker.is_duplicate(self.fake_video)
        self.assertTrue(is_dup)
        self.assertIn("log locale", reason)
        self.assertEqual(self.log_file.read_bytes(), before_bytes)

    def test_02_legacy_16_hex_id_never_deleted_implicitly(self):
        legacy_id = "1234567890abcdef"  # 16 hex
        mark_as_processed(
            self.fake_video,
            Path("fireshare/2026-11-01_LegacyClip.mp4"),
            self.project_root,
            size=self.video_size,
            fireshare_video_id=legacy_id,
            explicit_log_path=self.log_file,
        )
        before_bytes = self.log_file.read_bytes()

        mock_client = MagicMock()
        mock_client.last_list_success = True
        mock_client.list_video_info.return_value = ({'f' * 32}, set())

        checker = DedupChecker(
            self.library_dir,
            self.project_root,
            config={},
            fireshare_client=mock_client,
            explicit_log_path=self.log_file,
        )

        is_dup, reason = checker.is_duplicate(self.fake_video)
        self.assertTrue(is_dup)
        self.assertIn("log locale", reason)
        self.assertEqual(self.log_file.read_bytes(), before_bytes)

    def test_03_absent_from_unverified_catalog_does_not_delete_local_record(self):
        vid_32 = "b" * 32
        mark_as_processed(
            self.fake_video,
            Path("fireshare/2026-11-01_DeletedRemotely.mp4"),
            self.project_root,
            size=self.video_size,
            fireshare_video_id=vid_32,
            explicit_log_path=self.log_file,
        )

        mock_client = MagicMock()
        mock_client.last_list_success = True
        mock_client.list_video_info.return_value = ({"other_id_32_characters_long____"}, set())

        checker = DedupChecker(
            self.library_dir,
            self.project_root,
            config={},
            fireshare_client=mock_client,
            explicit_log_path=self.log_file,
        )

        before_bytes = self.log_file.read_bytes()
        is_dup, reason = checker.is_duplicate(self.fake_video)
        self.assertTrue(is_dup)
        self.assertIn("log locale", reason)
        self.assertEqual(self.log_file.read_bytes(), before_bytes)

    def test_04_preserve_bytes_on_any_unhandled_failure(self):
        bad_bytes = b'{"invalid_json": true'
        self.log_file.write_bytes(bad_bytes)

        with self.assertRaises(ProcessedLogError):
            DedupChecker(
                self.library_dir,
                self.project_root,
                config={},
                fireshare_client=None,
                explicit_log_path=self.log_file,
            )
        self.assertEqual(self.log_file.read_bytes(), bad_bytes)

if __name__ == "__main__":
    unittest.main()
