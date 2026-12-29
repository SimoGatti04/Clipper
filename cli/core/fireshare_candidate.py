"""Read one verified local occurrence to derive a Fireshare ID candidate only."""
from __future__ import annotations

import os
import re
import stat
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from .fireshare_identity import PREFIX_LIMIT, CandidateIDReadError, FireshareIDCandidate, derive_fireshare_id_candidate
from .inventory import (
    _paths_overlap,
    _readonly_connection,
    _root_path,
)
from .volume_identity import VolumeIdentity


class LocalFireshareCandidateError(ValueError):
    """Sanitized fail-closed result; code never contains source data."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _validate_relative_path(relative_path: str) -> tuple[str, ...]:
    if (
        not isinstance(relative_path, str)
        or not relative_path
        or relative_path != relative_path.strip()
        or relative_path.startswith("~")
        or "\\" in relative_path
        or "\x00" in relative_path
        or any(ord(character) < 32 for character in relative_path)
    ):
        raise LocalFireshareCandidateError("invalid_relative_path")
    parts = relative_path.split("/")
    if any(part in ("", ".", "..") for part in parts) or Path(relative_path).is_absolute():
        raise LocalFireshareCandidateError("invalid_relative_path")
    return tuple(parts)


def _fingerprint(details: os.stat_result) -> tuple[int, int, int, int]:
    return details.st_dev, details.st_ino, details.st_size, details.st_mtime_ns


def _open_nofollow(root: Path, parts: tuple[str, ...], expected_root: tuple[int, int, int, int]):
    """Open path component-by-component without following any source symlink."""
    nofollow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if nofollow is None or directory is None:
        raise LocalFireshareCandidateError("safe_open_unavailable")
    base_flags = os.O_RDONLY | nofollow | getattr(os, "O_CLOEXEC", 0)
    descriptors: list[int] = []
    try:
        root_fd = os.open(root, base_flags | directory)
        descriptors.append(root_fd)
        root_stat = os.fstat(root_fd)
        if not stat.S_ISDIR(root_stat.st_mode) or _fingerprint(root_stat) != expected_root:
            raise LocalFireshareCandidateError("source_root_changed")
        parent_fd = root_fd
        for part in parts[:-1]:
            child_fd = os.open(part, base_flags | directory, dir_fd=parent_fd)
            descriptors.append(child_fd)
            child_stat = os.fstat(child_fd)
            if not stat.S_ISDIR(child_stat.st_mode) or child_stat.st_dev != root_stat.st_dev:
                raise LocalFireshareCandidateError("source_path_changed")
            parent_fd = child_fd
        file_fd = os.open(parts[-1], base_flags, dir_fd=parent_fd)
        file_stat = os.fstat(file_fd)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_dev != root_stat.st_dev:
            os.close(file_fd)
            raise LocalFireshareCandidateError("source_file_changed")
        return file_fd, descriptors
    except LocalFireshareCandidateError:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
        raise
    except OSError:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
        raise LocalFireshareCandidateError("source_file_unavailable") from None


@dataclass(frozen=True)
class _VerifiedOccurrence:
    """Read-only stream plus the inventory identity it was validated against."""

    stream: Any
    root: Path
    db_path: Path
    source: Any
    occurrence: Any

@contextmanager
def _verified_occurrence_stream(
    *,
    volume_id: str,
    relative_path: str,
    database_path: str | os.PathLike[str],
    identity_resolver: Callable[[Path], VolumeIdentity],
    expected_content_sha256: str | None = None,
) -> Iterator[_VerifiedOccurrence]:
    """Validate one eligible occurrence and yield a no-follow read-only stream.

    The stream is owned by this context manager. On normal exit the file
    fingerprint, root path, persistent identity and (optionally) the selected
    inventory row are re-checked. Any failure raises a sanitized
    :class:`LocalFireshareCandidateError`.
    """
    if not isinstance(volume_id, str) or not volume_id or volume_id != volume_id.strip():
        raise LocalFireshareCandidateError("invalid_volume_id")
    parts = _validate_relative_path(relative_path)
    if expected_content_sha256 is not None and re.fullmatch(r"[0-9a-f]{64}", expected_content_sha256) is None:
        raise LocalFireshareCandidateError("expected_content_identity_invalid")
    if not callable(identity_resolver):
        raise LocalFireshareCandidateError("identity_resolver_required")
    try:
        db_path = Path(database_path).expanduser().resolve(strict=False)
        connection = _readonly_connection(db_path)
    except Exception:
        raise LocalFireshareCandidateError("inventory_unavailable") from None
    if connection is None:
        raise LocalFireshareCandidateError("inventory_unavailable")

    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (6, 7):
            raise LocalFireshareCandidateError("inventory_identity_schema_required")
        source = connection.execute(
            "SELECT root_path,device_id,policy,baseline_complete,identity_provider,persistent_volume_id "
            "FROM sources WHERE volume_id=?", (volume_id,),
        ).fetchone()
        occurrence = connection.execute(
            "SELECT disposition,verification_state,review_required,content_sha256,size,mtime_ns,device_id,inode "
            "FROM occurrences WHERE volume_id=? AND relative_path=?", (volume_id, relative_path),
        ).fetchone()
        content = None if occurrence is None else connection.execute(
            "SELECT size FROM contents WHERE sha256=?", (occurrence["content_sha256"],)
        ).fetchone()
    except LocalFireshareCandidateError:
        raise
    except (sqlite3.Error, KeyError, TypeError, ValueError):
        raise LocalFireshareCandidateError("inventory_invalid") from None
    finally:
        connection.close()

    if source is None or occurrence is None:
        raise LocalFireshareCandidateError("occurrence_not_registered")
    if (
        source["policy"] != "historic"
        or source["baseline_complete"] != 1
        or occurrence["disposition"] != "pending_import"
        or occurrence["verification_state"] != "verified"
        or occurrence["review_required"] != 0
        or not isinstance(occurrence["content_sha256"], str)
        or re.fullmatch(r"[0-9a-f]{64}", occurrence["content_sha256"]) is None
    ):
        raise LocalFireshareCandidateError("occurrence_not_eligible")
    if content is None or content["size"] != occurrence["size"]:
        raise LocalFireshareCandidateError("inventory_content_mismatch")
    if expected_content_sha256 is not None and occurrence["content_sha256"] != expected_content_sha256:
        raise LocalFireshareCandidateError("selected_content_changed")
    if not isinstance(source["root_path"], str) or not source["root_path"]:
        raise LocalFireshareCandidateError("source_unavailable")
    if (
        not isinstance(source["identity_provider"], str)
        or not source["identity_provider"].strip()
        or not isinstance(source["persistent_volume_id"], str)
        or not source["persistent_volume_id"].strip()
    ):
        raise LocalFireshareCandidateError("source_identity_unverified")
    if not isinstance(occurrence["size"], int) or occurrence["size"] < 0:
        raise LocalFireshareCandidateError("occurrence_fingerprint_invalid")

    stream = None
    file_fd = -1
    directory_fds: list[int] = []
    try:
        try:
            root, root_stat = _root_path(source["root_path"])
            if _paths_overlap(root, db_path):
                raise LocalFireshareCandidateError("inventory_overlaps_source")
            if root_stat.st_dev != source["device_id"]:
                raise LocalFireshareCandidateError("source_device_changed")
            expected_root = _fingerprint(root_stat)
            expected_file = (
                occurrence["device_id"], occurrence["inode"],
                occurrence["size"], occurrence["mtime_ns"],
            )
            expected_identity = (source["identity_provider"], source["persistent_volume_id"])
            _verify_identity(identity_resolver, root, expected_identity)
            file_fd, directory_fds = _open_nofollow(root, parts, expected_root)
            opened = os.fstat(file_fd)
            if _fingerprint(opened) != expected_file:
                raise LocalFireshareCandidateError("source_file_changed")
            stream = os.fdopen(file_fd, "rb")
            file_fd = -1
        except LocalFireshareCandidateError:
            raise
        except OSError:
            raise LocalFireshareCandidateError("source_file_unavailable") from None
        except Exception:
            raise LocalFireshareCandidateError("source_identity_or_read_failed") from None

        yield _VerifiedOccurrence(
            stream=stream, root=root, db_path=db_path,
            source=source, occurrence=occurrence,
        )

        finished = os.fstat(stream.fileno())
        if _fingerprint(finished) != expected_file:
            raise LocalFireshareCandidateError("source_file_changed")
        current_root, current_root_stat = _root_path(source["root_path"])
        if current_root != root or _fingerprint(current_root_stat) != expected_root:
            raise LocalFireshareCandidateError("source_root_changed")
        _verify_identity(identity_resolver, root, expected_identity)
        after_fd, after_directories = _open_nofollow(root, parts, expected_root)
        try:
            after_file = os.fstat(after_fd)
            if _fingerprint(after_file) != expected_file:
                raise LocalFireshareCandidateError("source_file_changed")
        finally:
            os.close(after_fd)
            for descriptor in reversed(after_directories):
                os.close(descriptor)
        if expected_content_sha256 is not None:
            latest_connection = _readonly_connection(db_path)
            if latest_connection is None:
                raise LocalFireshareCandidateError("inventory_unavailable")
            try:
                latest = latest_connection.execute(
                    "SELECT o.content_sha256,o.disposition,o.verification_state,o.review_required "
                    "FROM occurrences o WHERE o.volume_id=? AND o.relative_path=?",
                    (volume_id, relative_path),
                ).fetchone()
                if (
                    latest is None or latest["content_sha256"] != expected_content_sha256
                    or latest["disposition"] != "pending_import"
                    or latest["verification_state"] != "verified"
                    or latest["review_required"] != 0
                ):
                    raise LocalFireshareCandidateError("selected_content_changed")
            finally:
                latest_connection.close()
    finally:
        if stream is not None:
            stream.close()
        elif file_fd >= 0:
            os.close(file_fd)
        for descriptor in reversed(directory_fds):
            os.close(descriptor)

def candidate_for_verified_occurrence(
    *,
    volume_id: str,
    relative_path: str,
    database_path: str | os.PathLike[str],
    identity_resolver: Callable[[Path], VolumeIdentity],
    expected_content_sha256: str | None = None,
) -> FireshareIDCandidate:
    """Derive a bounded prefix-ID candidate from one eligible registered file.

    Reads only the existing schema-v6/v7 inventory in read-only mode. This does
    not prove full-file equivalence, inspect remote state, or persist anything.
    The identity resolver must establish the mounted persistent volume identity.
    """
    try:
        with _verified_occurrence_stream(
            volume_id=volume_id,
            relative_path=relative_path,
            database_path=database_path,
            identity_resolver=identity_resolver,
            expected_content_sha256=expected_content_sha256,
        ) as context:
            candidate = derive_fireshare_id_candidate(context.stream)
            expected_prefix_bytes = min(context.occurrence["size"], PREFIX_LIMIT)
            if candidate.bytes_consumed != expected_prefix_bytes:
                raise LocalFireshareCandidateError("source_file_changed")
            return candidate
    except LocalFireshareCandidateError:
        raise
    except CandidateIDReadError:
        raise LocalFireshareCandidateError("candidate_prefix_read_failed") from None
    except Exception:
        raise LocalFireshareCandidateError("source_identity_or_read_failed") from None

def _verify_identity(
    resolver: Callable[[Path], VolumeIdentity], root: Path,
    expected: tuple[str, str],
) -> None:
    try:
        current = resolver(root)
    except Exception:
        raise LocalFireshareCandidateError("source_identity_unavailable") from None
    if (
        not isinstance(current, VolumeIdentity)
        or (current.provider, current.persistent_id) != expected
    ):
        raise LocalFireshareCandidateError("source_identity_mismatch")
