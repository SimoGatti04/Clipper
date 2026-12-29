"""Offline, lossless staging of legacy P0 records as unverified evidence."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .inventory import DatabaseError, _connect


class LegacyEvidenceError(ValueError):
    """Legacy evidence is malformed, inconsistent, or changed during reading."""


@dataclass(frozen=True)
class LegacyImportResult:
    import_id: int
    idempotent: bool
    processed_records: int
    journal_records: int
    processed_sha256: str
    journal_sha256: str


def _read_json(path: str | os.PathLike[str], label: str) -> tuple[dict[str, Any], str, str]:
    file_path = Path(path).expanduser()
    descriptor = None
    try:
        descriptor = os.open(file_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise LegacyEvidenceError(f"{label} must be a regular, non-symlink file")
        with os.fdopen(descriptor, "rb", closefd=True) as stream:
            descriptor = None
            raw = stream.read()
            after = os.fstat(stream.fileno())
    except LegacyEvidenceError:
        raise
    except OSError as error:
        raise LegacyEvidenceError(f"cannot read {label}; no evidence was imported") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ) or len(raw) != before.st_size:
        raise LegacyEvidenceError(f"{label} changed while being read; no evidence was imported")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise LegacyEvidenceError(f"{label} is not valid unambiguous UTF-8 JSON") from error
    if not isinstance(data, dict):
        raise LegacyEvidenceError(f"{label} root must be a JSON object")
    return data, hashlib.sha256(raw).hexdigest(), file_path.name


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _validate_processed(data: dict[str, Any]) -> None:
    for key, entry in data.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            raise LegacyEvidenceError("processed log entries must map string keys to objects")
        if "destination" in entry and not isinstance(entry["destination"], str):
            raise LegacyEvidenceError(f"processed log entry {key!r} has invalid destination")
        if "filename" in entry and not isinstance(entry["filename"], str):
            raise LegacyEvidenceError(f"processed log entry {key!r} has invalid filename")
        if "size" in entry and (isinstance(entry["size"], bool) or not isinstance(entry["size"], int) or entry["size"] < 0):
            raise LegacyEvidenceError(f"processed log entry {key!r} has invalid size")
        if "fireshare_video_id" in entry and not isinstance(entry["fireshare_video_id"], str):
            raise LegacyEvidenceError(f"processed log entry {key!r} has invalid Fireshare reference")


def _validate_journal(data: dict[str, Any]) -> None:
    required = {"video_id", "filename", "size", "title", "recorded_at", "game_name", "state"}
    for key, entry in data.items():
        if not isinstance(key, str) or not key or not isinstance(entry, dict):
            raise LegacyEvidenceError("upload journal entries must map video IDs to objects")
        if not required.issubset(entry) or entry.get("video_id") != key:
            raise LegacyEvidenceError(f"upload journal entry {key!r} has inconsistent identity fields")
        if not isinstance(entry["filename"], str) or not isinstance(entry["title"], str):
            raise LegacyEvidenceError(f"upload journal entry {key!r} has invalid text fields")
        size = entry["size"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise LegacyEvidenceError(f"upload journal entry {key!r} has invalid size")
        if entry["recorded_at"] is not None and not isinstance(entry["recorded_at"], str):
            raise LegacyEvidenceError(f"upload journal entry {key!r} has invalid recorded_at")
        if entry["game_name"] is not None and not isinstance(entry["game_name"], str):
            raise LegacyEvidenceError(f"upload journal entry {key!r} has invalid game_name")
        if entry["state"] not in {"pending", "accepted", "finalized"}:
            raise LegacyEvidenceError(f"upload journal entry {key!r} has unsupported state")


def import_legacy_evidence(
    processed_path: str | os.PathLike[str],
    journal_path: str | os.PathLike[str],
    *,
    database_path: str | os.PathLike[str] | None = None,
) -> LegacyImportResult:
    """Stage both P0 JSON files atomically; this does not verify local or remote state."""
    from .inventory import default_database_path

    processed, processed_hash, processed_name = _read_json(processed_path, "processed log")
    journal, journal_hash, journal_name = _read_json(journal_path, "upload journal")
    _validate_processed(processed)
    _validate_journal(journal)
    db_path = Path(database_path) if database_path is not None else default_database_path()
    try:
        connection = _connect(db_path)
    except DatabaseError:
        raise
    try:
        connection.execute("BEGIN IMMEDIATE")
        prior = connection.execute(
            "SELECT import_id FROM legacy_imports WHERE processed_sha256=? AND journal_sha256=?",
            (processed_hash, journal_hash),
        ).fetchone()
        if prior:
            connection.commit()
            return LegacyImportResult(prior["import_id"], True, len(processed), len(journal), processed_hash, journal_hash)
        cursor = connection.execute(
            "INSERT INTO legacy_imports(processed_sha256,journal_sha256,processed_name,journal_name,imported_at) "
            "VALUES(?,?,?,?,?)",
            (processed_hash, journal_hash, processed_name, journal_name, datetime.now(timezone.utc).isoformat()),
        )
        import_id = cursor.lastrowid
        for kind, records in (("processed", processed), ("upload_journal", journal)):
            for key, payload in records.items():
                state = payload.get("state") if kind == "upload_journal" else None
                connection.execute(
                    "INSERT INTO legacy_evidence(import_id,kind,legacy_key,legacy_state,payload_json) "
                    "VALUES(?,?,?,?,?)",
                    (import_id, kind, key, state, json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
                )
        connection.commit()
        return LegacyImportResult(import_id, False, len(processed), len(journal), processed_hash, journal_hash)
    except sqlite3.Error as error:
        connection.rollback()
        raise LegacyEvidenceError("SQLite staging failed; transaction rolled back") from error
    finally:
        connection.close()
