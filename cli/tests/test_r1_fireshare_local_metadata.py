"""Synthetic-only tests for the G2-B local video metadata bridge."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cli.core.fireshare_candidate import LocalFireshareCandidateError
from cli.core.fireshare_correlation import (
    CorrelationItem, CorrelationReport, CorrelationSummary, LocalAbsentContent,
    LocalVideoMetadata,
)
from cli.core.fireshare_local_metadata import (
    LocalMetadataReadError,
    _resolve_probe_path,
    _run_bounded_probe,
    parse_ffprobe_video_metadata,
    read_verified_local_video_metadata,
    review_allowlist_for_correlation,
)
from cli.core.inventory import ImportPolicy, scan_source, verify_content
from cli.core.volume_identity import VolumeIdentity

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

def _valid_payload(
    *, duration: str = "1.250000", width: int = 64, height: int = 48,
    codec: str = "h264", extra_streams: list[dict] | None = None,
) -> bytes:
    streams = [
        {"codec_type": "video", "codec_name": codec, "width": width, "height": height},
        {"codec_type": "audio", "codec_name": "aac"},
    ]
    if extra_streams:
        streams.extend(extra_streams)
    return json.dumps({
        "streams": streams,
        "format": {"duration": duration},
    }).encode("utf-8")

class LocalMetadataFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "synthetic-mounted-volume" / "source"
        self.root.mkdir(parents=True)
        self.database = self.base / "private-state" / "inventory.sqlite3"
        self.database.parent.mkdir()
        self.volume_id = "synthetic-volume-id"
        self.identity = VolumeIdentity(
            "fixture-provider",
            "a49b3c59-51a6-44a0-b460-89f151cb1465",
            str(self.root.parent),
        )
        self.media_path = self.root / "sample.mp4"
        self.media_path.write_bytes(b"synthetic fixture video bytes")
        self._scan_and_verify("sample.mp4")

    def tearDown(self):
        self.temp.cleanup()

    def resolver(self, _root):
        return self.identity

    def _scan_and_verify(self, relative_path: str) -> None:
        scan_source(
            self.root,
            volume_id=self.volume_id,
            policy=ImportPolicy.HISTORIC,
            database_path=self.database,
            identity_resolver=self.resolver,
        )
        verify_content(
            self.volume_id,
            relative_path,
            database_path=self.database,
            identity_resolver=self.resolver,
        )

    def content_sha256(self, relative_path: str = "sample.mp4") -> str:
        return hashlib.sha256((self.root / relative_path).read_bytes()).hexdigest()

    def read(self, **overrides):
        sha = overrides.pop("content_sha256", self.content_sha256())
        allowed = overrides.pop("allowed_content_sha256", {sha})
        kwargs = {
            "volume_id": self.volume_id,
            "relative_path": "sample.mp4",
            "database_path": self.database,
            "identity_resolver": self.resolver,
            "content_sha256": sha,
            "allowed_content_sha256": allowed,
            "ffprobe_path": FFPROBE or "ffprobe",
        }
        kwargs.update(overrides)
        return read_verified_local_video_metadata(**kwargs)

    def assert_error(self, code, callable_):
        with self.assertRaises(LocalMetadataReadError) as raised:
            callable_()
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(str(raised.exception), code)
        self.assertNotIn(str(self.base), str(raised.exception))
        self.assertNotIn(self.content_sha256(), str(raised.exception))


class CorrelationAllowlistTests(unittest.TestCase):
    def test_only_possible_and_ambiguous_groups_are_enriched(self):
        possible = "1" * 64
        ambiguous = "2" * 64
        no_candidate = "3" * 64
        insufficient = "4" * 64
        items = tuple(
            CorrelationItem(LocalAbsentContent(sha, "x.mp4", "mp4"), outcome, 1, 0)
            for sha, outcome in (
                (possible, "possible_metadata_match"),
                (ambiguous, "ambiguous"),
                (no_candidate, "no_metadata_candidate"),
                (insufficient, "insufficient_evidence"),
            )
        )
        report = CorrelationReport(items, CorrelationSummary(4, 0, 4, 0, 1, 1, 1, 1, 0))
        self.assertEqual(review_allowlist_for_correlation(report), {possible, ambiguous})


class LocalMetadataParserTests(unittest.TestCase):
    SHA = "a" * 64

    def test_valid_payload_selects_video_stream(self):
        parsed = parse_ffprobe_video_metadata(_valid_payload(), self.SHA)
        self.assertEqual(parsed, LocalVideoMetadata(
            content_sha256=self.SHA,
            duration_seconds=1.25,
            width=64,
            height=48,
            codec="h264",
        ))

    def test_missing_audio_only_or_duplicate_video_streams_fail(self):
        audio_only = json.dumps({
            "streams": [{"codec_type": "audio", "codec_name": "aac"}],
            "format": {"duration": "1.0"},
        }).encode()
        with self.assertRaises(LocalMetadataReadError) as raised:
            parse_ffprobe_video_metadata(audio_only, self.SHA)
        self.assertEqual(raised.exception.code, "probe_video_stream_incomplete")

        duplicate = _valid_payload(extra_streams=[
            {"codec_type": "video", "codec_name": "hevc", "width": 64, "height": 48},
        ])
        with self.assertRaises(LocalMetadataReadError) as raised:
            parse_ffprobe_video_metadata(duplicate, self.SHA)
        self.assertEqual(raised.exception.code, "probe_video_stream_incomplete")

    def test_malformed_or_incomplete_metadata_fails_closed(self):
        cases = [
            (b"not json", "probe_payload_invalid"),
            (b"[]", "probe_payload_invalid"),
            (json.dumps({"streams": [{"codec_type": "video"}]}).encode(),
             "probe_metadata_incomplete"),
            (_valid_payload(duration="0"), "probe_metadata_incomplete"),
            (_valid_payload(width=0), "probe_metadata_incomplete"),
            (_valid_payload(height=48.5), "probe_metadata_incomplete"),
            (_valid_payload(codec="bad codec"), "probe_metadata_incomplete"),
        ]
        for payload, code in cases:
            with self.subTest(code=code), self.assertRaises(LocalMetadataReadError) as raised:
                parse_ffprobe_video_metadata(payload, self.SHA)
            self.assertEqual(raised.exception.code, code)

    def test_output_cap_and_sha_validation(self):
        with self.assertRaises(LocalMetadataReadError) as raised:
            parse_ffprobe_video_metadata(b"x" * (64 * 1024 + 1), self.SHA)
        self.assertEqual(raised.exception.code, "probe_output_exceeded")
        with self.assertRaises(LocalMetadataReadError) as raised:
            parse_ffprobe_video_metadata(_valid_payload(), "A" * 64)
        self.assertEqual(raised.exception.code, "invalid_content_sha256")


class LocalMetadataReaderTests(LocalMetadataFixture):
    def test_allowlist_gate_runs_before_source_access(self):
        sha = self.content_sha256()
        with patch("cli.core.fireshare_local_metadata._verified_occurrence_stream") as stream:
            self.assert_error(
                "content_not_in_review_allowlist",
                lambda: self.read(
                    content_sha256=sha,
                    allowed_content_sha256={"b" * 64},
                    relative_path="sample.mp4",
                ),
            )
            stream.assert_not_called()

    def test_missing_database_is_not_created(self):
        missing = self.base / "absent" / "inventory.sqlite3"
        self.assert_error("inventory_unavailable", lambda: self.read(database_path=missing))
        self.assertFalse(missing.exists())

    def test_identity_mismatch_and_missing_identity_fail_closed(self):
        other = VolumeIdentity("fixture-provider", "different-persistent-id", str(self.root.parent))
        self.assert_error("source_identity_mismatch", lambda: self.read(identity_resolver=lambda _root: other))
        self.assert_error(
            "source_identity_unavailable",
            lambda: self.read(identity_resolver=lambda _root: (_ for _ in ()).throw(RuntimeError("no"))),
        )

    def test_file_change_and_expected_sha_mismatch_fail_closed(self):
        sha = self.content_sha256()
        self.media_path.write_bytes(b"changed after verification")
        self.assert_error(
            "source_file_changed",
            lambda: self.read(content_sha256=sha, allowed_content_sha256={sha}),
        )

    def test_wrong_expected_content_identity_fails_closed(self):
        wrong = "b" * 64
        self.assert_error(
            "selected_content_changed",
            lambda: self.read(content_sha256=wrong, allowed_content_sha256={wrong}),
        )

    def test_leaf_and_parent_symlink_are_rejected_without_following(self):
        original_sha = self.content_sha256()
        target = self.base / "outside.mp4"
        target.write_bytes(b"outside target")
        self.media_path.unlink()
        self.media_path.symlink_to(target)
        self.assert_error(
            "source_file_unavailable",
            lambda: self.read(
                content_sha256=original_sha, allowed_content_sha256={original_sha}
            ),
        )

        self.media_path.unlink()
        self.media_path.write_bytes(b"synthetic fixture video bytes")
        sub = self.root / "sub"
        sub.mkdir()
        nested = sub / "nested.mp4"
        nested.write_bytes(b"nested synthetic video")
        self._scan_and_verify("sub/nested.mp4")
        sha = self.content_sha256("sub/nested.mp4")
        sub.rename(self.root / "sub-real")
        sub.symlink_to(self.root / "sub-real", target_is_directory=True)
        self.assert_error(
            "source_file_unavailable",
            lambda: self.read(relative_path="sub/nested.mp4", content_sha256=sha,
                              allowed_content_sha256={sha}),
        )

    def test_timeout_and_probe_failures_are_sanitized(self):
        with patch(
            "cli.core.fireshare_local_metadata._run_bounded_probe",
            side_effect=LocalMetadataReadError("probe_timeout"),
        ):
            self.assert_error("probe_timeout", self.read)
        with patch(
            "cli.core.fireshare_local_metadata._run_bounded_probe",
            side_effect=LocalMetadataReadError("probe_failed"),
        ):
            self.assert_error("probe_failed", self.read)
        with patch(
            "cli.core.fireshare_local_metadata._run_bounded_probe",
            side_effect=LocalMetadataReadError("probe_output_exceeded"),
        ):
            self.assert_error("probe_output_exceeded", self.read)
        with patch(
            "cli.core.fireshare_local_metadata._run_bounded_probe",
            return_value=b"{}",
        ):
            self.assert_error("probe_payload_invalid", self.read)

    def test_runner_uses_descriptor_and_no_mutation(self):
        sha = self.content_sha256()
        before_file = self.media_path.read_bytes()
        before_db = self.database.read_bytes()
        calls = []

        def fake_bounded(command, **kwargs):
            calls.append((command, kwargs))
            return _valid_payload()

        with patch("cli.core.fireshare_local_metadata._run_bounded_probe",
                   side_effect=fake_bounded):
            parsed = self.read(content_sha256=sha, allowed_content_sha256={sha})
        self.assertEqual(parsed.codec, "h264")
        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        self.assertNotIn(str(self.media_path), " ".join(command))
        self.assertTrue(command[-1].startswith("/dev/fd/"))
        self.assertEqual(len(kwargs["pass_fds"]), 1)
        self.assertEqual(kwargs["pass_fds"][0], int(command[-1].rsplit("/", 1)[-1]))
        self.assertEqual(self.media_path.read_bytes(), before_file)
        self.assertEqual(self.database.read_bytes(), before_db)

    def test_streaming_probe_enforces_output_cap_and_popen_safety(self):
        calls = []
        real_popen = subprocess.Popen

        def recording_popen(command, **kwargs):
            calls.append((command, kwargs))
            return real_popen(command, **kwargs)

        with patch("cli.core.fireshare_local_metadata.subprocess.Popen",
                   side_effect=recording_popen):
            with self.assertRaises(LocalMetadataReadError) as raised:
                _run_bounded_probe(
                    [sys.executable, "-c", "import sys; sys.stdout.write('x' * 70000)"],
                    timeout_seconds=5,
                    max_output_bytes=64 * 1024,
                    pass_fds=(),
                )
        self.assertEqual(raised.exception.code, "probe_output_exceeded")
        self.assertEqual(len(calls), 1)
        _, kwargs = calls[0]
        self.assertIs(kwargs["shell"], False)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["pass_fds"], ())

    def test_streaming_probe_timeout_and_nonzero_exit(self):
        with self.assertRaises(LocalMetadataReadError) as raised:
            _run_bounded_probe(
                [sys.executable, "-c", "import time; time.sleep(5)"],
                timeout_seconds=0.05,
                max_output_bytes=1024,
                pass_fds=(),
            )
        self.assertEqual(raised.exception.code, "probe_timeout")

        with self.assertRaises(LocalMetadataReadError) as raised:
            _run_bounded_probe(
                [sys.executable, "-c", "import sys; sys.exit(1)"],
                timeout_seconds=2,
                max_output_bytes=1024,
                pass_fds=(),
            )
        self.assertEqual(raised.exception.code, "probe_failed")

    def test_probe_tool_path_is_restricted_to_real_ffprobe(self):
        with self.assertRaises(LocalMetadataReadError) as raised:
            _resolve_probe_path("/bin/cat")
        self.assertEqual(raised.exception.code, "probe_unavailable")
        self.assert_error(
            "probe_unavailable",
            lambda: self.read(ffprobe_path="/bin/cat"),
        )

    def test_invalid_timeout_and_output_cap_reject_before_probe(self):
        self.assert_error("invalid_probe_timeout", lambda: self.read(timeout_seconds=float("nan")))
        self.assert_error("invalid_probe_timeout", lambda: self.read(timeout_seconds=True))
        self.assert_error("invalid_probe_timeout", lambda: self.read(timeout_seconds=11))
        self.assert_error("invalid_probe_output_cap", lambda: self.read(max_output_bytes=0))
        self.assert_error("invalid_probe_output_cap", lambda: self.read(max_output_bytes=64 * 1024 + 1))

    def test_unsupported_extension_fails_without_source_access(self):
        self.assert_error("unsupported_local_video_type", lambda: self.read(relative_path="sample.txt"))


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe unavailable")
class SyntheticFfprobeIntegrationTests(LocalMetadataFixture):
    def setUp(self):
        super().setUp()
        self.media_path.unlink()
        self.database.unlink()
        subprocess.run(
            [
                FFMPEG, "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=64x48:r=5",
                "-t", "1", "-c:v", "h264", "-pix_fmt", "yuv420p",
                str(self.media_path),
            ],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=20,
        )
        self._scan_and_verify("sample.mp4")

    def test_synthetic_video_returns_local_video_metadata(self):
        sha = self.content_sha256()
        before_file = self.media_path.read_bytes()
        before_db = self.database.read_bytes()
        parsed = self.read(content_sha256=sha, allowed_content_sha256={sha}, ffprobe_path=FFPROBE)
        self.assertEqual(parsed.content_sha256, sha)
        self.assertAlmostEqual(parsed.duration_seconds, 1.0, places=2)
        self.assertEqual((parsed.width, parsed.height), (64, 48))
        self.assertEqual(parsed.codec, "h264")
        self.assertEqual(self.media_path.read_bytes(), before_file)
        self.assertEqual(self.database.read_bytes(), before_db)


if __name__ == "__main__":
    unittest.main()
