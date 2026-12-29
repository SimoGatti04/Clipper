"""One-shot, local-only F1 coordination for a registered source."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .volume_identity import resolve_volume_identity

from .inventory import (
    ContentVerificationError, ContentVerification, DatabaseError, ImportPolicy,
    InventoryScanError, SourceChangedError, SourceUnavailableError,
    _connect, _readonly_connection, default_database_path, scan_source, verify_content,
)


@dataclass(frozen=True)
class RunItem:
    relative_path: str
    outcome: str
    sha256: str | None = None
    remote_state: str = "unknown"
    newly_verified: bool = False
    already_verified: bool = False


@dataclass(frozen=True)
class LocalRunResult:
    volume_id: str
    policy: ImportPolicy | None
    scanned: int
    added: int
    items: tuple[RunItem, ...]
    error: str | None = None


def run_local_only(
    volume_id: str, *, database_path: str | Path | None = None,
    max_hash_files: int | None = None, max_hash_bytes: int | None = None,
) -> LocalRunResult:
    """Scan and locally verify eligible files; optional limits bound new hash attempts."""
    for name, value in (("max_hash_files", max_hash_files), ("max_hash_bytes", max_hash_bytes)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
            raise ValueError(f"{name} must be a positive integer")
    connection = _readonly_connection(database_path)
    if connection is None:
        raise SourceUnavailableError("no local inventory database; register the source first")
    try:
        source = connection.execute(
            "SELECT root_path, policy FROM sources WHERE volume_id = ?", (volume_id,)
        ).fetchone()
    finally:
        connection.close()
    if source is None:
        raise SourceUnavailableError("source ID is not registered; configure it before running")

    policy = ImportPolicy(source["policy"])
    try:
        scan = scan_source(source["root_path"], volume_id=volume_id, database_path=database_path,
                           identity_resolver=resolve_volume_identity)
    except (SourceUnavailableError, InventoryScanError, SourceChangedError) as error:
        outcome = "source_unavailable" if isinstance(error, SourceUnavailableError) else "source_changed"
        return LocalRunResult(volume_id, policy, 0, 0, (), outcome)

    items: list[RunItem] = []
    hash_attempts = 0
    bytes_attempted = 0
    # scan_source returns entries in sorted relative-path order. This makes
    # bounded invocations predictable and lets a rerun resume at the next item.
    for entry in scan.entries:
        if entry.disposition == "baseline" and not entry.review_required:
            items.append(RunItem(entry.relative_path, "baseline_untouched"))
            continue
        if entry.disposition != "pending_import":
            items.append(RunItem(entry.relative_path, "review_required"))
            continue
        already_verified = entry.verification_state == "verified" and bool(entry.sha256)
        if already_verified:
            verification = ContentVerification(
                volume_id, entry.relative_path, entry.sha256, entry.size, entry.review_required
            )
        else:
            if max_hash_files is not None and hash_attempts >= max_hash_files:
                items.append(RunItem(entry.relative_path, "deferred_hash_file_limit"))
                continue
            if max_hash_bytes is not None and bytes_attempted + entry.size > max_hash_bytes:
                items.append(RunItem(entry.relative_path, "deferred_hash_byte_limit"))
                continue
            # Charge before invoking verify_content, including a failed or
            # unstable attempt, so retries cannot bypass the invocation budget.
            hash_attempts += 1
            bytes_attempted += entry.size
            try:
                verification = verify_content(
                    volume_id, entry.relative_path, database_path=database_path,
                    identity_resolver=resolve_volume_identity,
                )
            except SourceUnavailableError:
                items.append(RunItem(entry.relative_path, "source_unavailable"))
                continue
            except SourceChangedError:
                items.append(RunItem(entry.relative_path, "source_changed"))
                continue
            except (ContentVerificationError, InventoryScanError):
                items.append(RunItem(entry.relative_path, "source_unavailable"))
                continue
        connection = _connect(Path(database_path) if database_path is not None else default_database_path())
        try:
            duplicate = connection.execute(
                "SELECT 1 FROM occurrences WHERE content_sha256=? AND verification_state='verified' "
                "AND NOT (volume_id=? AND relative_path=?) LIMIT 1",
                (verification.sha256, volume_id, entry.relative_path),
            ).fetchone()
        except sqlite3.Error as error:
            raise DatabaseError("cannot classify local content identity") from error
        finally:
            connection.close()
        if verification.review_required:
            outcome = "review_required"
        elif duplicate:
            outcome = "duplicate_exact_hash_local"
        else:
            outcome = "verified_pending"
        items.append(RunItem(
            entry.relative_path, outcome, verification.sha256, "unknown",
            newly_verified=not already_verified, already_verified=already_verified,
        ))

    return LocalRunResult(volume_id, policy, scan.discovered, scan.added, tuple(items))
