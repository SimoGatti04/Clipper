"""Read-only Fireshare details readback and durable upload-intent observations.

A Fireshare prefix ID identifies a candidate only; it is not full-file proof.
This module never uploads, updates, or deletes remote content.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests

from .fireshare_remote import FireshareMediaKind
from .inventory import _connect

_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")


class DetailsState(str, Enum):
    INDETERMINATE = "indeterminate"
    INDEXED_CANDIDATE = "indexed_candidate"
    PRIVATE_VERIFIED_CANDIDATE = "private_verified_candidate"


@dataclass(frozen=True)
class FireshareDetailsResult:
    media_kind: FireshareMediaKind
    fireshare_id: str
    state: DetailsState
    http_status: int | None = None
    id_matches: bool | None = None
    available: bool | None = None
    private: bool | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class ReconciliationResult:
    operation_id: str
    details: FireshareDetailsResult
    observation_saved: bool


class FireshareDetailsReader:
    """Read details through an injected authenticated session/cookie context."""

    def __init__(self, endpoint: str, *, session: Any, timeout: float = 10.0):
        parsed = urlsplit(endpoint)
        if (parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("endpoint must be a clean HTTPS origin")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        self._origin = f"https://{parsed.netloc}"
        self._session = session
        self._timeout = timeout

    @property
    def endpoint(self) -> str:
        return self._origin

    def read(self, kind: FireshareMediaKind, fireshare_id: str) -> FireshareDetailsResult:
        if kind not in (FireshareMediaKind.VIDEO, FireshareMediaKind.IMAGE):
            raise ValueError("unsupported media kind")
        if not isinstance(fireshare_id, str) or not _ID_RE.fullmatch(fireshare_id):
            raise ValueError("Fireshare ID must be a 32-character hex digest")
        requested_id = fireshare_id.lower()
        route = "video" if kind is FireshareMediaKind.VIDEO else "image"
        try:
            response = self._session.get(
                f"{self._origin}/api/{route}/details/{requested_id}",
                timeout=self._timeout,
                verify=True,
                allow_redirects=False,
            )
        except requests.Timeout:
            return _indeterminate(kind, requested_id, "timeout")
        except requests.RequestException:
            return _indeterminate(kind, requested_id, "transport_error")
        status = getattr(response, "status_code", None)
        if status != 200:
            return _indeterminate(kind, requested_id, _status_error(status), status)
        try:
            body = response.json()
        except (ValueError, TypeError):
            return _indeterminate(kind, requested_id, "invalid_json", status)
        id_key = "video_id" if kind is FireshareMediaKind.VIDEO else "image_id"
        if not isinstance(body, dict) or not isinstance(body.get(id_key), str) or not isinstance(body.get("available"), bool) or not isinstance(body.get("info"), dict):
            return _indeterminate(kind, requested_id, "invalid_schema", status)
        id_matches = body[id_key].lower() == requested_id
        if not id_matches:
            return _indeterminate(kind, requested_id, "id_mismatch", status, id_matches=False)
        if body["available"] is not True:
            return _indeterminate(kind, requested_id, "not_available", status, id_matches=True, available=False)
        private = body["info"].get("private")
        if not isinstance(private, bool):
            return _indeterminate(kind, requested_id, "privacy_unreported", status, id_matches=True, available=True)
        return FireshareDetailsResult(
            kind, requested_id,
            DetailsState.PRIVATE_VERIFIED_CANDIDATE if private else DetailsState.INDEXED_CANDIDATE,
            status, True, True, private,
        )


def reconcile_upload_operation(
    *, database_path: str | Path, operation_id: str, reader: FireshareDetailsReader,
) -> ReconciliationResult:
    """Read and persist one observation for an existing upload operation only."""
    if not isinstance(operation_id, str) or not operation_id.strip():
        raise ValueError("operation_id required")
    db_path = Path(database_path).expanduser().resolve()
    connection = _connect(db_path)
    try:
        operation = connection.execute(
            "SELECT operation_id,endpoint,media_kind,fireshare_id,state FROM fireshare_upload_operations WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
    finally:
        connection.close()
    if operation is None:
        raise ValueError("upload operation not found")
    if operation["state"] not in ("pending_reconciliation", "accepted_not_indexed"):
        raise ValueError("upload operation is not reconcilable")
    try:
        kind = FireshareMediaKind(operation["media_kind"])
    except ValueError as error:
        raise ValueError("unsupported stored media kind") from error
    if reader.endpoint != operation["endpoint"]:
        raise ValueError("reader endpoint does not match upload operation")

    result = reader.read(kind, operation["fireshare_id"])
    checked = datetime.now(timezone.utc).isoformat()
    connection = _connect(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        old = connection.execute(
            "SELECT indexed_observed_at,private_observed_at FROM fireshare_reconciliation_observations WHERE operation_id=?",
            (operation_id,),
        ).fetchone()
        indexed_at = old["indexed_observed_at"] if old else None
        private_at = old["private_observed_at"] if old else None
        if result.id_matches is True and result.available is True:
            indexed_at = indexed_at or checked
        if result.id_matches is True and result.available is True and result.private is True:
            private_at = private_at or checked
        connection.execute(
            "INSERT INTO fireshare_reconciliation_observations "
            "(operation_id,last_state,last_checked_at,last_error_code,last_http_status,remote_id_matches,remote_available,remote_private,indexed_observed_at,private_observed_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(operation_id) DO UPDATE SET "
            "last_state=excluded.last_state,last_checked_at=excluded.last_checked_at,last_error_code=excluded.last_error_code,"
            "last_http_status=excluded.last_http_status,remote_id_matches=excluded.remote_id_matches,"
            "remote_available=excluded.remote_available,remote_private=excluded.remote_private,"
            "indexed_observed_at=COALESCE(fireshare_reconciliation_observations.indexed_observed_at,excluded.indexed_observed_at),"
            "private_observed_at=COALESCE(fireshare_reconciliation_observations.private_observed_at,excluded.private_observed_at)",
            (operation_id, result.state.value, checked, result.error_code, result.http_status,
             _bool_int(result.id_matches), _bool_int(result.available), _bool_int(result.private), indexed_at, private_at),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return ReconciliationResult(operation_id, result, True)


def _indeterminate(kind: FireshareMediaKind, fireshare_id: str, code: str, status: int | None = None, **values: Any) -> FireshareDetailsResult:
    return FireshareDetailsResult(kind, fireshare_id, DetailsState.INDETERMINATE, status, error_code=code, **values)


def _status_error(status: Any) -> str:
    if status in (401, 403):
        return "auth_unavailable"
    if status == 404:
        return "not_found_or_processing"
    if isinstance(status, int) and status >= 500:
        return "remote_error"
    return "unexpected_http_status"


def _bool_int(value: bool | None) -> int | None:
    return None if value is None else int(value)
