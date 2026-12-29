"""Read metadata for one explicitly verified local video occurrence.

This module is deliberately narrow. It accepts one content identity already
present in a caller-provided G2-B review allowlist, reuses the no-follow
inventory guards from :mod:`fireshare_candidate`, and runs ``ffprobe`` against
an already-open descriptor. It never scans a source, persists data, branches on
remote state, or authorizes an upload.
"""
from __future__ import annotations

import json
import math
import os
import re
import selectors
import shutil
import stat
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Callable

from .fireshare_candidate import (
    LocalFireshareCandidateError,
    _verified_occurrence_stream,
)
from .fireshare_correlation import CorrelationReport, LocalVideoMetadata
from .fireshare_observations import _local_video_extension
from .inventory import _KNOWN_VIDEO_TYPES
from .volume_identity import VolumeIdentity

_MAX_TIMEOUT_SECONDS = 10.0
_MAX_OUTPUT_BYTES = 64 * 1024
_MAX_DURATION_SECONDS = 7 * 24 * 60 * 60
_MAX_DIMENSION = 100_000
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CODEC_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class LocalMetadataReadError(ValueError):
    """Sanitized fail-closed result; never includes paths, hashes or output."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def review_allowlist_for_correlation(report: CorrelationReport) -> frozenset[str]:
    """Return only G2-A possible/ambiguous SHA groups for local enrichment.

    This keeps the local reader out of the 38 ``no_metadata_candidate`` groups
    and out of every item outside the explicit correlation report.
    """
    if not isinstance(report, CorrelationReport):
        raise LocalMetadataReadError("invalid_correlation_report")
    return frozenset(
        item.local.content_sha256
        for item in report.items
        if item.outcome in {"possible_metadata_match", "ambiguous"}
    )


def _validate_sha256(value: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise LocalMetadataReadError("invalid_content_sha256")
    return value


def _validate_allowlist(values: Iterable[str]) -> frozenset[str]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Iterable):
        raise LocalMetadataReadError("review_allowlist_required")
    try:
        normalized = frozenset(_validate_sha256(value) for value in values)
    except TypeError:
        raise LocalMetadataReadError("review_allowlist_required") from None
    if not normalized:
        raise LocalMetadataReadError("review_allowlist_required")
    return normalized


def _validate_timeout(value: float) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise LocalMetadataReadError("invalid_probe_timeout")
    number = float(value)
    if not math.isfinite(number) or number <= 0 or number > _MAX_TIMEOUT_SECONDS:
        raise LocalMetadataReadError("invalid_probe_timeout")
    return number


def _validate_output_cap(value: int) -> int:
    if type(value) is not int or value <= 0 or value > _MAX_OUTPUT_BYTES:
        raise LocalMetadataReadError("invalid_probe_output_cap")
    return value


def _validate_codec(value: Any) -> str:
    if not isinstance(value, str) or _CODEC_RE.fullmatch(value) is None:
        raise LocalMetadataReadError("probe_metadata_incomplete")
    return value.lower()


def _parse_duration(value: Any) -> float:
    if type(value) is bool:
        raise LocalMetadataReadError("probe_metadata_incomplete")
    if isinstance(value, str):
        if not value or value != value.strip():
            raise LocalMetadataReadError("probe_metadata_incomplete")
        try:
            number = float(value)
        except ValueError:
            raise LocalMetadataReadError("probe_metadata_incomplete") from None
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        raise LocalMetadataReadError("probe_metadata_incomplete")
    if (
        not math.isfinite(number)
        or number <= 0
        or number > _MAX_DURATION_SECONDS
    ):
        raise LocalMetadataReadError("probe_metadata_incomplete")
    return number


def _parse_dimension(value: Any) -> int:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise LocalMetadataReadError("probe_metadata_incomplete")
    number = float(value)
    if (
        not math.isfinite(number)
        or not number.is_integer()
        or number <= 0
        or number > _MAX_DIMENSION
    ):
        raise LocalMetadataReadError("probe_metadata_incomplete")
    return int(number)


def parse_ffprobe_video_metadata(payload: bytes, content_sha256: str) -> LocalVideoMetadata:
    """Parse one bounded ffprobe JSON payload as local video metadata.

    Exactly one video stream is required. Missing or malformed duration,
    dimensions, or codec are failures rather than partial metadata.
    """
    normalized_sha = _validate_sha256(content_sha256)
    if not isinstance(payload, (bytes, bytearray)):
        raise LocalMetadataReadError("probe_payload_invalid")
    if len(payload) > _MAX_OUTPUT_BYTES:
        raise LocalMetadataReadError("probe_output_exceeded")
    try:
        document = json.loads(bytes(payload).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        raise LocalMetadataReadError("probe_payload_invalid") from None
    if not isinstance(document, dict):
        raise LocalMetadataReadError("probe_payload_invalid")
    streams = document.get("streams")
    if not isinstance(streams, list):
        raise LocalMetadataReadError("probe_payload_invalid")
    video_streams = [
        stream for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "video"
    ]
    if len(video_streams) != 1:
        raise LocalMetadataReadError("probe_video_stream_incomplete")
    stream = video_streams[0]
    format_info = document.get("format")
    if not isinstance(format_info, dict):
        raise LocalMetadataReadError("probe_metadata_incomplete")
    return LocalVideoMetadata(
        content_sha256=normalized_sha,
        duration_seconds=_parse_duration(format_info.get("duration")),
        width=_parse_dimension(stream.get("width")),
        height=_parse_dimension(stream.get("height")),
        codec=_validate_codec(stream.get("codec_name")),
    )


def _resolve_probe_path(ffprobe_path: str | os.PathLike[str]) -> str:
    """Resolve a real ffprobe executable and reject arbitrary tool paths."""
    if not isinstance(ffprobe_path, (str, os.PathLike)):
        raise LocalMetadataReadError("probe_unavailable")
    raw_path = os.fspath(ffprobe_path)
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        raise LocalMetadataReadError("probe_unavailable")
    candidate = shutil.which(raw_path) if not os.path.isabs(raw_path) else raw_path
    if candidate is None:
        raise LocalMetadataReadError("probe_unavailable")
    try:
        resolved = Path(candidate).resolve(strict=True)
        details = resolved.stat()
    except (OSError, RuntimeError):
        raise LocalMetadataReadError("probe_unavailable") from None
    if (
        resolved.name not in {"ffprobe", "ffprobe.exe"}
        or not stat.S_ISREG(details.st_mode)
        or not os.access(resolved, os.X_OK)
    ):
        raise LocalMetadataReadError("probe_unavailable")
    return str(resolved)


def _run_bounded_probe(
    command: list[str],
    *,
    timeout_seconds: float,
    max_output_bytes: int,
    pass_fds: tuple[int, ...],
) -> bytes:
    """Run one process while enforcing a real streaming stdout cap.

    stderr is discarded, not accumulated. Once the cap would be exceeded the
    process is killed, so neither success nor failure can return oversized
    output to the parser.
    """
    process = None
    selector = None
    chunks: list[bytes] = []
    total = 0
    deadline = time.monotonic() + timeout_seconds
    try:
        process = subprocess.Popen(
            command,
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=pass_fds,
            close_fds=True,
        )
        if process.stdout is None:
            raise LocalMetadataReadError("probe_unavailable")
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LocalMetadataReadError("probe_timeout")
            events = selector.select(remaining)
            if not events:
                raise LocalMetadataReadError("probe_timeout")
            for key, _ in events:
                chunk = os.read(key.fd, 8192)
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                total += len(chunk)
                if total > max_output_bytes:
                    raise LocalMetadataReadError("probe_output_exceeded")
                chunks.append(chunk)
            if not selector.get_map():
                break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LocalMetadataReadError("probe_timeout")
        if process.wait(timeout=remaining) != 0:
            raise LocalMetadataReadError("probe_failed")
        return b"".join(chunks)
    except subprocess.TimeoutExpired:
        raise LocalMetadataReadError("probe_timeout") from None
    except LocalMetadataReadError:
        raise
    except (OSError, ValueError):
        raise LocalMetadataReadError("probe_unavailable") from None
    finally:
        if selector is not None:
            selector.close()
        if process is not None:
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass


def _probe_stream_video_metadata(
    stream: Any,
    *,
    content_sha256: str,
    ffprobe_path: str | os.PathLike[str],
    timeout_seconds: float,
    max_output_bytes: int,
) -> LocalVideoMetadata:
    normalized_sha = _validate_sha256(content_sha256)
    timeout = _validate_timeout(timeout_seconds)
    output_cap = _validate_output_cap(max_output_bytes)
    probe_path = _resolve_probe_path(ffprobe_path)
    try:
        descriptor = stream.fileno()
        descriptor_stat = os.fstat(descriptor)
    except (AttributeError, OSError, ValueError):
        raise LocalMetadataReadError("probe_stream_unavailable") from None
    if not stat.S_ISREG(descriptor_stat.st_mode):
        raise LocalMetadataReadError("probe_stream_unavailable")
    if not os.path.exists("/dev/fd"):
        raise LocalMetadataReadError("descriptor_probe_unavailable")
    command = [
        probe_path,
        "-v", "error",
        "-protocol_whitelist", "file",
        "-print_format", "json",
        "-select_streams", "v:0",
        "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
        f"/dev/fd/{descriptor}",
    ]
    payload = _run_bounded_probe(
        command,
        timeout_seconds=timeout,
        max_output_bytes=output_cap,
        pass_fds=(descriptor,),
    )
    return parse_ffprobe_video_metadata(payload, normalized_sha)


def read_verified_local_video_metadata(
    *,
    volume_id: str,
    relative_path: str,
    database_path: str | os.PathLike[str],
    identity_resolver: Callable[[Path], VolumeIdentity],
    content_sha256: str,
    allowed_content_sha256: Iterable[str],
    ffprobe_path: str | os.PathLike[str] = "ffprobe",
    timeout_seconds: float = _MAX_TIMEOUT_SECONDS,
    max_output_bytes: int = _MAX_OUTPUT_BYTES,
) -> LocalVideoMetadata:
    """Read metadata for one explicitly selected verified movie occurrence.

    ``allowed_content_sha256`` is the caller's G2-B review allowlist (normally
    only G2-A ``possible_metadata_match`` and ``ambiguous`` groups). The
    occurrence and its SHA-256 identity are validated read-only before the
    descriptor is passed to ffprobe. No source scan or persistence is done.
    """
    normalized_sha = _validate_sha256(content_sha256)
    allowlist = _validate_allowlist(allowed_content_sha256)
    if normalized_sha not in allowlist:
        raise LocalMetadataReadError("content_not_in_review_allowlist")
    _validate_timeout(timeout_seconds)
    _validate_output_cap(max_output_bytes)
    resolved_probe_path = _resolve_probe_path(ffprobe_path)
    extension = _local_video_extension(relative_path)
    if extension is None or extension not in _KNOWN_VIDEO_TYPES:
        raise LocalMetadataReadError("unsupported_local_video_type")
    try:
        with _verified_occurrence_stream(
            volume_id=volume_id,
            relative_path=relative_path,
            database_path=database_path,
            identity_resolver=identity_resolver,
            expected_content_sha256=normalized_sha,
        ) as context:
            return _probe_stream_video_metadata(
                context.stream,
                content_sha256=normalized_sha,
                ffprobe_path=resolved_probe_path,
                timeout_seconds=timeout_seconds,
                max_output_bytes=max_output_bytes,
            )
    except LocalMetadataReadError:
        raise
    except LocalFireshareCandidateError as exc:
        raise LocalMetadataReadError(exc.code) from None
    except Exception:
        raise LocalMetadataReadError("local_metadata_read_failed") from None
