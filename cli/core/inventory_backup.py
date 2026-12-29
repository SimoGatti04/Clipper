"""Explicit, verified backup workflow for the v6 to v7 inventory migration."""
from __future__ import annotations

import os
import sqlite3
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path

from .inventory import (
    DatabaseError, _readonly_connection, _require_v7_existence_schema,
    migrate_inventory_to_v7,
)

_PRESERVED_TABLES = (
    "sources", "contents", "occurrences", "occurrence_history",
    "fireshare_upload_operations", "fireshare_reconciliation_observations",
)


class MigrationWorkflowError(ValueError):
    """Sanitized migration workflow failure; deliberately omits local paths."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class MigrationWorkflowResult:
    state: str
    backup_path: str | None
    preserved_counts: tuple[tuple[str, int], ...]


def _counts(connection: sqlite3.Connection) -> tuple[tuple[str, int], ...]:
    try:
        return tuple(
            (table, int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]))
            for table in _PRESERVED_TABLES
        )
    except sqlite3.Error:
        raise MigrationWorkflowError("inventory_schema_invalid") from None


def _read_inventory(path: Path) -> tuple[int, tuple[tuple[str, int], ...]]:
    connection = None
    try:
        connection = _readonly_connection(path)
        if connection is None:
            raise MigrationWorkflowError("inventory_unavailable")
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version not in (6, 7):
            raise MigrationWorkflowError("unsupported_schema_version")
        integrity = connection.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise MigrationWorkflowError("inventory_integrity_failed")
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )}
        if not set(_PRESERVED_TABLES).issubset(tables):
            raise MigrationWorkflowError("inventory_schema_invalid")
        if version == 7:
            _require_v7_existence_schema(connection)
        counts = _counts(connection)
        return version, counts
    except MigrationWorkflowError:
        raise
    except (sqlite3.Error, DatabaseError, TypeError, ValueError):
        raise MigrationWorkflowError("inventory_unreadable") from None
    finally:
        if connection is not None:
            connection.close()


def _assert_backup_outside_sources(database: Path, backup_dir: Path) -> None:
    connection = _readonly_connection(database)
    if connection is None:
        raise MigrationWorkflowError("inventory_unavailable")
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(sources)")}
        if "root_path" not in columns:
            raise MigrationWorkflowError("inventory_schema_invalid")
        for row in connection.execute("SELECT root_path FROM sources"):
            try:
                root = Path(row[0]).expanduser().resolve(strict=True)
                backup_dir.resolve().relative_to(root)
            except ValueError:
                continue
            except OSError:
                # An unavailable source root cannot be used to prove the backup is outside it.
                raise MigrationWorkflowError("source_root_unverifiable") from None
            raise MigrationWorkflowError("backup_inside_source")
    except MigrationWorkflowError:
        raise
    except sqlite3.Error:
        raise MigrationWorkflowError("inventory_schema_invalid") from None
    finally:
        connection.close()


def _integrity_and_counts(path: Path, expected_version: int) -> tuple[tuple[str, int], ...]:
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            check = connection.execute("PRAGMA integrity_check").fetchone()
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if check != ("ok",) or version != expected_version:
                raise MigrationWorkflowError("backup_verification_failed")
            if expected_version == 7:
                connection.row_factory = sqlite3.Row
                _require_v7_existence_schema(connection)
            return _counts(connection)
        finally:
            connection.close()
    except MigrationWorkflowError:
        raise
    except (sqlite3.Error, DatabaseError, OSError, ValueError):
        raise MigrationWorkflowError("backup_verification_failed") from None


def run_v7_migration_workflow(
    database_path: str | os.PathLike[str], *, apply: bool,
    backup_dir: str | os.PathLike[str] | None = None,
) -> MigrationWorkflowResult:
    """Preflight by default; on apply, make and verify a 0600 SQLite backup first.

    Caller must ensure no other Clipper process or external writer is operating
    on this inventory from preflight through post-validation.
    """
    database = Path(database_path).expanduser().resolve()
    if not database.is_file():
        raise MigrationWorkflowError("inventory_unavailable")
    version, before = _read_inventory(database)
    if version == 7:
        return MigrationWorkflowResult("already_current", None, before)
    if not apply:
        return MigrationWorkflowResult("preflight_ready", None, before)

    target_dir = (Path(backup_dir).expanduser() if backup_dir is not None
                  else database.parent / "backups").resolve()
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if not target_dir.is_dir():
            raise MigrationWorkflowError("backup_directory_invalid")
    except MigrationWorkflowError:
        raise
    except OSError:
        raise MigrationWorkflowError("backup_directory_unavailable") from None
    _assert_backup_outside_sources(database, target_dir)

    backup = target_dir / f"inventory-v6-{uuid.uuid4().hex}.sqlite3"
    try:
        fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(backup, stat.S_IRUSR | stat.S_IWUSR)
        source = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=10)
        destination = sqlite3.connect(backup, timeout=10)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        os.chmod(backup, stat.S_IRUSR | stat.S_IWUSR)
        if stat.S_IMODE(backup.stat().st_mode) != 0o600:
            raise OSError("backup permissions could not be restricted")
    except Exception:
        # Keep any exclusively-created artifact for recovery/inspection; do not migrate.
        raise MigrationWorkflowError("backup_creation_failed") from None

    try:
        backup_counts = _integrity_and_counts(backup, 6)
        if backup_counts != before:
            raise MigrationWorkflowError("backup_content_mismatch")
        # Recheck immediately before the atomic migration; concurrent writers remain prohibited.
        current_version, current_counts = _read_inventory(database)
        if current_version != 6 or current_counts != before:
            raise MigrationWorkflowError("inventory_changed_during_backup")
        if not migrate_inventory_to_v7(database):
            raise MigrationWorkflowError("migration_not_applied")
        post_counts = _integrity_and_counts(database, 7)
        if post_counts != before:
            raise MigrationWorkflowError("post_migration_verification_failed")
        return MigrationWorkflowResult("migrated", str(backup), post_counts)
    except MigrationWorkflowError:
        raise
    except Exception:
        raise MigrationWorkflowError("migration_failed_backup_retained") from None
