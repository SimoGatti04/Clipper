"""Pure derivation of Fireshare's bounded remote-ID candidate from a stream."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import xxhash

PREFIX_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class FireshareIDCandidate:
    """A prefix-key candidate; never evidence of full-content equivalence."""

    fireshare_id: str
    bytes_consumed: int
    state: str = "candidate_only"
    identity_basis: str = "xxh3_128_first_16_mib_or_eof"
    exact_content_verified: bool = False


class CandidateIDReadError(ValueError):
    """Sanitized stream failure while deriving a bounded candidate ID."""

    def __init__(self, bytes_consumed: int) -> None:
        self.bytes_consumed = bytes_consumed
        super().__init__("unable to read stream for Fireshare ID candidate")


def derive_fireshare_id_candidate(
    stream: Any, *, chunk_size: int = 8 * 1024 * 1024,
) -> FireshareIDCandidate:
    """Hash at most the first 16 MiB from an already-open binary stream.

    Short reads are accumulated until EOF or the Fireshare prefix limit. No
    sentinel read is issued at the limit, and the stream is not opened, sought,
    or closed by this helper.
    """
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size <= 0:
        raise ValueError("chunk_size must be a positive integer")
    if not callable(getattr(stream, "read", None)):
        raise TypeError("stream must provide read(size)")

    digest = xxhash.xxh3_128()
    consumed = 0
    while consumed < PREFIX_LIMIT:
        requested = min(chunk_size, PREFIX_LIMIT - consumed)
        try:
            data = stream.read(requested)
        except Exception:
            raise CandidateIDReadError(consumed) from None
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise CandidateIDReadError(consumed)
        if not data:
            break
        if len(data) > requested:
            # A nonconforming stream must not be allowed to exceed the bound.
            raise CandidateIDReadError(consumed)
        digest.update(data)
        consumed += len(data)

    return FireshareIDCandidate(
        fireshare_id=digest.hexdigest(),
        bytes_consumed=consumed,
    )
