from __future__ import annotations

import hashlib
import io
import socket
import unittest
from unittest.mock import patch

import xxhash

from cli.core.fireshare_identity import (
    PREFIX_LIMIT,
    CandidateIDReadError,
    derive_fireshare_id_candidate,
)
from cli.core.fireshare_upload import _hashes


class GuardedStream:
    def __init__(self, data: bytes, *, max_read: int | None = None) -> None:
        self._stream = io.BytesIO(data)
        self.max_read = max_read
        self.bytes_returned = 0
        self.requests: list[int] = []

    def read(self, size: int = -1) -> bytes:
        self.requests.append(size)
        if size < 0 or size > PREFIX_LIMIT:
            raise AssertionError("read request exceeded permitted bound")
        if self.max_read is not None:
            size = min(size, self.max_read)
        data = self._stream.read(size)
        self.bytes_returned += len(data)
        if self.bytes_returned > PREFIX_LIMIT:
            raise AssertionError("stream returned more than permitted bound")
        return data


class FireshareIdentityCandidateTests(unittest.TestCase):
    def assert_candidate(self, data: bytes, expected_bytes: int, *, chunk_size: int = 1024 * 1024):
        stream = GuardedStream(data)
        result = derive_fireshare_id_candidate(stream, chunk_size=chunk_size)
        expected = xxhash.xxh3_128(data[:PREFIX_LIMIT]).hexdigest()
        self.assertEqual(result.fireshare_id, expected)
        self.assertEqual(len(result.fireshare_id), 32)
        self.assertEqual(result.bytes_consumed, expected_bytes)
        self.assertEqual(result.state, "candidate_only")
        self.assertEqual(result.identity_basis, "xxh3_128_first_16_mib_or_eof")
        self.assertFalse(result.exact_content_verified)
        self.assertLessEqual(stream.bytes_returned, PREFIX_LIMIT)
        return result

    def test_empty_and_small_streams(self):
        self.assert_candidate(b"", 0)
        self.assert_candidate(b"synthetic fixture", len(b"synthetic fixture"))

    def test_exact_prefix_boundary_does_not_read_sentinel(self):
        stream = GuardedStream(b"x" * PREFIX_LIMIT)
        result = derive_fireshare_id_candidate(stream, chunk_size=3 * 1024 * 1024)
        self.assertEqual(result.bytes_consumed, PREFIX_LIMIT)
        self.assertEqual(stream.bytes_returned, PREFIX_LIMIT)
        self.assertEqual(stream.requests, [3 * 1024 * 1024] * 5 + [1 * 1024 * 1024])

    def test_existing_uploader_chunk_boundary_is_handled(self):
        data = b"b" * (8 * 1024 * 1024 + 3)
        stream = GuardedStream(data)
        result = derive_fireshare_id_candidate(stream, chunk_size=8 * 1024 * 1024)
        self.assertEqual(result.bytes_consumed, len(data))
        self.assertEqual(result.fireshare_id, xxhash.xxh3_128(data).hexdigest())

    def test_long_file_stops_at_prefix_without_extra_read(self):
        stream = GuardedStream(b"a" * PREFIX_LIMIT + b"must-not-be-read")
        result = derive_fireshare_id_candidate(stream, chunk_size=PREFIX_LIMIT + 1)
        self.assertEqual(result.bytes_consumed, PREFIX_LIMIT)
        self.assertEqual(stream.bytes_returned, PREFIX_LIMIT)
        self.assertEqual(stream.requests, [PREFIX_LIMIT])

    def test_short_reads_are_accumulated(self):
        data = b"boundary fixture" * 100
        stream = GuardedStream(data, max_read=7)
        result = derive_fireshare_id_candidate(stream, chunk_size=31)
        self.assertEqual(result.fireshare_id, xxhash.xxh3_128(data).hexdigest())
        self.assertEqual(result.bytes_consumed, len(data))
        self.assertGreater(len(stream.requests), 1)

    def test_matches_existing_upload_prefix_hash(self):
        data = b"uploader parity fixture" * 400
        local_sha256, remote_id, size, chunk_hashes = _hashes(io.BytesIO(data))
        candidate = derive_fireshare_id_candidate(io.BytesIO(data), chunk_size=257)
        self.assertEqual(candidate.fireshare_id, remote_id)
        self.assertEqual(candidate.bytes_consumed, size)
        self.assertEqual(local_sha256, hashlib.sha256(data).hexdigest())
        self.assertTrue(chunk_hashes)

    def test_invalid_chunk_size_or_stream_fails_closed(self):
        for size in (0, -1, True, 1.5):
            with self.subTest(size=size), self.assertRaises(ValueError):
                derive_fireshare_id_candidate(io.BytesIO(b"x"), chunk_size=size)
        with self.assertRaises(TypeError):
            derive_fireshare_id_candidate(object())

    def test_read_failures_are_sanitized_and_report_consumed_bytes(self):
        class FailingStream:
            def __init__(self):
                self.calls = 0

            def read(self, size):
                self.calls += 1
                if self.calls == 1:
                    return b"part"
                raise OSError("secret path and endpoint must not leak")

        with self.assertRaises(CandidateIDReadError) as caught:
            derive_fireshare_id_candidate(FailingStream(), chunk_size=4)
        self.assertEqual(caught.exception.bytes_consumed, 4)
        self.assertNotIn("secret path", str(caught.exception))
        self.assertNotIn("endpoint", str(caught.exception))

    def test_non_bytes_and_oversized_stream_result_fail_closed(self):
        class BadStream:
            def __init__(self, value):
                self.value = value

            def read(self, size):
                return self.value

        for value in (None, "text", b"x" * 17):
            with self.subTest(value=type(value).__name__), self.assertRaises(CandidateIDReadError):
                derive_fireshare_id_candidate(BadStream(value), chunk_size=16)

    def test_helper_does_not_use_network(self):
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")):
            result = derive_fireshare_id_candidate(io.BytesIO(b"offline"))
        self.assertEqual(result.bytes_consumed, len(b"offline"))


if __name__ == "__main__":
    unittest.main()
