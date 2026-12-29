"""Append-only, sanitized Fireshare existence observations.

These records describe a read-only lookup observed at a point in time. They are
not complete-file identity, proof of absence, privacy checks, or upload grants.
The separate upload-operation reconciliation table remains authoritative for
upload intents and is deliberately not reused here.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .fireshare_remote import FireshareMediaKind, RemoteCheckState
from .inventory import (
    DatabaseError, LocalDeduplicatedCandidate, _readonly_connection, _require_v7_existence_schema,
)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ALLOWED_RESULTS = {
    RemoteCheckState.EXISTS.value,
    RemoteCheckState.ABSENT.value,
    RemoteCheckState.INDETERMINATE.value,
}

class ExistenceObservationError(ValueError):
    """Sanitized failure code without paths, hashes, endpoint, or remote data."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

@dataclass(frozen=True)
class ObservationWriteResult:
    observation_id: int
    inserted: bool

@dataclass(frozen=True)
class ExistenceObservationSummary:
    initialized: bool
    total_observations: int
    remote_exists_candidate: int
    reported_absent_at_check_time: int
    indeterminate: int
    latest_checked_at: str | None

@dataclass(frozen=True)
class ExistenceObservation:
    observation_id: int
    endpoint: str
    content_sha256: str
    media_kind: str
    fireshare_id: str
    result: str
    checked_at: str
    error_code: str | None

def normalize_endpoint(endpoint: str) -> str:
    """Return a clean HTTPS origin suitable as a stable observation key."""
    try:
        parsed = urlsplit(endpoint) if isinstance(endpoint, str) else None
    except ValueError:
        parsed = None
    if (
        parsed is None or endpoint != endpoint.strip()
        or any(character.isspace() or ord(character) < 32 for character in endpoint)
        or "\\" in endpoint or parsed.scheme.lower() != "https"
        or not parsed.netloc or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.path not in ("", "/") or parsed.query or parsed.fragment
    ):
        raise ExistenceObservationError("invalid_endpoint")
    try:
        _ = parsed.port
    except ValueError:
        raise ExistenceObservationError("invalid_endpoint") from None
    return f"https://{parsed.netloc.lower()}"

def _normalize_sha256(value: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ExistenceObservationError("invalid_content_sha256")
    return value.lower()

def _normalize_id(value: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ExistenceObservationError("invalid_fireshare_id")
    return value.lower()

def _normalize_kind(value: FireshareMediaKind | str) -> str:
    if isinstance(value, FireshareMediaKind):
        return value.value
    if isinstance(value, str) and value in {item.value for item in FireshareMediaKind}:
        return value
    raise ExistenceObservationError("invalid_media_kind")

def _normalize_result(value: RemoteCheckState | str) -> str:
    if isinstance(value, RemoteCheckState):
        value = value.value
    if value not in _ALLOWED_RESULTS:
        raise ExistenceObservationError("invalid_result")
    return value

def _normalize_checked_at(value: str | datetime | None) -> str:
    if value is None:
        moment = datetime.now(timezone.utc)
    elif isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value == value.strip():
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ExistenceObservationError("invalid_checked_at") from None
    else:
        raise ExistenceObservationError("invalid_checked_at")
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ExistenceObservationError("checked_at_timezone_required")
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")

def _normalize_error_code(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _ERROR_CODE_RE.fullmatch(value):
        raise ExistenceObservationError("invalid_error_code")
    return value

def _observation_key(
    *, endpoint: str, content_sha256: str, media_kind: FireshareMediaKind | str,
    fireshare_id: str,
) -> tuple[str, str, str, str]:
    return (
        normalize_endpoint(endpoint), _normalize_sha256(content_sha256),
        _normalize_kind(media_kind), _normalize_id(fireshare_id),
    )

def validate_existence_observation_target(*, database_path: str | Path) -> None:
    """Validate an existing v7 journal before any caller performs a live GET.

    This is read-only: it never migrates, creates, or modifies a database.
    """
    connection = None
    try:
        connection = _readonly_connection(database_path)
        if connection is None:
            raise ExistenceObservationError("inventory_unavailable")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version != 7:
            raise ExistenceObservationError("schema_v7_required")
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise ExistenceObservationError("observation_schema_invalid") from None
    except ExistenceObservationError:
        raise
    except DatabaseError:
        raise ExistenceObservationError("inventory_unavailable") from None
    except sqlite3.Error:
        raise ExistenceObservationError("observation_schema_invalid") from None
    finally:
        if connection is not None:
            connection.close()

def record_existence_observation(
    *, database_path: str | Path, endpoint: str, content_sha256: str,
    media_kind: FireshareMediaKind | str, fireshare_id: str,
    result: RemoteCheckState | str, checked_at: str | datetime | None = None,
    error_code: str | None = None,
) -> ObservationWriteResult:
    """Append one immutable observation to an explicitly migrated v7 database.

    This function never opens media, performs network I/O, scans inventory, or
    migrates a database. Same-key observations must advance in checked_at time;
    an exact duplicate is idempotent and a conflicting or older timestamp fails
    closed. No caller-supplied privacy or upload authority is accepted.
    """
    written_endpoint, sha256, kind, normalized_id = _observation_key(
        endpoint=endpoint, content_sha256=content_sha256,
        media_kind=media_kind, fireshare_id=fireshare_id,
    )
    normalized_result = _normalize_result(result)
    normalized_checked_at = _normalize_checked_at(checked_at)
    normalized_error = _normalize_error_code(error_code)
    if normalized_result != RemoteCheckState.INDETERMINATE.value and normalized_error is not None:
        raise ExistenceObservationError("error_code_not_allowed_for_result")
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise ExistenceObservationError("inventory_unavailable")
    connection = None
    try:
        connection = sqlite3.connect(path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version != 7:
            raise ExistenceObservationError("schema_v7_required")
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise ExistenceObservationError("observation_schema_invalid") from None
        connection.execute("BEGIN IMMEDIATE")
        try:
            latest = connection.execute(
                "SELECT observation_id,result,checked_at,error_code FROM fireshare_existence_observations "
                "WHERE endpoint=? AND content_sha256=? AND media_kind=? AND fireshare_id=? "
                "ORDER BY checked_at DESC, observation_id DESC LIMIT 1",
                (written_endpoint, sha256, kind, normalized_id),
            ).fetchone()
            if latest is not None:
                previous = datetime.fromisoformat(latest["checked_at"])
                current = datetime.fromisoformat(normalized_checked_at)
                if current < previous:
                    raise ExistenceObservationError("observation_time_regression")
                if current == previous:
                    if latest["result"] == normalized_result and latest["error_code"] == normalized_error:
                        connection.rollback()
                        return ObservationWriteResult(latest["observation_id"], False)
                    raise ExistenceObservationError("observation_time_conflict")
            cursor = connection.execute(
                "INSERT INTO fireshare_existence_observations "
                "(endpoint,content_sha256,media_kind,fireshare_id,result,checked_at,error_code,"
                "privacy,exact_content_verified,upload_authorized) "
                "VALUES(?,?,?,?,?,?,?, 'unverified', 0, 0)",
                (written_endpoint, sha256, kind, normalized_id, normalized_result,
                 normalized_checked_at, normalized_error),
            )
            observation_id = cursor.lastrowid
            connection.commit()
            return ObservationWriteResult(int(observation_id), True)
        except Exception:
            connection.rollback()
            raise
    except ExistenceObservationError:
        raise
    except sqlite3.Error:
        raise ExistenceObservationError("observation_write_failed") from None
    finally:
        if connection is not None:
            connection.close()

def read_existence_observation_summary(
    *, database_path: str | Path,
) -> ExistenceObservationSummary:
    """Read aggregate append-only counts without exposing keys or inventing a current truth."""
    connection = _readonly_connection(database_path)
    if connection is None:
        raise DatabaseError("inventory database is unavailable")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version < 7:
            return ExistenceObservationSummary(False, 0, 0, 0, 0, None)
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise ExistenceObservationError("observation_schema_invalid") from None
        totals = connection.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN result='remote_exists_candidate' THEN 1 ELSE 0 END), 0) AS exists_count, "
            "COALESCE(SUM(CASE WHEN result='reported_absent_at_check_time' THEN 1 ELSE 0 END), 0) AS absent_count, "
            "COALESCE(SUM(CASE WHEN result='indeterminate' THEN 1 ELSE 0 END), 0) AS indeterminate_count, "
            "MAX(checked_at) AS latest FROM fireshare_existence_observations"
        ).fetchone()
        return ExistenceObservationSummary(
            True, totals["total"], totals["exists_count"], totals["absent_count"],
            totals["indeterminate_count"], totals["latest"],
        )
    except ExistenceObservationError:
        raise
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        raise DatabaseError("cannot aggregate existence observations") from None
    finally:
        connection.close()

def read_latest_existence_observation(
    *, database_path: str | Path, endpoint: str, content_sha256: str,
    media_kind: FireshareMediaKind | str, fireshare_id: str,
) -> ExistenceObservation | None:
    """Read one latest keyed observation read-only, or None on a v6 database."""
    written_endpoint, sha256, kind, normalized_id = _observation_key(
        endpoint=endpoint, content_sha256=content_sha256,
        media_kind=media_kind, fireshare_id=fireshare_id,
    )
    connection = _readonly_connection(database_path)
    if connection is None:
        raise DatabaseError("inventory database is unavailable")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version < 7:
            return None
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise ExistenceObservationError("observation_schema_invalid") from None
        row = connection.execute(
            "SELECT observation_id,endpoint,content_sha256,media_kind,fireshare_id,result,checked_at,error_code "
            "FROM fireshare_existence_observations "
            "WHERE endpoint=? AND content_sha256=? AND media_kind=? AND fireshare_id=? "
            "ORDER BY checked_at DESC, observation_id DESC LIMIT 1",
            (written_endpoint, sha256, kind, normalized_id),
        ).fetchone()
        if row is None:
            return None
        return ExistenceObservation(
            row["observation_id"], row["endpoint"], row["content_sha256"],
            row["media_kind"], row["fireshare_id"], row["result"],
            row["checked_at"], row["error_code"],
        )
    except ExistenceObservationError:
        raise
    except sqlite3.Error:
        raise DatabaseError("cannot read existence observation") from None
    finally:
        connection.close()

@dataclass(frozen=True)
class ReconcileProgress:
    local_video_groups: int
    observed_groups: int
    never_observed_groups: int
    latest_exists_candidate: int
    latest_absent_at_check_time: int
    latest_indeterminate: int
    remote_state: str = "unknown"
    capability_types: str = "not_checked"

@dataclass(frozen=True)
class ReconcileAuditCategory:
    extension: str
    total_groups: int
    remote_exists_candidate: int
    reported_absent_at_check_time: int
    indeterminate: int
    never_observed: int

@dataclass(frozen=True)
class ReconcileAudit:
    local_video_groups: int
    observed_groups: int
    never_observed_groups: int
    categories: tuple[ReconcileAuditCategory, ...]
    remote_state: str = "unknown"
    capability_types: str = "not_checked"
    exact_content_verified: bool = False
    privacy: str = "unverified"
    source_mount_verified: bool = False
    upload_authorized: bool = False

def _local_video_extension(relative_path: str) -> str | None:
    """Return the lowercase final extension for an eligible local video path."""
    if not isinstance(relative_path, str):
        return None
    basename = relative_path.rsplit("/", 1)[-1]
    if "." not in basename:
        return None
    extension = basename.rsplit(".", 1)[-1].lower()
    if not extension:
        return None
    return extension



def select_next_unobserved_video_candidate(
    *, database_path: str | Path, endpoint: str, supported_video_types: tuple[str, ...],
) -> LocalDeduplicatedCandidate | None:
    """Select the first eligible supported video SHA group with no endpoint observation.

    All stored outcomes, including indeterminate, suppress automatic rechecks.
    The result is only a selection; source identity/fingerprint checks still follow.
    """
    from .inventory import select_local_deduplicated_video_candidate

    normalized_endpoint = normalize_endpoint(endpoint)
    try:
        return select_local_deduplicated_video_candidate(
            database_path=database_path, supported_video_types=supported_video_types,
            candidate_position=1, exclude_observed_endpoint=normalized_endpoint,
        )
    except DatabaseError:
        raise ExistenceObservationError("observation_selection_failed") from None


def has_existence_observation_for_group(
    *, database_path: str | Path, endpoint: str, content_sha256: str,
    media_kind: FireshareMediaKind | str,
) -> bool:
    normalized_endpoint = normalize_endpoint(endpoint)
    sha256 = _normalize_sha256(content_sha256)
    kind = _normalize_kind(media_kind)
    connection = None
    try:
        connection = _readonly_connection(database_path)
        if connection is None or connection.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise ExistenceObservationError("schema_v7_required")
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise ExistenceObservationError("observation_schema_invalid") from None
        row = connection.execute(
            "SELECT 1 FROM fireshare_existence_observations "
            "WHERE endpoint=? AND content_sha256=? AND media_kind=? LIMIT 1",
            (normalized_endpoint, sha256, kind),
        ).fetchone()
        return row is not None
    except ExistenceObservationError:
        raise
    except (DatabaseError, sqlite3.Error):
        raise ExistenceObservationError("observation_read_failed") from None
    finally:
        if connection is not None:
            connection.close()


def read_reconcile_audit(
    *, database_path: str | Path, endpoint: str,
) -> ReconcileAudit:
    """Aggregate latest remote state by local video extension without network or media access.

    Each eligible SHA-256 group is counted once. A group with one local extension
    belongs to that extension; a group with multiple extensions belongs to
    ``mixed``. This is a read-only view and does not prove remote content identity,
    current remote state, server format support, privacy, or upload authority.
    """
    from .inventory import _ELIGIBLE_HISTORIC_RECONCILIATION, _KNOWN_VIDEO_TYPES

    normalized_endpoint = normalize_endpoint(endpoint)
    connection = None
    try:
        connection = _readonly_connection(database_path)
        if connection is None:
            raise ExistenceObservationError("inventory_unavailable")
        if connection.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise ExistenceObservationError("schema_v7_required")
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise ExistenceObservationError("observation_schema_invalid") from None
        connection.execute("BEGIN")
        suffixes = tuple(f"*.{item}" for item in sorted(_KNOWN_VIDEO_TYPES))
        predicates = " OR ".join("lower(o.relative_path) GLOB ?" for _ in suffixes)
        rows = connection.execute(
            "WITH eligible_occurrences AS ("
            "SELECT DISTINCT o.content_sha256 AS content_sha256, o.relative_path AS relative_path "
            "FROM occurrences o JOIN sources s ON s.volume_id=o.volume_id "
            f"WHERE {_ELIGIBLE_HISTORIC_RECONCILIATION} AND ({predicates})"
            "), latest AS ("
            "SELECT content_sha256,result,ROW_NUMBER() OVER (PARTITION BY content_sha256 "
            "ORDER BY checked_at DESC,observation_id DESC) AS rn "
            "FROM fireshare_existence_observations WHERE endpoint=? AND media_kind='video'"
            ") SELECT e.content_sha256,e.relative_path,latest.result "
            "FROM eligible_occurrences e LEFT JOIN latest "
            "ON latest.content_sha256=e.content_sha256 AND latest.rn=1 "
            "ORDER BY e.content_sha256 COLLATE BINARY, e.relative_path COLLATE BINARY",
            (*suffixes, normalized_endpoint),
        ).fetchall()
        extensions_by_group: dict[str, set[str]] = {}
        latest_by_group: dict[str, str] = {}
        for row in rows:
            sha256 = row["content_sha256"]
            extension = _local_video_extension(row["relative_path"])
            if extension is None or extension not in _KNOWN_VIDEO_TYPES:
                raise ExistenceObservationError("audit_read_failed")
            extensions_by_group.setdefault(sha256, set()).add(extension)
            latest_by_group.setdefault(
                sha256, row["result"] if row["result"] is not None else "never_observed",
            )
        grouped: dict[str, dict[str, int]] = {}
        for sha256, extensions in extensions_by_group.items():
            category = next(iter(extensions)) if len(extensions) == 1 else "mixed"
            counts = grouped.setdefault(category, {
                "total_groups": 0,
                "remote_exists_candidate": 0,
                "reported_absent_at_check_time": 0,
                "indeterminate": 0,
                "never_observed": 0,
            })
            counts["total_groups"] += 1
            counts[latest_by_group[sha256]] += 1
        categories = tuple(
            ReconcileAuditCategory(
                extension=extension,
                total_groups=counts["total_groups"],
                remote_exists_candidate=counts["remote_exists_candidate"],
                reported_absent_at_check_time=counts["reported_absent_at_check_time"],
                indeterminate=counts["indeterminate"],
                never_observed=counts["never_observed"],
            )
            for extension, counts in sorted(grouped.items())
        )
        total = sum(item.total_groups for item in categories)
        never = sum(item.never_observed for item in categories)
        return ReconcileAudit(
            local_video_groups=total,
            observed_groups=total - never,
            never_observed_groups=never,
            categories=categories,
        )
    except ExistenceObservationError:
        raise
    except (DatabaseError, sqlite3.Error, KeyError, TypeError, ValueError):
        raise ExistenceObservationError("audit_read_failed") from None
    finally:
        if connection is not None:
            connection.close()

def read_reconcile_progress(
    *, database_path: str | Path, endpoint: str,
) -> ReconcileProgress:
    """Read endpoint-scoped distinct-video-group progress without media/network access."""
    from .inventory import _ELIGIBLE_HISTORIC_RECONCILIATION, _KNOWN_VIDEO_TYPES

    normalized_endpoint = normalize_endpoint(endpoint)
    connection = None
    try:
        connection = _readonly_connection(database_path)
        if connection is None:
            raise ExistenceObservationError("inventory_unavailable")
        if connection.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise ExistenceObservationError("schema_v7_required")
        try:
            _require_v7_existence_schema(connection)
        except DatabaseError:
            raise ExistenceObservationError("observation_schema_invalid") from None
        connection.execute("BEGIN")
        suffixes = tuple(f"*.{item}" for item in sorted(_KNOWN_VIDEO_TYPES))
        predicates = " OR ".join("lower(o.relative_path) GLOB ?" for _ in suffixes)
        row = connection.execute(
            "WITH local_groups AS ("
            "SELECT DISTINCT o.content_sha256 FROM occurrences o JOIN sources s ON s.volume_id=o.volume_id "
            f"WHERE {_ELIGIBLE_HISTORIC_RECONCILIATION} AND ({predicates})"
            "), latest AS ("
            "SELECT content_sha256,result,ROW_NUMBER() OVER (PARTITION BY content_sha256 "
            "ORDER BY checked_at DESC,observation_id DESC) AS rn "
            "FROM fireshare_existence_observations WHERE endpoint=? AND media_kind='video'"
            ") SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN latest.result IS NOT NULL THEN 1 ELSE 0 END),0) AS observed, "
            "COALESCE(SUM(CASE WHEN latest.result='remote_exists_candidate' THEN 1 ELSE 0 END),0) AS exists_count, "
            "COALESCE(SUM(CASE WHEN latest.result='reported_absent_at_check_time' THEN 1 ELSE 0 END),0) AS absent_count, "
            "COALESCE(SUM(CASE WHEN latest.result='indeterminate' THEN 1 ELSE 0 END),0) AS indeterminate_count "
            "FROM local_groups LEFT JOIN latest ON latest.content_sha256=local_groups.content_sha256 "
            "AND latest.rn=1",
            (*suffixes, normalized_endpoint),
        ).fetchone()
        total, observed = int(row["total"]), int(row["observed"])
        return ReconcileProgress(
            local_video_groups=total, observed_groups=observed,
            never_observed_groups=total-observed,
            latest_exists_candidate=int(row["exists_count"]),
            latest_absent_at_check_time=int(row["absent_count"]),
            latest_indeterminate=int(row["indeterminate_count"]),
        )
    except ExistenceObservationError:
        raise
    except (DatabaseError, sqlite3.Error, KeyError, TypeError, ValueError):
        raise ExistenceObservationError("progress_read_failed") from None
    finally:
        if connection is not None:
            connection.close()
