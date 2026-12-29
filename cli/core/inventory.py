"""Durable, non-destructive inventory of one explicitly identified source."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Iterable


_SCHEMA_VERSION = 7
_TEMP_SUFFIXES = (".tmp", ".temp", ".part", ".partial", ".crdownload", "~")
_KNOWN_VIDEO_TYPES = {"avi", "m4v", "mkv", "mov", "mp4", "mpeg", "mpg", "webm"}
_V7_EXISTENCE_TABLE = "fireshare_existence_observations"
_V7_EXISTENCE_COLUMNS = {
    "observation_id", "endpoint", "content_sha256", "media_kind", "fireshare_id",
    "result", "checked_at", "error_code", "privacy", "exact_content_verified",
    "upload_authorized",
}
_V7_EXISTENCE_TRIGGERS = {
    "fireshare_existence_observations_no_update",
    "fireshare_existence_observations_no_delete",
}
_V7_EXISTENCE_TABLE_SQL = (
    "CREATE TABLE fireshare_existence_observations ("
    "observation_id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "endpoint TEXT NOT NULL CHECK(length(endpoint) > 0), "
    "content_sha256 TEXT NOT NULL CHECK(length(content_sha256) = 64), "
    "media_kind TEXT NOT NULL CHECK(media_kind IN ('video','image')), "
    "fireshare_id TEXT NOT NULL CHECK(length(fireshare_id) = 32), "
    "result TEXT NOT NULL CHECK(result IN "
    "('remote_exists_candidate','reported_absent_at_check_time','indeterminate')), "
    "checked_at TEXT NOT NULL, error_code TEXT, "
    "privacy TEXT NOT NULL CHECK(privacy = 'unverified'), "
    "exact_content_verified INTEGER NOT NULL DEFAULT 0 CHECK(exact_content_verified = 0), "
    "upload_authorized INTEGER NOT NULL DEFAULT 0 CHECK(upload_authorized = 0), "
    "UNIQUE(endpoint, content_sha256, media_kind, fireshare_id, checked_at))"
)
_V7_EXISTENCE_TRIGGER_SQL = {
    "fireshare_existence_observations_no_update": (
        "CREATE TRIGGER fireshare_existence_observations_no_update "
        "BEFORE UPDATE ON fireshare_existence_observations BEGIN "
        "SELECT RAISE(ABORT, 'immutable existence observations'); END"
    ),
    "fireshare_existence_observations_no_delete": (
        "CREATE TRIGGER fireshare_existence_observations_no_delete "
        "BEFORE DELETE ON fireshare_existence_observations BEGIN "
        "SELECT RAISE(ABORT, 'immutable existence observations'); END"
    ),
}

def _normalized_schema_sql(sql: str) -> str:
    return " ".join(sql.split()).lower()


class ImportPolicy(str, Enum):
    BASELINE = "baseline"
    HISTORIC = "historic"


class InventoryError(RuntimeError):
    """Base exception for a source that cannot be safely inventoried."""


class SourceUnavailableError(InventoryError):
    pass


class InventoryScanError(InventoryError):
    pass


class SourcePolicyError(InventoryError):
    pass


class SourceOverlapError(InventoryError):
    pass


class SourceChangedError(InventoryError):
    pass

class SourceIdentityMismatchError(InventoryError):
    pass

class SourceIdentityUnverifiedError(InventoryError):
    pass


class DatabaseError(InventoryError):
    pass

class ContentVerificationError(InventoryError):
    pass


@dataclass(frozen=True)
class InventoryEntry:
    relative_path: str
    size: int
    mtime_ns: int
    disposition: str
    sha256: str | None = None
    verification_state: str = "unverified"
    review_required: bool = False


@dataclass(frozen=True)
class ScanResult:
    volume_id: str
    root: Path
    policy: ImportPolicy
    initial: bool
    discovered: int
    added: int
    unchanged: int
    entries: tuple[InventoryEntry, ...]

@dataclass(frozen=True)
class ContentVerification:
    volume_id: str
    relative_path: str
    sha256: str
    size: int
    review_required: bool


@dataclass(frozen=True)
class _Snapshot:
    relative_path: str
    size: int
    mtime_ns: int
    device: int
    inode: int


@dataclass(frozen=True)
class _DirectorySnapshot:
    relative_path: str
    mtime_ns: int
    device: int
    inode: int


def default_database_path() -> Path:
    """Return Clipper's per-user persistent database location."""
    return Path.home() / "Library" / "Application Support" / "Clipper" / "inventory.sqlite3"


def _is_hidden_or_temporary(name: str) -> bool:
    return name.startswith(".") or name.lower().endswith(_TEMP_SUFFIXES)


def _raise_scan_error(path: Path, error: OSError) -> InventoryScanError:
    return InventoryScanError(f"incomplete source scan at {path.name or 'root'}: {error.strerror or type(error).__name__}")


def _walk(root: Path, root_device: int) -> tuple[list[_Snapshot], list[_DirectorySnapshot]]:
    files: list[_Snapshot] = []
    directories: list[_DirectorySnapshot] = []

    def visit(directory: Path, relative: str) -> None:
        try:
            before = directory.stat(follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode) or before.st_dev != root_device:
                raise InventoryScanError("source tree changed or crossed a filesystem boundary")
            directories.append(_DirectorySnapshot(relative, before.st_mtime_ns, before.st_dev, before.st_ino))
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
            for item in entries:
                if _is_hidden_or_temporary(item.name):
                    continue
                child = directory / item.name
                if item.is_symlink():
                    continue
                if item.is_dir(follow_symlinks=False):
                    child_stat = item.stat(follow_symlinks=False)
                    if child_stat.st_dev == root_device:
                        child_relative = item.name if not relative else f"{relative}/{item.name}"
                        visit(child, child_relative)
                    continue
                child_stat = item.stat(follow_symlinks=False)
                if stat.S_ISREG(child_stat.st_mode):
                    relative_path = item.name if not relative else f"{relative}/{item.name}"
                    files.append(_Snapshot(relative_path, child_stat.st_size, child_stat.st_mtime_ns,
                                           child_stat.st_dev, child_stat.st_ino))
            after = directory.stat(follow_symlinks=False)
        except InventoryError:
            raise
        except OSError as error:
            raise _raise_scan_error(directory, error) from error
        if (before.st_dev, before.st_ino, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_mtime_ns):
            raise InventoryScanError(f"directory changed during scan: {relative or 'root'}")

    visit(root, "")
    return files, directories


def _verify_snapshot(root: Path, root_device: int, files: list[_Snapshot],
                     directories: list[_DirectorySnapshot]) -> None:
    try:
        root_stat = root.stat(follow_symlinks=False)
    except OSError as error:
        raise _raise_scan_error(root, error) from error
    if root.is_symlink() or not stat.S_ISDIR(root_stat.st_mode) or root_stat.st_dev != root_device:
        raise SourceUnavailableError("source root disappeared or changed filesystem during scan")

    for item in directories:
        path = root if not item.relative_path else root.joinpath(*item.relative_path.split("/"))
        try:
            current = path.stat(follow_symlinks=False)
        except OSError as error:
            raise _raise_scan_error(path, error) from error
        if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino, current.st_mtime_ns) != (
            item.device, item.inode, item.mtime_ns
        ):
            raise InventoryScanError(f"directory changed during scan: {item.relative_path or 'root'}")

    for item in files:
        path = root.joinpath(*item.relative_path.split("/"))
        try:
            current = path.stat(follow_symlinks=False)
        except OSError as error:
            raise _raise_scan_error(path, error) from error
        if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
            item.device, item.inode, item.size, item.mtime_ns
        ):
            raise InventoryScanError(f"file changed during scan: {item.relative_path}")



def _require_v7_existence_schema(connection: sqlite3.Connection) -> None:
    """Validate the dedicated v7 observation table without modifying it."""
    table = connection.execute(
        "SELECT type, sql FROM sqlite_master WHERE name=?",
        (_V7_EXISTENCE_TABLE,),
    ).fetchone()
    if table is None or table["type"] != "table":
        raise DatabaseError("inventory v7 existence observation table is missing")
    if _normalized_schema_sql(table["sql"] or "") != _normalized_schema_sql(_V7_EXISTENCE_TABLE_SQL):
        raise DatabaseError("inventory v7 existence observation schema is incompatible")
    columns = {row["name"] for row in connection.execute(
        f"PRAGMA table_info({_V7_EXISTENCE_TABLE})"
    )}
    if columns != _V7_EXISTENCE_COLUMNS:
        raise DatabaseError("inventory v7 existence observation schema is incompatible")
    for name in _V7_EXISTENCE_TRIGGERS:
        trigger = connection.execute(
            "SELECT type, sql FROM sqlite_master WHERE name=?", (name,)
        ).fetchone()
        if (
            trigger is None or trigger["type"] != "trigger"
            or _normalized_schema_sql(trigger["sql"] or "")
            != _normalized_schema_sql(_V7_EXISTENCE_TRIGGER_SQL[name])
        ):
            raise DatabaseError("inventory v7 existence observation guard is incompatible")

def migrate_inventory_to_v7(database_path: str | os.PathLike[str]) -> bool:
    """Explicitly upgrade a v6 inventory to append-only existence observations.

    This function is deliberately not called by read-only commands or by the
    automatic write-path schema upgrade. The caller must back up the database
    and obtain owner approval before invoking it on a real inventory. Returns
    True when it performed the migration and False when the database was already
    a validated v7.
    """
    path = Path(database_path).expanduser().resolve()
    if not path.is_file():
        raise DatabaseError("inventory database is unavailable")
    connection = None
    try:
        connection = sqlite3.connect(path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == 7:
            _require_v7_existence_schema(connection)
            return False
        if version != 6:
            raise DatabaseError(f"unsupported inventory database schema version: {version}")
        required_tables = {
            "sources", "contents", "occurrences", "occurrence_history",
            "fireshare_upload_operations", "fireshare_reconciliation_observations",
        }
        present = {
            row["name"] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if not required_tables.issubset(present):
            raise DatabaseError("inventory v6 schema is incomplete")
        collision = connection.execute(
            "SELECT name FROM sqlite_master WHERE name IN (?,?,?)",
            (_V7_EXISTENCE_TABLE, *_V7_EXISTENCE_TRIGGERS),
        ).fetchone()
        if collision is not None:
            raise DatabaseError("incompatible objects already exist for inventory v7")
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(_V7_EXISTENCE_TABLE_SQL)
            for trigger_sql in _V7_EXISTENCE_TRIGGER_SQL.values():
                connection.execute(trigger_sql)
            _require_v7_existence_schema(connection)
            connection.execute("PRAGMA user_version = 7")
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise
    except (OSError, sqlite3.Error) as error:
        raise DatabaseError("cannot migrate inventory database to v7") from error
    finally:
        if connection is not None:
            connection.close()

def _create_legacy_evidence_tables(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            "CREATE TABLE legacy_imports ("
            "import_id INTEGER PRIMARY KEY, processed_sha256 TEXT NOT NULL, journal_sha256 TEXT NOT NULL, "
            "processed_name TEXT NOT NULL, journal_name TEXT NOT NULL, imported_at TEXT NOT NULL, "
            "UNIQUE(processed_sha256, journal_sha256))"
        )
        connection.execute(
            "CREATE TABLE legacy_evidence ("
            "import_id INTEGER NOT NULL REFERENCES legacy_imports(import_id), kind TEXT NOT NULL "
            "CHECK(kind IN ('processed', 'upload_journal')), legacy_key TEXT NOT NULL, "
            "legacy_state TEXT, payload_json TEXT NOT NULL, reconciliation_state TEXT NOT NULL "
            "DEFAULT 'pending_reconciliation' CHECK(reconciliation_state = 'pending_reconciliation'), "
            "PRIMARY KEY(import_id, kind, legacy_key))"
        )
        connection.execute("PRAGMA user_version = 3")
        connection.commit()
    except Exception:
        connection.rollback()
        raise

def _connect(database_path: Path) -> sqlite3.Connection:
    try:
        database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(database_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        if version == 0:
            if tables:
                raise DatabaseError("database has unrecognized tables; refusing to modify it")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE sources ("
                "volume_id TEXT PRIMARY KEY, root_path TEXT NOT NULL, device_id INTEGER NOT NULL, "
                "policy TEXT NOT NULL CHECK (policy IN ('baseline', 'historic')), "
                "baseline_complete INTEGER NOT NULL CHECK (baseline_complete = 1), created_at TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE contents (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL CHECK(size >= 0), "
                "created_at TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE occurrences ("
                "volume_id TEXT NOT NULL REFERENCES sources(volume_id), relative_path TEXT NOT NULL, "
                "size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, device_id INTEGER NOT NULL, inode INTEGER NOT NULL, "
                "disposition TEXT NOT NULL CHECK (disposition IN ('baseline', 'pending_import')), first_seen TEXT NOT NULL, "
                "content_sha256 TEXT REFERENCES contents(sha256), verification_state TEXT NOT NULL DEFAULT 'unverified' "
                "CHECK (verification_state IN ('unverified', 'verified')), review_required INTEGER NOT NULL DEFAULT 0 "
                "CHECK (review_required IN (0, 1)), PRIMARY KEY (volume_id, relative_path))"
            )
            connection.execute(
                "CREATE TABLE occurrence_history ("
                "version_id INTEGER PRIMARY KEY, volume_id TEXT NOT NULL REFERENCES sources(volume_id), "
                "relative_path TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, "
                "device_id INTEGER NOT NULL, inode INTEGER NOT NULL, disposition TEXT NOT NULL, first_seen TEXT NOT NULL, "
                "content_sha256 TEXT REFERENCES contents(sha256), verification_state TEXT NOT NULL, "
                "review_required INTEGER NOT NULL, archived_at TEXT NOT NULL)"
            )
            connection.execute("PRAGMA user_version = 2")
            connection.commit()
            _create_legacy_evidence_tables(connection)
        elif version == 1:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "CREATE TABLE contents (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL CHECK(size >= 0), created_at TEXT NOT NULL)"
            )
            connection.execute("ALTER TABLE occurrences ADD COLUMN content_sha256 TEXT REFERENCES contents(sha256)")
            connection.execute("ALTER TABLE occurrences ADD COLUMN verification_state TEXT NOT NULL DEFAULT 'unverified'")
            connection.execute("ALTER TABLE occurrences ADD COLUMN review_required INTEGER NOT NULL DEFAULT 0")
            connection.execute(
                "CREATE TABLE occurrence_history ("
                "version_id INTEGER PRIMARY KEY, volume_id TEXT NOT NULL REFERENCES sources(volume_id), "
                "relative_path TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, "
                "device_id INTEGER NOT NULL, inode INTEGER NOT NULL, disposition TEXT NOT NULL, first_seen TEXT NOT NULL, "
                "content_sha256 TEXT REFERENCES contents(sha256), verification_state TEXT NOT NULL, "
                "review_required INTEGER NOT NULL, archived_at TEXT NOT NULL)"
            )
            connection.execute("PRAGMA user_version = 2")
            connection.commit()
            _create_legacy_evidence_tables(connection)
        elif version == 2:
            _create_legacy_evidence_tables(connection)
        elif version not in (3, 4, 5, 6, _SCHEMA_VERSION):
            raise DatabaseError(f"unsupported inventory database schema version: {version}")
        if version < 4:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS fireshare_upload_operations ("
                    "operation_id TEXT PRIMARY KEY, endpoint TEXT NOT NULL, volume_id TEXT NOT NULL, "
                    "relative_path TEXT NOT NULL, content_sha256 TEXT NOT NULL REFERENCES contents(sha256), media_kind TEXT NOT NULL "
                    "CHECK(media_kind IN ('video','image')), fireshare_id TEXT NOT NULL, size INTEGER NOT NULL, "
                    "request_json TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN "
                    "('intent','pending_reconciliation','accepted_not_indexed')), next_chunk INTEGER NOT NULL, "
                    "chunk_count INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                    "UNIQUE(endpoint,media_kind,fireshare_id), "
                    "FOREIGN KEY(volume_id,relative_path) REFERENCES occurrences(volume_id,relative_path))"
                )
                connection.execute("PRAGMA user_version = 4")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if version < 5:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS fireshare_reconciliation_observations ("
                    "operation_id TEXT PRIMARY KEY REFERENCES fireshare_upload_operations(operation_id), "
                    "last_state TEXT NOT NULL CHECK(last_state IN ('indeterminate','indexed_candidate','private_verified_candidate')), "
                    "last_checked_at TEXT NOT NULL, last_error_code TEXT, last_http_status INTEGER, "
                    "remote_id_matches INTEGER CHECK(remote_id_matches IN (0,1)), "
                    "remote_available INTEGER CHECK(remote_available IN (0,1)), "
                    "remote_private INTEGER CHECK(remote_private IN (0,1)), "
                    "indexed_observed_at TEXT, private_observed_at TEXT)"
                )
                connection.execute("PRAGMA user_version = 5")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if version < 6:
            connection.execute("BEGIN IMMEDIATE")
            try:
                columns = {row["name"] for row in connection.execute("PRAGMA table_info(sources)")}
                if "identity_provider" not in columns:
                    connection.execute("ALTER TABLE sources ADD COLUMN identity_provider TEXT")
                if "persistent_volume_id" not in columns:
                    connection.execute("ALTER TABLE sources ADD COLUMN persistent_volume_id TEXT")
                connection.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS sources_persistent_identity "
                    "ON sources(identity_provider, persistent_volume_id) "
                    "WHERE identity_provider IS NOT NULL AND persistent_volume_id IS NOT NULL"
                )
                connection.execute("PRAGMA user_version = 6")
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        if version == 7 or connection.execute("PRAGMA user_version").fetchone()[0] == 7:
            _require_v7_existence_schema(connection)
        return connection
    except (OSError, sqlite3.Error) as error:
        if 'connection' in locals():
            connection.close()
        raise DatabaseError("cannot open inventory database") from error
    except Exception:
        if 'connection' in locals():
            connection.close()
        raise



def _require_same_identity(expected, current) -> None:
    if current is None or not expected.same_volume(current):
        raise SourceIdentityMismatchError("mounted volume identity changed; inventory was not updated")

def _require_persisted_identity(source: sqlite3.Row, current) -> None:
    provider = source["identity_provider"]
    persistent_id = source["persistent_volume_id"]
    if not provider or not persistent_id:
        raise SourceIdentityUnverifiedError(
            "source predates persistent volume identity; it cannot be safely reattached automatically"
        )
    if provider != current.provider or persistent_id != current.persistent_id:
        raise SourceIdentityMismatchError(
            "a different persistent volume is mounted for this source ID; inventory was not updated"
        )

def _check_registered_identity(database_path: Path, volume_id: str, current) -> None:
    connection = _readonly_connection(database_path)
    if connection is None:
        return
    try:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(sources)")}
        if {"identity_provider", "persistent_volume_id"}.issubset(columns):
            other = connection.execute(
                "SELECT volume_id FROM sources WHERE identity_provider = ? AND persistent_volume_id = ? "
                "AND volume_id != ? LIMIT 1",
                (current.provider, current.persistent_id, volume_id),
            ).fetchone()
            if other is not None:
                raise SourceIdentityMismatchError(
                    "this physical volume is already registered under another source ID; "
                    "reuse its existing ID to avoid duplicate inventory"
                )
        source = connection.execute("SELECT * FROM sources WHERE volume_id = ?", (volume_id,)).fetchone()
        if source is None:
            return
        if not {"identity_provider", "persistent_volume_id"}.issubset(columns):
            raise SourceIdentityUnverifiedError(
                "inventory predates persistent volume identity; existing source cannot be verified automatically"
            )
        _require_persisted_identity(source, current)
    finally:
        connection.close()

def _root_path(root: str | os.PathLike[str]) -> tuple[Path, os.stat_result]:
    supplied = Path(root).expanduser()
    try:
        if supplied.is_symlink():
            raise SourceUnavailableError("source root cannot be a symlink")
        resolved = supplied.resolve(strict=True)
        details = resolved.stat(follow_symlinks=False)
    except InventoryError:
        raise
    except OSError as error:
        raise SourceUnavailableError("source root is unavailable") from error
    if not stat.S_ISDIR(details.st_mode):
        raise SourceUnavailableError("source root is not a directory")
    return resolved, details


def _paths_overlap(first: Path, second: Path) -> bool:
    return first == second or first.is_relative_to(second) or second.is_relative_to(first)


def scan_source(
    root: str | os.PathLike[str],
    *,
    volume_id: str,
    policy: ImportPolicy | None = None,
    database_path: str | os.PathLike[str] | None = None,
    identity_resolver=None,
) -> ScanResult:
    """Atomically persist one complete scan; caller supplies the stable volume ID.

    The caller must resolve and verify the stable volume ID externally. Mount paths
    are never used as source identities. This stage records stat fingerprints only.
    """
    if not isinstance(volume_id, str) or not volume_id.strip() or volume_id != volume_id.strip() or len(volume_id) > 512:
        raise ValueError("volume_id must be an explicit stable volume identifier without surrounding whitespace")
    if policy is not None and not isinstance(policy, ImportPolicy):
        try:
            policy = ImportPolicy(policy)
        except (TypeError, ValueError) as error:
            raise ValueError("policy must be 'baseline' or 'historic'") from error

    source_root, root_stat = _root_path(root)
    if Path(volume_id).expanduser().resolve(strict=False) == source_root:
        raise ValueError("volume_id must come from a stable volume identifier, not its mount path")
    db_path = Path(database_path).expanduser().resolve() if database_path is not None else default_database_path()
    if _paths_overlap(source_root, db_path):
        raise ValueError("inventory database must be outside the media source")

    identity = identity_resolver(source_root) if identity_resolver is not None else None
    if identity is not None:
        # Upgrade older local schemas before inspecting identity columns; this
        # migration only adds nullable metadata and preserves all prior records.
        if db_path.is_file():
            migration_connection = _connect(db_path)
            migration_connection.close()
        _check_registered_identity(db_path, volume_id, identity)
    files, directories = _walk(source_root, root_stat.st_dev)
    _verify_snapshot(source_root, root_stat.st_dev, files, directories)
    if identity is not None:
        _require_same_identity(identity, identity_resolver(source_root))
    now = datetime.now(timezone.utc).isoformat()

    connection = _connect(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        source = connection.execute("SELECT * FROM sources WHERE volume_id = ?", (volume_id,)).fetchone()
        initial = source is None
        if initial and policy is None:
            raise SourcePolicyError("choose BASELINE or HISTORIC when registering a source")
        if identity is not None:
            other = connection.execute(
                "SELECT volume_id FROM sources WHERE identity_provider = ? AND persistent_volume_id = ? "
                "AND volume_id != ? LIMIT 1",
                (identity.provider, identity.persistent_id, volume_id),
            ).fetchone()
            if other is not None:
                raise SourceIdentityMismatchError(
                    "this physical volume is already registered under another source ID; "
                    "reuse its existing ID to avoid duplicate inventory"
                )
        if source is not None:
            stored_policy = ImportPolicy(source["policy"])
            if policy is not None and policy != stored_policy:
                raise SourcePolicyError("source import policy is already set; changing it is not part of this operation")
            if identity is None:
                if source["identity_provider"] or source["persistent_volume_id"]:
                    raise SourceIdentityUnverifiedError("registered source requires persistent volume verification")
                if source["root_path"] == str(source_root) and source["device_id"] != root_stat.st_dev:
                    raise SourceUnavailableError("source root is now on a different filesystem; verify the stable volume ID")
            else:
                _require_persisted_identity(source, identity)
            policy = stored_policy

        other_sources = connection.execute("SELECT volume_id, root_path FROM sources WHERE volume_id != ?", (volume_id,))
        for other in other_sources:
            if _paths_overlap(source_root, Path(other["root_path"])):
                raise SourceOverlapError("source roots must not overlap")

        existing_rows = connection.execute(
            "SELECT * FROM occurrences WHERE volume_id = ?", (volume_id,)
        ).fetchall()
        existing = {row["relative_path"]: row for row in existing_rows}

        _verify_snapshot(source_root, root_stat.st_dev, files, directories)
        if initial:
            connection.execute(
                "INSERT INTO sources(volume_id, root_path, device_id, policy, baseline_complete, created_at, "
                "identity_provider, persistent_volume_id) VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
                (volume_id, str(source_root), root_stat.st_dev, policy.value, now,
                 identity.provider if identity else None, identity.persistent_id if identity else None),
            )
        else:
            connection.execute(
                "UPDATE sources SET root_path = ?, device_id = ?, identity_provider = ?, persistent_volume_id = ? "
                "WHERE volume_id = ?",
                (str(source_root), root_stat.st_dev,
                 identity.provider if identity else source["identity_provider"],
                 identity.persistent_id if identity else source["persistent_volume_id"], volume_id),
            )

        result_entries: list[InventoryEntry] = []
        added = 0
        unchanged = 0
        for item in files:
            previous = existing.get(item.relative_path)
            fingerprint = (item.size, item.mtime_ns, item.device, item.inode)
            if previous is not None:
                old_fingerprint = (previous["size"], previous["mtime_ns"], previous["device_id"], previous["inode"])
                if old_fingerprint == fingerprint:
                    disposition = previous["disposition"]
                    unchanged += 1
                elif (
                    identity is not None
                    and source["identity_provider"] == identity.provider
                    and source["persistent_volume_id"] == identity.persistent_id
                    and previous["size"] == item.size
                    and previous["mtime_ns"] == item.mtime_ns
                    and previous["inode"] == item.inode
                    and previous["device_id"] != item.device
                ):
                    # A verified persistent UUID is the anchor for a safe
                    # mount rebase; device numbers are mount-local metadata.
                    disposition = previous["disposition"]
                    connection.execute(
                        "UPDATE occurrences SET device_id = ? WHERE volume_id = ? AND relative_path = ?",
                        (item.device, volume_id, item.relative_path),
                    )
                    unchanged += 1
                else:
                    connection.execute(
                        "INSERT INTO occurrence_history(volume_id, relative_path, size, mtime_ns, device_id, inode, "
                        "disposition, first_seen, content_sha256, verification_state, review_required, archived_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (volume_id, item.relative_path, previous["size"], previous["mtime_ns"],
                         previous["device_id"], previous["inode"], previous["disposition"], previous["first_seen"],
                         previous["content_sha256"], previous["verification_state"], previous["review_required"], now),
                    )
                    disposition = "pending_import"
                    connection.execute(
                        "UPDATE occurrences SET size = ?, mtime_ns = ?, device_id = ?, inode = ?, disposition = ?, "
                        "content_sha256 = NULL, verification_state = 'unverified', review_required = 1 "
                        "WHERE volume_id = ? AND relative_path = ?",
                        (item.size, item.mtime_ns, item.device, item.inode, disposition, volume_id, item.relative_path),
                    )
                    added += 1
            else:
                disposition = "baseline" if initial and policy == ImportPolicy.BASELINE else "pending_import"
                connection.execute(
                    "INSERT INTO occurrences(volume_id, relative_path, size, mtime_ns, device_id, inode, disposition, first_seen) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (volume_id, item.relative_path, item.size, item.mtime_ns, item.device, item.inode, disposition, now),
                )
                added += 1
            row = connection.execute(
                "SELECT content_sha256, verification_state, review_required FROM occurrences "
                "WHERE volume_id = ? AND relative_path = ?", (volume_id, item.relative_path)
            ).fetchone()
            result_entries.append(InventoryEntry(item.relative_path, item.size, item.mtime_ns, disposition,
                                                 row["content_sha256"], row["verification_state"],
                                                 bool(row["review_required"])))
        _verify_snapshot(source_root, root_stat.st_dev, files, directories)
        if identity is not None:
            _require_same_identity(identity, identity_resolver(source_root))
        connection.commit()
        return ScanResult(volume_id, source_root, policy, initial, len(files), added, unchanged,
                          tuple(result_entries))
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def verify_content(
    volume_id: str, relative_path: str, *, database_path: str | os.PathLike[str] | None = None,
    chunk_size: int = 1024 * 1024, identity_resolver=None,
) -> ContentVerification:
    """Hash and persist the exact bytes of one inventoried occurrence.

    This is explicit: BASELINE entries are never bulk-hashed or made uploadable
    by inventory. A changed path must first be rescanned and remains flagged for
    review even after its new bytes have been verified.
    """
    if chunk_size < 1:
        raise ValueError("chunk_size must be positive")
    db_path = Path(database_path).expanduser().resolve() if database_path is not None else default_database_path()
    connection = _connect(db_path)
    try:
        source = connection.execute("SELECT * FROM sources WHERE volume_id = ?", (volume_id,)).fetchone()
        occurrence = connection.execute(
            "SELECT * FROM occurrences WHERE volume_id = ? AND relative_path = ?",
            (volume_id, relative_path),
        ).fetchone()
        if source is None or occurrence is None:
            raise SourceUnavailableError("source occurrence is not registered")
        root, root_stat = _root_path(source["root_path"])
        if root_stat.st_dev != source["device_id"]:
            raise SourceUnavailableError("registered source is not on its previously verified filesystem")
        if identity_resolver is not None:
            _require_persisted_identity(source, identity_resolver(root))
        if _paths_overlap(root, db_path):
            raise ValueError("inventory database must be outside the media source")
        parts = Path(relative_path).parts
        if not parts or Path(relative_path).is_absolute() or any(part in ("", ".", "..") for part in parts):
            raise ValueError("relative_path must be a registered source-relative path")
        path = root.joinpath(*parts)
        for parent in (root, *[root.joinpath(*parts[:index]) for index in range(1, len(parts))]):
            if parent.is_symlink():
                raise ContentVerificationError("source path contains a symlink")
        expected = (occurrence["size"], occurrence["mtime_ns"], occurrence["device_id"], occurrence["inode"])
        try:
            before = path.stat(follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or (before.st_size, before.st_mtime_ns, before.st_dev, before.st_ino) != expected:
                raise SourceChangedError("file fingerprint changed; rescan before content verification")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path, flags)
            digest = hashlib.sha256()
            with os.fdopen(descriptor, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (opened.st_size, opened.st_mtime_ns, opened.st_dev, opened.st_ino) != expected:
                    raise SourceChangedError("file changed while opening for verification")
                remaining = expected[0]
                while remaining:
                    block = stream.read(min(chunk_size, remaining))
                    if not block:
                        raise SourceChangedError("file became shorter during content verification")
                    digest.update(block)
                    remaining -= len(block)
                finished = os.fstat(stream.fileno())
            after = path.stat(follow_symlinks=False)
        except InventoryError:
            raise
        except OSError as error:
            raise ContentVerificationError("source file could not be read stably") from error
        fingerprint = (before.st_size, before.st_mtime_ns, before.st_dev, before.st_ino)
        if any((item.st_size, item.st_mtime_ns, item.st_dev, item.st_ino) != fingerprint
               for item in (opened, finished, after)):
            raise SourceChangedError("file changed during content verification")
        if identity_resolver is not None:
            _require_persisted_identity(source, identity_resolver(root))
        sha256 = digest.hexdigest()
        verified_at = datetime.now(timezone.utc).isoformat()
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT * FROM occurrences WHERE volume_id = ? AND relative_path = ?",
            (volume_id, relative_path),
        ).fetchone()
        current_fingerprint = (current["size"], current["mtime_ns"], current["device_id"], current["inode"])
        if current_fingerprint != expected:
            raise SourceChangedError("inventory changed during content verification")
        content = connection.execute("SELECT size FROM contents WHERE sha256 = ?", (sha256,)).fetchone()
        if content is not None and content["size"] != before.st_size:
            raise DatabaseError("content identity size mismatch")
        previous_hash = current["content_sha256"]
        review_required = bool(current["review_required"])
        disposition = current["disposition"]
        if previous_hash is not None and previous_hash != sha256:
            connection.execute(
                "INSERT INTO occurrence_history(volume_id, relative_path, size, mtime_ns, device_id, inode, "
                "disposition, first_seen, content_sha256, verification_state, review_required, archived_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (volume_id, relative_path, current["size"], current["mtime_ns"], current["device_id"],
                 current["inode"], current["disposition"], current["first_seen"], previous_hash,
                 current["verification_state"], current["review_required"], verified_at),
            )
            review_required = True
            disposition = "pending_import"
        connection.execute(
            "INSERT OR IGNORE INTO contents(sha256, size, created_at) VALUES (?, ?, ?)",
            (sha256, before.st_size, verified_at),
        )
        connection.execute(
            "UPDATE occurrences SET content_sha256 = ?, verification_state = 'verified', "
            "review_required = ?, disposition = ? WHERE volume_id = ? AND relative_path = ?",
            (sha256, int(review_required), disposition, volume_id, relative_path),
        )
        connection.commit()
        return ContentVerification(volume_id, relative_path, sha256, before.st_size, review_required)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

@dataclass(frozen=True)
class SourceStatus:
    volume_id: str
    policy: ImportPolicy
    total: int
    baseline: int
    pending_import: int
    verified: int
    unverified: int
    review_required: int

@dataclass(frozen=True)
class LocalPlanEntry:
    volume_id: str
    relative_path: str
    verification_state: str
    review_required: bool

@dataclass(frozen=True)
class LocalDuplicateSummary:
    active_occurrences: int
    verified_eligible_occurrences: int
    verified_review_required: int
    unverified_occurrences: int
    pending_import_occurrences: int
    duplicate_groups: int
    extra_copies: int
    cross_source_groups: int

def read_local_duplicate_summary(
    *, database_path: str | os.PathLike[str] | None = None,
) -> LocalDuplicateSummary:
    """Aggregate exact SHA-256 duplicates in active records using a read-only DB connection."""
    connection = _readonly_connection(database_path)
    if connection is None:
        raise DatabaseError("inventory database is unavailable")
    try:
        totals = connection.execute(
            "SELECT COUNT(*) AS active, "
            "COALESCE(SUM(CASE WHEN verification_state='verified' AND content_sha256 IS NOT NULL "
            "AND review_required=0 THEN 1 ELSE 0 END), 0) AS eligible, "
            "COALESCE(SUM(CASE WHEN verification_state='verified' AND content_sha256 IS NOT NULL "
            "AND review_required=1 THEN 1 ELSE 0 END), 0) AS review_verified, "
            "COALESCE(SUM(CASE WHEN verification_state!='verified' OR content_sha256 IS NULL "
            "THEN 1 ELSE 0 END), 0) AS unverified, "
            "COALESCE(SUM(CASE WHEN disposition='pending_import' THEN 1 ELSE 0 END), 0) AS pending "
            "FROM occurrences"
        ).fetchone()
        groups = connection.execute(
            "SELECT COUNT(*) AS duplicate_groups, "
            "COALESCE(SUM(occurrence_count - 1), 0) AS extra_copies, "
            "COALESCE(SUM(CASE WHEN source_count >= 2 THEN 1 ELSE 0 END), 0) AS cross_source_groups "
            "FROM (SELECT content_sha256, COUNT(*) AS occurrence_count, "
            "COUNT(DISTINCT volume_id) AS source_count FROM occurrences "
            "WHERE verification_state='verified' AND content_sha256 IS NOT NULL AND review_required=0 "
            "GROUP BY content_sha256 HAVING COUNT(*) >= 2)"
        ).fetchone()
        return LocalDuplicateSummary(
            active_occurrences=totals["active"],
            verified_eligible_occurrences=totals["eligible"],
            verified_review_required=totals["review_verified"],
            unverified_occurrences=totals["unverified"],
            pending_import_occurrences=totals["pending"],
            duplicate_groups=groups["duplicate_groups"],
            extra_copies=groups["extra_copies"],
            cross_source_groups=groups["cross_source_groups"],
        )
    except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
        raise DatabaseError("cannot aggregate local duplicate summary") from error
    finally:
        connection.close()

def _readonly_connection(database_path: str | os.PathLike[str] | None) -> sqlite3.Connection | None:
    path = Path(database_path).expanduser().resolve() if database_path is not None else default_database_path()
    if not path.is_file():
        return None
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (3, 4, 5, 6, _SCHEMA_VERSION):
            connection.close()
            raise DatabaseError(f"unsupported inventory database schema version: {version}")
        return connection
    except (OSError, sqlite3.Error) as error:
        raise DatabaseError("cannot read inventory database") from error

def read_source_status(
    *, database_path: str | os.PathLike[str] | None = None, volume_id: str | None = None,
) -> tuple[SourceStatus, ...]:
    """Read source counters from SQLite without opening or scanning any source."""
    connection = _readonly_connection(database_path)
    if connection is None:
        return ()
    try:
        query = (
            "SELECT s.volume_id, s.policy, COUNT(o.relative_path) AS total, "
            "COALESCE(SUM(CASE WHEN o.disposition = 'baseline' THEN 1 ELSE 0 END), 0) AS baseline, "
            "COALESCE(SUM(CASE WHEN o.disposition = 'pending_import' THEN 1 ELSE 0 END), 0) AS pending_import, "
            "COALESCE(SUM(CASE WHEN o.verification_state = 'verified' THEN 1 ELSE 0 END), 0) AS verified, "
            "COALESCE(SUM(CASE WHEN o.verification_state = 'unverified' THEN 1 ELSE 0 END), 0) AS unverified, "
            "COALESCE(SUM(CASE WHEN o.review_required = 1 THEN 1 ELSE 0 END), 0) AS review_required "
            "FROM sources s LEFT JOIN occurrences o ON o.volume_id = s.volume_id"
        )
        parameters: tuple[str, ...] = ()
        if volume_id is not None:
            query += " WHERE s.volume_id = ?"
            parameters = (volume_id,)
        query += " GROUP BY s.volume_id, s.policy ORDER BY s.volume_id"
        rows = connection.execute(query, parameters).fetchall()
        return tuple(SourceStatus(row["volume_id"], ImportPolicy(row["policy"]), row["total"],
                                  row["baseline"], row["pending_import"], row["verified"],
                                  row["unverified"], row["review_required"]) for row in rows)
    except sqlite3.Error as error:
        raise DatabaseError("cannot read source status") from error
    finally:
        connection.close()

@dataclass(frozen=True)
class LocalDeduplicatedPlanSummary:
    active_occurrences: int
    eligible_occurrences: int
    unique_content_groups: int
    redundant_local_occurrences: int
    duplicate_groups: int
    cross_source_groups: int
    excluded_review_required: int
    excluded_unverified: int
    excluded_baseline: int
    excluded_non_historic: int

@dataclass(frozen=True)
class LocalDeduplicatedCandidate:
    content_sha256: str
    volume_id: str
    relative_path: str

_ELIGIBLE_HISTORIC_RECONCILIATION = (
    "o.disposition = 'pending_import' AND o.verification_state = 'verified' "
    "AND o.review_required = 0 AND o.content_sha256 IS NOT NULL "
    "AND s.policy = 'historic' AND s.baseline_complete = 1"
)

def read_local_deduplicated_plan_summary(
    *, database_path: str | os.PathLike[str] | None = None,
) -> LocalDeduplicatedPlanSummary:
    """Aggregate one canonical SHA-256 group per verified HISTORIC pending import row."""
    connection = _readonly_connection(database_path)
    if connection is None:
        raise DatabaseError("inventory database is unavailable")
    eligible = _ELIGIBLE_HISTORIC_RECONCILIATION
    try:
        connection.execute("BEGIN")
        totals = connection.execute(
            "SELECT COUNT(*) AS active_occurrences, "
            f"COALESCE(SUM(CASE WHEN {eligible} THEN 1 ELSE 0 END), 0) AS eligible_occurrences, "
            f"COUNT(DISTINCT CASE WHEN {eligible} THEN o.content_sha256 END) AS unique_content_groups, "
            "COALESCE(SUM(CASE WHEN o.disposition = 'baseline' THEN 1 ELSE 0 END), 0) AS excluded_baseline, "
            "COALESCE(SUM(CASE WHEN o.disposition != 'baseline' AND o.review_required = 1 "
            "THEN 1 ELSE 0 END), 0) AS excluded_review_required, "
            "COALESCE(SUM(CASE WHEN o.disposition != 'baseline' AND o.review_required = 0 AND "
            "(o.verification_state != 'verified' OR o.content_sha256 IS NULL) "
            "THEN 1 ELSE 0 END), 0) AS excluded_unverified, "
            f"COALESCE(SUM(CASE WHEN o.disposition != 'baseline' AND o.review_required = 0 "
            f"AND o.verification_state = 'verified' AND o.content_sha256 IS NOT NULL "
            f"AND NOT ({eligible}) THEN 1 ELSE 0 END), 0) AS excluded_non_historic "
            "FROM occurrences o JOIN sources s ON s.volume_id = o.volume_id"
        ).fetchone()
        groups = connection.execute(
            "SELECT COUNT(*) AS duplicate_groups, "
            "COALESCE(SUM(occurrence_count - 1), 0) AS redundant_local_occurrences, "
            "COALESCE(SUM(CASE WHEN source_count >= 2 THEN 1 ELSE 0 END), 0) AS cross_source_groups "
            "FROM (SELECT o.content_sha256, COUNT(*) AS occurrence_count, "
            "COUNT(DISTINCT o.volume_id) AS source_count FROM occurrences o "
            "JOIN sources s ON s.volume_id = o.volume_id "
            f"WHERE {eligible} GROUP BY o.content_sha256 HAVING COUNT(*) >= 2)"
        ).fetchone()
        eligible_occurrences = totals["eligible_occurrences"]
        unique_groups = totals["unique_content_groups"]
        return LocalDeduplicatedPlanSummary(
            active_occurrences=totals["active_occurrences"],
            eligible_occurrences=eligible_occurrences,
            unique_content_groups=unique_groups,
            redundant_local_occurrences=eligible_occurrences - unique_groups,
            duplicate_groups=groups["duplicate_groups"],
            cross_source_groups=groups["cross_source_groups"],
            excluded_review_required=totals["excluded_review_required"],
            excluded_unverified=totals["excluded_unverified"],
            excluded_baseline=totals["excluded_baseline"],
            excluded_non_historic=totals["excluded_non_historic"],
        )
    except (sqlite3.Error, KeyError, TypeError, ValueError) as error:
        raise DatabaseError("cannot aggregate deduplicated local plan") from error
    finally:
        connection.close()

def select_local_deduplicated_candidates(
    *, database_path: str | os.PathLike[str] | None = None,
) -> tuple[LocalDeduplicatedCandidate, ...]:
    """Return one deterministic representative per exact local SHA-256 group.

    No source path is opened and no remote state is inferred. A selected row is
    only a future reconciliation input after separate on-disk identity checks.
    """
    connection = _readonly_connection(database_path)
    if connection is None:
        raise DatabaseError("inventory database is unavailable")
    eligible = _ELIGIBLE_HISTORIC_RECONCILIATION
    try:
        connection.execute("BEGIN")
        rows = connection.execute(
            "SELECT content_sha256, volume_id, relative_path FROM ("
            "SELECT o.content_sha256, o.volume_id, o.relative_path, "
            "ROW_NUMBER() OVER (PARTITION BY o.content_sha256 "
            "ORDER BY o.volume_id COLLATE BINARY, o.relative_path COLLATE BINARY) AS position "
            "FROM occurrences o JOIN sources s ON s.volume_id = o.volume_id "
            f"WHERE {eligible}) WHERE position = 1 "
            "ORDER BY content_sha256 COLLATE BINARY, volume_id COLLATE BINARY, "
            "relative_path COLLATE BINARY"
        ).fetchall()
        return tuple(LocalDeduplicatedCandidate(row["content_sha256"], row["volume_id"],
                                                row["relative_path"]) for row in rows)
    except sqlite3.Error as error:
        raise DatabaseError("cannot select deduplicated local plan") from error
    finally:
        connection.close()

def select_local_deduplicated_video_candidate(
    *, database_path: str | os.PathLike[str], supported_video_types: Iterable[str],
    candidate_position: int = 1, exclude_observed_endpoint: str | None = None,
) -> LocalDeduplicatedCandidate | None:
    """Select one BINARY-ordered distinct SHA-256 group with a supported video occurrence.

    Filtering occurs before grouping, so an image alias cannot hide an eligible
    video occurrence. The bounded result is read from a single read-only snapshot.
    """
    if (isinstance(candidate_position, bool) or not isinstance(candidate_position, int)
            or not 1 <= candidate_position <= 6):
        raise ValueError("candidate position must be between one and six")
    try:
        extensions = sorted({
            "." + str(value).lower().lstrip(".") for value in supported_video_types
            if str(value).lower().lstrip(".") in _KNOWN_VIDEO_TYPES
        })
    except TypeError:
        extensions = []
    if not extensions:
        return None
    connection = _readonly_connection(database_path)
    if connection is None:
        raise DatabaseError("inventory database is unavailable")
    try:
        schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
        if schema_version not in (6, 7):
            raise DatabaseError("inventory schema is unsupported")
        if exclude_observed_endpoint is not None:
            if schema_version != 7:
                raise DatabaseError("v7 observation schema required")
            _require_v7_existence_schema(connection)
        connection.execute("BEGIN")
        suffix_conditions = " OR ".join("lower(o.relative_path) GLOB ?" for _ in extensions)
        not_observed = (" AND NOT EXISTS (SELECT 1 FROM fireshare_existence_observations x "
                        "WHERE x.endpoint=? AND x.content_sha256=o.content_sha256 "
                        "AND x.media_kind='video')") if exclude_observed_endpoint is not None else ""
        row = connection.execute(
            "WITH eligible AS ("
            "SELECT o.content_sha256, o.volume_id, o.relative_path, "
            "ROW_NUMBER() OVER (PARTITION BY o.content_sha256 "
            "ORDER BY o.volume_id COLLATE BINARY, o.relative_path COLLATE BINARY) AS occurrence_rank "
            "FROM occurrences o JOIN sources s ON s.volume_id=o.volume_id "
            f"WHERE {_ELIGIBLE_HISTORIC_RECONCILIATION} AND ({suffix_conditions}){not_observed}"
            "), groups AS (SELECT content_sha256, volume_id, relative_path FROM eligible "
            "WHERE occurrence_rank=1) "
            "SELECT content_sha256, volume_id, relative_path FROM groups "
            "ORDER BY content_sha256 COLLATE BINARY, volume_id COLLATE BINARY, "
            "relative_path COLLATE BINARY LIMIT 1 OFFSET ?",
            (*(f"*{extension}" for extension in extensions),
             *((exclude_observed_endpoint,) if exclude_observed_endpoint is not None else ()),
             candidate_position - 1),
        ).fetchone()
        if row is None:
            return None
        return LocalDeduplicatedCandidate(row["content_sha256"], row["volume_id"], row["relative_path"])
    except sqlite3.Error as error:
        raise DatabaseError("cannot select deduplicated video candidate") from error
    finally:
        connection.close()

def read_local_plan(
    *, database_path: str | os.PathLike[str] | None = None, volume_id: str | None = None, limit: int = 50,
) -> tuple[LocalPlanEntry, ...]:
    """Preview locally pending import records; does not inspect sources or contact Fireshare."""
    if limit < 1:
        raise ValueError("limit must be positive")
    connection = _readonly_connection(database_path)
    if connection is None:
        return ()
    try:
        query = (
            "SELECT volume_id, relative_path, verification_state, review_required FROM occurrences "
            "WHERE disposition = 'pending_import'"
        )
        parameters: tuple[object, ...]
        if volume_id is None:
            parameters = (limit,)
        else:
            query += " AND volume_id = ?"
            parameters = (volume_id, limit)
        query += " ORDER BY volume_id, relative_path LIMIT ?"
        rows = connection.execute(query, parameters).fetchall()
        return tuple(LocalPlanEntry(row["volume_id"], row["relative_path"], row["verification_state"],
                                    bool(row["review_required"])) for row in rows)
    except sqlite3.Error as error:
        raise DatabaseError("cannot read local plan") from error
    finally:
        connection.close()
