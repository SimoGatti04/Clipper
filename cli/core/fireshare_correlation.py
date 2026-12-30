"""Read-only metadata correlation for locally absent Fireshare candidates.

G2-A is deliberately evidence-ranking only. It reads a local SQLite v7 snapshot
for eligible video SHA groups whose latest endpoint-scoped observation is
``reported_absent_at_check_time`` and, when explicitly executed, compares
metadata from one authenticated ``GET /api/videos`` catalog response. It never
reads media, uploads, mutates remote state, or treats a metadata result as
proof of existence, absence, or full-file identity.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterable
from urllib.parse import urlsplit

import requests

if __package__ and "." in __package__:
    from ..modules.fireshare_client import _normalize_stem
    from ..modules.metadata_extractor import _extract_from_filename
else:  # pragma: no cover - script/`core.*` import mode used by legacy tests
    from modules.fireshare_client import _normalize_stem
    from modules.metadata_extractor import _extract_from_filename
from .fireshare_observations import _local_video_extension, normalize_endpoint
from .inventory import (
    DatabaseError,
    _ELIGIBLE_HISTORIC_RECONCILIATION,
    _KNOWN_VIDEO_TYPES,
    _readonly_connection,
    _require_v7_existence_schema,
)

_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
MAX_CATALOG_RECORDS = 10_000
MAX_CATALOG_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_CATALOG_TIMEOUT_SECONDS = 10.0
_GENERIC_STEMS = {
    "clip", "movie", "video", "recording", "capture", "screenrecording",
    "unknown", "untitled", "media", "screencapture",
}
_GENERIC_TITLES = _GENERIC_STEMS | {"goal", "score", "highlight", "highlights"}
_OUTCOMES = (
    "possible_metadata_match",
    "ambiguous",
    "no_metadata_candidate",
    "insufficient_evidence",
)
_METADATA_OUTCOMES = (
    "metadata_consistent",
    "metadata_conflict_signal",
    "metadata_mixed_signal",
    "metadata_unknown",
    "metadata_not_compared",
)
_DURATION_TOLERANCE_SECONDS = 2.0
_DURATION_TOLERANCE_RATIO = 0.02
_DURATION_LONGER_RATIO = 0.10
_ASPECT_TOLERANCE = 0.02
_ASPECT_CONFLICT_RATIO = 0.10
_CODEC_FAMILIES = {
    "h264": {"h264", "h.264", "avc", "avc1", "x264", "libx264"},
    "hevc": {"hevc", "h265", "h.265", "hvc1", "hev1", "x265", "libx265"},
    "vp9": {"vp9", "vp09", "libvp9"},
    "av1": {"av1", "av01", "libaom-av1", "libsvtav1"},
    "mpeg4": {"mpeg4", "mp4v", "xvid", "divx"},
    "prores": {"prores", "apch", "apcn", "apcs", "apco", "ap4h"},
    "theora": {"theora"},
}
_AUDIO_CODEC_TOKENS = {
    "mp4a", "aac", "opus", "vorbis", "ac-3", "ac3", "ec-3", "eac3", "mp3",
}
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

class CorrelationError(ValueError):
    """Sanitized error code; never includes paths, hashes, URLs, or remote data."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

@dataclass(frozen=True)
class LocalAbsentContent:
    content_sha256: str
    relative_path: str
    extension: str
    volume_id: str = ""

@dataclass(frozen=True)
class RemoteCatalogVideo:
    """Metadata-only catalog record; the remote ID is validated but not retained.

    Optional G2-B fields are parsed strictly but never treated as proof of full
    content identity. ``*_status`` is one of ``ok``, ``unavailable``,
    ``unknown_zero`` or ``malformed`` so zero/unknown/bad values stay distinct.
    """

    path: str
    extension: str
    available: bool
    recorded_at: str | None
    title: str | None
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    codec: str | None = None
    duration_status: str = "unavailable"
    dimensions_status: str = "unavailable"
    codec_status: str = "unavailable"

@dataclass(frozen=True)
class CorrelationItem:
    local: LocalAbsentContent
    outcome: str
    strong_candidates: int
    weak_candidates: int

@dataclass(frozen=True)
class CorrelationSummary:
    total_groups: int
    local_mov: int
    local_mp4: int
    local_other_video: int
    possible_metadata_match: int
    ambiguous: int
    no_metadata_candidate: int
    insufficient_evidence: int
    catalog_records: int

@dataclass(frozen=True)
class CorrelationReport:
    items: tuple[CorrelationItem, ...]
    summary: CorrelationSummary

@dataclass(frozen=True)
class RemoteMetadataQuality:
    """Aggregate redacted quality counters for optional remote metadata."""

    records: int
    duration_ok: int
    duration_unavailable: int
    duration_unknown_zero: int
    duration_malformed: int
    dimensions_ok: int
    dimensions_partial: int
    dimensions_unavailable: int
    dimensions_malformed: int
    codec_ok: int
    codec_unavailable: int
    codec_malformed: int

@dataclass(frozen=True)
class LocalVideoMetadata:
    """Injected local metadata for G2-B; never read from media by this module."""

    content_sha256: str
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    codec: str | None = None

@dataclass(frozen=True)
class MetadataEnrichmentItem:
    content_sha256: str
    g2a_outcome: str
    metadata_outcome: str
    candidate_count: int
    duration_signal: str
    resolution_signal: str
    codec_signal: str

@dataclass(frozen=True)
class MetadataEnrichmentSummary:
    possible_reviewed: int
    ambiguous_reviewed: int
    metadata_consistent: int
    metadata_conflict_signal: int
    metadata_mixed_signal: int
    metadata_unknown: int
    metadata_not_compared: int
    not_enriched_no_local_metadata: int
    duration_compatible: int
    duration_conflict_signal: int
    resolution_compatible: int
    resolution_conflict_signal: int
    codec_compatible: int
    codec_conflict_signal: int
    exact_content_verified: bool = False
    missing_confirmed: bool = False
    upload_authorized: bool = False

@dataclass(frozen=True)
class MetadataEnrichmentReport:
    items: tuple[MetadataEnrichmentItem, ...]
    summary: MetadataEnrichmentSummary

def read_absent_correlation_snapshot(
    *, database_path: str | Path, endpoint: str,
) -> tuple[LocalAbsentContent, ...]:
    """Read the latest absent-at-check groups from SQLite v7, with local dedup.

    The canonical occurrence for each SHA-256 group is selected by BINARY
    volume_id/relative_path ordering. No local media or remote service is read.
    """
    try:
        normalized_endpoint = normalize_endpoint(endpoint)
    except Exception:
        raise CorrelationError("invalid_endpoint") from None
    connection = None
    try:
        connection = _readonly_connection(database_path)
        if connection is None:
            raise CorrelationError("inventory_unavailable")
        if connection.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise CorrelationError("schema_v7_required")
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise CorrelationError("observation_schema_invalid") from None
        connection.execute("BEGIN")
        suffixes = tuple(f"*.{item}" for item in sorted(_KNOWN_VIDEO_TYPES))
        predicates = " OR ".join("lower(o.relative_path) GLOB ?" for _ in suffixes)
        rows = connection.execute(
            "WITH eligible AS ("
            "SELECT o.content_sha256 AS content_sha256, o.volume_id AS volume_id, "
            "o.relative_path AS relative_path, ROW_NUMBER() OVER ("
            "PARTITION BY o.content_sha256 ORDER BY o.volume_id COLLATE BINARY, "
            "o.relative_path COLLATE BINARY) AS occurrence_rank "
            "FROM occurrences o JOIN sources s ON s.volume_id=o.volume_id "
            f"WHERE {_ELIGIBLE_HISTORIC_RECONCILIATION} AND ({predicates})"
            "), latest AS ("
            "SELECT content_sha256, result, ROW_NUMBER() OVER ("
            "PARTITION BY content_sha256 ORDER BY checked_at DESC, observation_id DESC"
            ") AS observation_rank FROM fireshare_existence_observations "
            "WHERE endpoint=? AND media_kind='video'"
            ") SELECT e.content_sha256, e.volume_id, e.relative_path "
            "FROM eligible e JOIN latest l ON l.content_sha256=e.content_sha256 "
            "WHERE e.occurrence_rank=1 AND l.observation_rank=1 "
            "AND l.result='reported_absent_at_check_time' "
            "ORDER BY e.content_sha256 COLLATE BINARY",
            (*suffixes, normalized_endpoint),
        ).fetchall()
        result: list[LocalAbsentContent] = []
        for row in rows:
            extension = _local_video_extension(row["relative_path"])
            if extension is None or extension not in _KNOWN_VIDEO_TYPES:
                raise CorrelationError("snapshot_read_failed")
            result.append(LocalAbsentContent(
                content_sha256=row["content_sha256"],
                relative_path=row["relative_path"],
                extension=extension,
                volume_id=row["volume_id"],
            ))
        return tuple(result)
    except CorrelationError:
        raise
    except (DatabaseError, OSError, ValueError, KeyError, TypeError):
        raise CorrelationError("snapshot_read_failed") from None
    finally:
        if connection is not None:
            connection.close()

def correlate_absent_metadata(
    local_contents: Iterable[LocalAbsentContent],
    remote_videos: Iterable[RemoteCatalogVideo],
) -> CorrelationReport:
    """Rank metadata-only candidates for review; never promote to upload or absence."""
    local = tuple(local_contents)
    remote = tuple(remote_videos)
    items = tuple(_correlate_one(item, remote) for item in local)
    counts = {outcome: 0 for outcome in _OUTCOMES}
    for item in items:
        counts[item.outcome] += 1
    return CorrelationReport(
        items=items,
        summary=CorrelationSummary(
            total_groups=len(items),
            local_mov=sum(item.local.extension == "mov" for item in items),
            local_mp4=sum(item.local.extension == "mp4" for item in items),
            local_other_video=sum(
                item.local.extension not in {"mov", "mp4"} for item in items
            ),
            possible_metadata_match=counts["possible_metadata_match"],
            ambiguous=counts["ambiguous"],
            no_metadata_candidate=counts["no_metadata_candidate"],
            insufficient_evidence=counts["insufficient_evidence"],
            catalog_records=len(remote),
        ),
    )

@dataclass(frozen=True)
class _StrongMatch:
    candidate: RemoteCatalogVideo
    date_equal: bool
    date_conflict: bool

def _matching_evidence(
    local: LocalAbsentContent, remote: tuple[RemoteCatalogVideo, ...],
) -> tuple[bool, tuple[_StrongMatch, ...], int]:
    """Return (local_meaningful, strong_matches, weak_date_count) for G2-A/G2-B."""
    local_name = PurePosixPath(local.relative_path).name
    local_stem = PurePosixPath(local_name).stem
    local_stem_norm = _normalize_stem(local_stem)
    parsed = _extract_from_filename(local_name)
    local_date = parsed.get("date") if isinstance(parsed.get("date"), datetime) else None
    local_title = parsed.get("title") if isinstance(parsed.get("title"), str) else None
    local_title_norm = _normalize_stem(local_title or "")
    if _generic_title(local_title_norm):
        local_title_norm = ""
    local_path_norm = _normalize_stem(local.relative_path)
    local_meaningful = (
        (bool(local_stem_norm) and not _generic_stem(local_stem_norm))
        or (bool(local_title_norm) and not _generic_stem(local_title_norm))
    )
    strong: list[_StrongMatch] = []
    weak = 0
    for candidate in remote:
        remote_name = PurePosixPath(candidate.path).name
        remote_stem = PurePosixPath(remote_name).stem
        remote_stem_norm = _normalize_stem(remote_stem)
        remote_title_norm = _normalize_stem(candidate.title or "")
        remote_path_norm = _normalize_stem(candidate.path)
        remote_date = _parse_catalog_datetime(candidate.recorded_at)
        name_equal = bool(local_stem_norm) and local_stem_norm == remote_stem_norm
        title_equal = bool(
            (local_title_norm and local_title_norm in {remote_title_norm, remote_stem_norm})
            or (remote_title_norm and remote_title_norm == local_stem_norm)
        )
        path_equal = bool(local_path_norm) and local_path_norm == remote_path_norm
        date_equal = bool(
            local_date is not None and remote_date is not None
            and local_date.date() == remote_date.date()
        )
        date_conflict = bool(
            local_date is not None and remote_date is not None and not date_equal
        )
        if name_equal or title_equal or path_equal:
            strong.append(_StrongMatch(candidate, date_equal, date_conflict))
        elif date_equal:
            weak += 1
    return local_meaningful, tuple(strong), weak

def _correlate_one(local: LocalAbsentContent, remote: tuple[RemoteCatalogVideo, ...]) -> CorrelationItem:
    local_meaningful, strong_matches, weak = _matching_evidence(local, remote)
    strong = len(strong_matches)
    if not local_meaningful:
        return CorrelationItem(local, "insufficient_evidence", strong, weak)
    if strong >= 2:
        return CorrelationItem(local, "ambiguous", strong, weak)
    if strong == 1:
        match = strong_matches[0]
        if match.date_conflict or not match.candidate.available:
            return CorrelationItem(local, "ambiguous", strong, weak)
        return CorrelationItem(local, "possible_metadata_match", strong, weak)
    if weak:
        return CorrelationItem(local, "ambiguous", strong, weak)
    return CorrelationItem(local, "no_metadata_candidate", strong, weak)

def _generic_title(value: str) -> bool:
    if not value or len(value) < 4 or value.isdigit():
        return True
    return value in _GENERIC_TITLES

def _generic_stem(value: str) -> bool:
    if len(value) < 4 or value.isdigit():
        return True
    if value in _GENERIC_STEMS:
        return True
    for generic in _GENERIC_STEMS:
        if value.startswith(generic) and value[len(generic):].isdigit():
            return True
    return False

def _parse_catalog_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None

def _validate_local_metadata(meta: Any) -> LocalVideoMetadata:
    if not isinstance(meta, LocalVideoMetadata):
        raise CorrelationError("invalid_local_metadata")
    sha = meta.content_sha256
    if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
        raise CorrelationError("invalid_local_metadata")
    duration = meta.duration_seconds
    if duration is not None:
        if (
            type(duration) is bool or not isinstance(duration, (int, float))
            or not math.isfinite(float(duration)) or duration <= 0
        ):
            raise CorrelationError("invalid_local_metadata")
    for value in (meta.width, meta.height):
        if value is not None:
            if type(value) is bool or not isinstance(value, int) or value <= 0:
                raise CorrelationError("invalid_local_metadata")
    codec = meta.codec
    if codec is not None:
        if (
            not isinstance(codec, str) or not codec.strip() or len(codec) > 128
            or any(ord(character) < 32 for character in codec)
        ):
            raise CorrelationError("invalid_local_metadata")
    return meta

def _index_local_metadata(local_metadata: Iterable[LocalVideoMetadata]) -> dict[str, LocalVideoMetadata]:
    indexed: dict[str, LocalVideoMetadata] = {}
    for raw in local_metadata:
        meta = _validate_local_metadata(raw)
        key = meta.content_sha256.lower()
        existing = indexed.get(key)
        if existing is not None and existing != meta:
            raise CorrelationError("invalid_local_metadata")
        indexed[key] = meta
    return indexed

def _codec_families(label: str | None) -> frozenset[str] | None:
    if not isinstance(label, str) or not label.strip():
        return None
    families: set[str] = set()
    for token in re.split(r"[;,/\s]+", label.strip().lower()):
        token = token.strip()
        if not token or token in _AUDIO_CODEC_TOKENS:
            continue
        for family, aliases in _CODEC_FAMILIES.items():
            if token in aliases or token.split(".", 1)[0] in aliases:
                families.add(family)
                break
    return frozenset(families) if families else None

def _compare_duration(local: float | None, remote: float | None) -> str:
    if local is None or remote is None:
        return "unknown"
    if (
        not math.isfinite(float(local)) or not math.isfinite(float(remote))
        or local <= 0 or remote <= 0
    ):
        return "unknown"
    delta = abs(float(local) - float(remote))
    tolerance = max(_DURATION_TOLERANCE_SECONDS, _DURATION_TOLERANCE_RATIO * max(local, remote))
    if delta <= tolerance:
        return "compatible"
    if delta > _DURATION_LONGER_RATIO * max(local, remote):
        return "conflict_signal"
    return "unknown"

def _compare_resolution(
    local_width: int | None, local_height: int | None,
    remote_width: int | None, remote_height: int | None,
) -> str:
    values = (local_width, local_height, remote_width, remote_height)
    if any(value is None or value <= 0 for value in values):
        return "unknown"
    local_aspect = local_width / local_height
    remote_aspect = remote_width / remote_height
    best = min(
        abs(remote_aspect - aspect) / max(remote_aspect, aspect)
        for aspect in (local_aspect, 1.0 / local_aspect)
    )
    if best <= _ASPECT_TOLERANCE:
        return "compatible"
    if best > _ASPECT_CONFLICT_RATIO:
        return "conflict_signal"
    return "unknown"

def _compare_codec(local: str | None, remote: str | None) -> str:
    local_families = _codec_families(local)
    remote_families = _codec_families(remote)
    if not local_families or not remote_families:
        return "unknown"
    if local_families & remote_families:
        return "compatible"
    return "conflict_signal"

def _candidate_signals(
    local: LocalVideoMetadata, candidate: RemoteCatalogVideo,
) -> tuple[str, str, str]:
    return (
        _compare_duration(local.duration_seconds, candidate.duration_seconds),
        _compare_resolution(local.width, local.height, candidate.width, candidate.height),
        _compare_codec(local.codec, candidate.codec),
    )

def _item_signal(signals: list[str]) -> str:
    if any(signal == "conflict_signal" for signal in signals):
        return "conflict_signal"
    if any(signal == "compatible" for signal in signals):
        return "compatible"
    return "unknown"

def _metadata_outcome(scored: list[tuple[str, str, str]], candidate_count: int) -> str:
    if not scored:
        return "metadata_not_compared"
    conflict_count = sum(
        any(signal == "conflict_signal" for signal in signals) for signals in scored
    )
    compatible_count = sum(
        any(signal == "compatible" for signal in signals)
        and not any(signal == "conflict_signal" for signal in signals)
        for signals in scored
    )
    any_known = any(any(signal != "unknown" for signal in signals) for signals in scored)
    if not any_known:
        return "metadata_unknown"
    if candidate_count == 1:
        if conflict_count == 1:
            return "metadata_conflict_signal"
        if compatible_count == 1:
            return "metadata_consistent"
        return "metadata_unknown"
    if conflict_count == candidate_count:
        return "metadata_conflict_signal"
    if compatible_count >= 1 or conflict_count >= 1:
        return "metadata_mixed_signal"
    return "metadata_unknown"

def enrich_correlated_metadata(
    report: CorrelationReport,
    remote_videos: Iterable[RemoteCatalogVideo],
    local_metadata: Iterable[LocalVideoMetadata],
) -> MetadataEnrichmentReport:
    """G2-B evidence-only enrichment for the G2-A possible/ambiguous review set.

    Local metadata is injected by the caller; this function never reads media,
    persists data, or alters the G2-A outcome. ``no_metadata_candidate`` and
    ``insufficient_evidence`` items are deliberately not promoted or enriched.
    """
    remote = tuple(remote_videos)
    indexed = _index_local_metadata(local_metadata)
    items: list[MetadataEnrichmentItem] = []
    possible_reviewed = ambiguous_reviewed = 0
    metadata_consistent = metadata_conflict = metadata_mixed = 0
    metadata_unknown = metadata_not_compared = no_local_metadata = 0
    duration_compatible = duration_conflict = 0
    resolution_compatible = resolution_conflict = 0
    codec_compatible = codec_conflict = 0
    for item in report.items:
        if item.outcome not in {"possible_metadata_match", "ambiguous"}:
            continue
        if item.outcome == "possible_metadata_match":
            possible_reviewed += 1
        else:
            ambiguous_reviewed += 1
        meta = indexed.get(item.local.content_sha256.lower())
        if meta is None:
            no_local_metadata += 1
            outcome = "metadata_not_compared"
            duration_signal = resolution_signal = codec_signal = "unknown"
            candidate_count = item.strong_candidates
        else:
            _, matches, _ = _matching_evidence(item.local, remote)
            candidate_count = len(matches)
            if not matches:
                outcome = "metadata_not_compared"
                duration_signal = resolution_signal = codec_signal = "unknown"
            else:
                scored = [_candidate_signals(meta, match.candidate) for match in matches]
                outcome = _metadata_outcome(scored, len(matches))
                duration_signal = _item_signal([signal[0] for signal in scored])
                resolution_signal = _item_signal([signal[1] for signal in scored])
                codec_signal = _item_signal([signal[2] for signal in scored])
        if outcome == "metadata_consistent":
            metadata_consistent += 1
        elif outcome == "metadata_conflict_signal":
            metadata_conflict += 1
        elif outcome == "metadata_mixed_signal":
            metadata_mixed += 1
        elif outcome == "metadata_unknown":
            metadata_unknown += 1
        else:
            metadata_not_compared += 1
        duration_compatible += duration_signal == "compatible"
        duration_conflict += duration_signal == "conflict_signal"
        resolution_compatible += resolution_signal == "compatible"
        resolution_conflict += resolution_signal == "conflict_signal"
        codec_compatible += codec_signal == "compatible"
        codec_conflict += codec_signal == "conflict_signal"
        items.append(MetadataEnrichmentItem(
            content_sha256=item.local.content_sha256,
            g2a_outcome=item.outcome,
            metadata_outcome=outcome,
            candidate_count=candidate_count,
            duration_signal=duration_signal,
            resolution_signal=resolution_signal,
            codec_signal=codec_signal,
        ))
    return MetadataEnrichmentReport(
        items=tuple(items),
        summary=MetadataEnrichmentSummary(
            possible_reviewed=possible_reviewed,
            ambiguous_reviewed=ambiguous_reviewed,
            metadata_consistent=metadata_consistent,
            metadata_conflict_signal=metadata_conflict,
            metadata_mixed_signal=metadata_mixed,
            metadata_unknown=metadata_unknown,
            metadata_not_compared=metadata_not_compared,
            not_enriched_no_local_metadata=no_local_metadata,
            duration_compatible=duration_compatible,
            duration_conflict_signal=duration_conflict,
            resolution_compatible=resolution_compatible,
            resolution_conflict_signal=resolution_conflict,
            codec_compatible=codec_compatible,
            codec_conflict_signal=codec_conflict,
        ),
    )

def validate_catalog_timeout(timeout: float) -> float:
    """Validate the shared catalog/auth timeout without accepting bools or non-finite values."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise CorrelationError("invalid_timeout")
    try:
        finite = math.isfinite(float(timeout))
    except (TypeError, ValueError):
        raise CorrelationError("invalid_timeout") from None
    if not finite or timeout <= 0 or timeout > MAX_CATALOG_TIMEOUT_SECONDS:
        raise CorrelationError("invalid_timeout")
    return float(timeout)


class FireshareAdminCatalogClient:
    """Single-session, read-only catalog reader with an injected HTTP session.

    ``login`` is the only POST and exists solely to create the admin session.
    The caller must explicitly ask for it; no upload or metadata mutation method
    is implemented here.
    """

    def __init__(self, endpoint: str, *, session: Any, timeout: float = 10.0) -> None:
        try:
            self._endpoint = normalize_endpoint(endpoint)
        except Exception:
            raise CorrelationError("invalid_endpoint") from None
        self._session = session
        self._timeout = validate_catalog_timeout(timeout)

    def login(self, username: str, password: str) -> None:
        if not isinstance(username, str) or not username or not isinstance(password, str) or not password:
            raise CorrelationError("credentials_required")
        try:
            response = self._session.post(
                f"{self._endpoint}/api/login",
                json={"username": username, "password": password},
                timeout=self._timeout, verify=True, allow_redirects=False,
            )
        except Exception:
            raise CorrelationError("login_transport_error") from None
        if response.status_code != 200:
            raise CorrelationError(_http_error_code(response.status_code, auth=True))

    def verify_admin(self) -> None:
        try:
            response = self._session.get(
                f"{self._endpoint}/api/loggedin",
                timeout=self._timeout, verify=True, allow_redirects=False,
            )
        except Exception:
            raise CorrelationError("auth_transport_error") from None
        if response.status_code != 200:
            raise CorrelationError(_http_error_code(response.status_code, auth=True))
        body = _response_json(response, "auth_invalid_schema")
        if not isinstance(body, dict):
            raise CorrelationError("auth_invalid_schema")
        permissions = body.get("permissions")
        if (
            body.get("authenticated") is not True
            or body.get("admin") is not True
            or not isinstance(permissions, list)
            or any(not isinstance(item, str) for item in permissions)
        ):
            raise CorrelationError("admin_required")

    def fetch_catalog(self) -> tuple[RemoteCatalogVideo, ...]:
        try:
            response = self._session.get(
                f"{self._endpoint}/api/videos",
                params={"sort": "updated_at desc"},
                timeout=self._timeout, verify=True, allow_redirects=False,
            )
        except Exception:
            raise CorrelationError("catalog_transport_error") from None
        if response.status_code != 200:
            raise CorrelationError(_http_error_code(response.status_code, auth=False))
        body = _response_json(response, "catalog_invalid_json")
        if not isinstance(body, dict) or not isinstance(body.get("videos"), list):
            raise CorrelationError("catalog_invalid_schema")
        videos = body["videos"]
        if len(videos) > MAX_CATALOG_RECORDS:
            raise CorrelationError("catalog_too_large")
        result: list[RemoteCatalogVideo] = []
        seen_ids: set[str] = set()
        for item in videos:
            parsed = _parse_catalog_record(item)
            if parsed is None or parsed[0] in seen_ids:
                raise CorrelationError("catalog_invalid_schema")
            seen_ids.add(parsed[0])
            result.append(parsed[1])
        return tuple(result)

    def fetch_default_video_privacy(self) -> bool:
        """Read only app_config.video_defaults.private from GET /api/admin/config.

        Never returns or exposes any other settings or secrets from the response.
        """
        try:
            response = self._session.get(
                f"{self._endpoint}/api/admin/config",
                timeout=self._timeout, verify=True, allow_redirects=False,
            )
        except Exception:
            raise CorrelationError("config_transport_error") from None
        if response.status_code != 200:
            raise CorrelationError(_http_error_code(response.status_code, auth=True))
        body = _response_json(response, "config_invalid_json")
        if not isinstance(body, dict):
            raise CorrelationError("privacy_config_invalid_schema")
        app_config = body.get("app_config")
        if not isinstance(app_config, dict):
            raise CorrelationError("privacy_config_invalid_schema")
        video_defaults = app_config.get("video_defaults")
        if not isinstance(video_defaults, dict):
            raise CorrelationError("privacy_config_invalid_schema")
        private = video_defaults.get("private")
        if not isinstance(private, bool):
            raise CorrelationError("privacy_config_invalid_schema")
        return private

def _response_json(response: Any, invalid_code: str) -> Any:
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        if len(content) > MAX_CATALOG_RESPONSE_BYTES:
            raise CorrelationError("catalog_too_large")
        try:
            return json.loads(bytes(content).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            raise CorrelationError(invalid_code) from None
    try:
        return response.json()
    except Exception:
        raise CorrelationError(invalid_code) from None

def _parse_remote_duration(value: Any) -> tuple[float | None, str]:
    """Return (seconds, status); zero/unknown and malformed stay distinct."""
    if value is None:
        return None, "unavailable"
    if type(value) is bool or not isinstance(value, (int, float)):
        return None, "malformed"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, "malformed"
    if not math.isfinite(number) or number < 0:
        return None, "malformed"
    if number == 0:
        return None, "unknown_zero"
    return number, "ok"

def _parse_remote_dimension(value: Any) -> tuple[int | None, str]:
    """Return (pixels, status); zero/unknown and malformed stay distinct."""
    if value is None:
        return None, "unavailable"
    if type(value) is bool or not isinstance(value, (int, float)):
        return None, "malformed"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, "malformed"
    if not math.isfinite(number) or number < 0:
        return None, "malformed"
    if number == 0:
        return None, "unknown_zero"
    if not number.is_integer():
        return None, "malformed"
    return int(number), "ok"

def _parse_remote_codec(value: Any) -> tuple[str | None, str]:
    """Return (normalized label, status); browser and ffprobe names are both accepted."""
    if value is None:
        return None, "unavailable"
    if not isinstance(value, str):
        return None, "malformed"
    text = value.strip()
    if not text:
        return None, "malformed"
    if len(text) > 128 or any(ord(character) < 32 for character in text):
        return None, "malformed"
    return text, "ok"

def _dimensions_status(width_status: str, height_status: str) -> str:
    if "malformed" in (width_status, height_status):
        return "malformed"
    if width_status == "ok" and height_status == "ok":
        return "ok"
    if width_status == "ok" or height_status == "ok":
        return "partial"
    if width_status == "unknown_zero" and height_status == "unknown_zero":
        return "unknown_zero"
    return "unavailable"

def _parse_catalog_record(item: Any) -> tuple[str, RemoteCatalogVideo] | None:
    if not isinstance(item, dict):
        return None
    video_id = item.get("video_id")
    path = item.get("path")
    extension = item.get("extension")
    available = item.get("available")
    recorded_at = item.get("recorded_at")
    info = item.get("info")
    if not isinstance(video_id, str) or not _ID_RE.fullmatch(video_id):
        return None
    if not isinstance(path, str) or not path.strip() or len(path) > 4096:
        return None
    if not isinstance(extension, str) or not extension.strip() or len(extension) > 32:
        return None
    if type(available) is not bool:
        return None
    for field in ("recorded_at", "created_at", "updated_at"):
        value = item.get(field)
        if value is not None and not isinstance(value, str):
            return None
    if not isinstance(info, dict):
        return None
    title = info.get("title")
    private = info.get("private")
    if title is not None and not isinstance(title, str):
        return None
    if private is not None and type(private) is not bool:
        return None
    duration, duration_status = _parse_remote_duration(info.get("duration"))
    width, width_status = _parse_remote_dimension(info.get("width"))
    height, height_status = _parse_remote_dimension(info.get("height"))
    codec, codec_status = _parse_remote_codec(info.get("codec"))
    return video_id.lower(), RemoteCatalogVideo(
        path=path, extension=extension.lower(), available=available,
        recorded_at=recorded_at, title=title,
        duration_seconds=duration, width=width, height=height, codec=codec,
        duration_status=duration_status,
        dimensions_status=_dimensions_status(width_status, height_status),
        codec_status=codec_status,
    )

def summarize_remote_metadata_quality(
    videos: Iterable[RemoteCatalogVideo],
) -> RemoteMetadataQuality:
    """Count optional metadata availability without exposing any catalog value."""
    records = duration_ok = duration_unavailable = duration_zero = duration_bad = 0
    dimensions_ok = dimensions_partial = dimensions_unavailable = dimensions_bad = 0
    codec_ok = codec_unavailable = codec_bad = 0
    for video in videos:
        records += 1
        if video.duration_status == "ok":
            duration_ok += 1
        elif video.duration_status == "unknown_zero":
            duration_zero += 1
        elif video.duration_status == "malformed":
            duration_bad += 1
        else:
            duration_unavailable += 1
        if video.dimensions_status == "ok":
            dimensions_ok += 1
        elif video.dimensions_status == "partial":
            dimensions_partial += 1
        elif video.dimensions_status == "malformed":
            dimensions_bad += 1
        else:
            dimensions_unavailable += 1
        if video.codec_status == "ok":
            codec_ok += 1
        elif video.codec_status == "malformed":
            codec_bad += 1
        else:
            codec_unavailable += 1
    return RemoteMetadataQuality(
        records=records,
        duration_ok=duration_ok,
        duration_unavailable=duration_unavailable,
        duration_unknown_zero=duration_zero,
        duration_malformed=duration_bad,
        dimensions_ok=dimensions_ok,
        dimensions_partial=dimensions_partial,
        dimensions_unavailable=dimensions_unavailable,
        dimensions_malformed=dimensions_bad,
        codec_ok=codec_ok,
        codec_unavailable=codec_unavailable,
        codec_malformed=codec_bad,
    )

def _http_error_code(status: int, *, auth: bool) -> str:
    if status in (401, 403):
        return "auth_or_permission_denied"
    if auth:
        return "login_failed"
    if status >= 500:
        return "server_error"
    return "unexpected_http_status"
