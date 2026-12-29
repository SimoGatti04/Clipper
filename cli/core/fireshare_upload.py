"""Conservative token-API upload operation for explicitly pending inventory items.

No production caller currently constructs a PrivateDefaultProof: uploads stay
blocked until effective instance privacy is independently verified.
"""
from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import os
import sqlite3
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
import xxhash

from .fireshare_remote import (
    CapabilityState, FireshareMediaKind, FireshareRemoteAdapter,
    RemoteCheckState,
)
from .inventory import _connect, verify_content
from .volume_identity import VolumeIdentity, resolve_volume_identity

CHUNK_SIZE = 8 * 1024 * 1024
PREFIX_LIMIT = 16 * 1024 * 1024

class UploadState(str, Enum):
    DUPLICATE_CANDIDATE = "duplicate_candidate"
    INDETERMINATE = "indeterminate"
    PRIVACY_UNVERIFIED = "privacy_unverified"
    PENDING_RECONCILIATION = "pending_reconciliation"
    ACCEPTED_NOT_INDEXED = "accepted_not_indexed"

@dataclass(frozen=True)
class PrivateDefaultProof:
    """Evidence supplied by an effective-config verifier, never a bare bool."""
    endpoint: str
    provenance: str
    reference: str
    effective_private_default: bool

@dataclass(frozen=True)
class UploadResult:
    state: UploadState
    media_kind: FireshareMediaKind
    fireshare_id: str
    operation_id: str | None = None
    http_status: int | None = None
    error_code: str | None = None


def _clean_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("endpoint must be a clean HTTPS origin")
    return f"https://{parsed.netloc}"


def _open_registered(root: Path, relative_path: str, record: Any):
    parts = Path(relative_path).parts
    path = root.joinpath(*parts)
    for parent in (root, *[root.joinpath(*parts[:i]) for i in range(1, len(parts))]):
        if parent.is_symlink() or not parent.is_dir():
            raise OSError("source path changed")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    details = os.fstat(fd)
    if not stat.S_ISREG(details.st_mode) or (details.st_dev, details.st_ino, details.st_size, details.st_mtime_ns) != (
        record["device_id"], record["inode"], record["size"], record["mtime_ns"]
    ):
        os.close(fd)
        raise OSError("registered source changed")
    return os.fdopen(fd, "rb")


def _hashes(stream: Any) -> tuple[str, str, int, tuple[str, ...]]:
    sha = hashlib.sha256()
    remote = xxhash.xxh3_128()
    size = 0
    prefix_left = PREFIX_LIMIT
    chunks: list[str] = []
    stream.seek(0)
    while data := stream.read(CHUNK_SIZE):
        size += len(data)
        sha.update(data)
        chunks.append(hashlib.sha256(data).hexdigest())
        if prefix_left:
            prefix = data[:prefix_left]
            remote.update(prefix)
            prefix_left -= len(prefix)
    stream.seek(0)
    return sha.hexdigest(), remote.hexdigest(), size, tuple(chunks)


def _registered_root(volume_id: str, database_path: Path) -> Path:
    connection = _connect(database_path)
    try:
        row = connection.execute("SELECT root_path FROM sources WHERE volume_id=?", (volume_id,)).fetchone()
        if row is None:
            raise ValueError("source is not registered")
        return Path(row["root_path"])
    finally:
        connection.close()

def _same_registered_volume(resolver, root: Path, expected: VolumeIdentity) -> bool:
    try:
        current = resolver(root)
        return isinstance(current, VolumeIdentity) and expected.same_volume(current)
    except Exception:
        return False

def upload_pending_occurrence(
    *, volume_id: str, relative_path: str, media_kind: FireshareMediaKind,
    endpoint: str, access_token: str, adapter: FireshareRemoteAdapter,
    session: Any, private_default_proof: PrivateDefaultProof | None,
    database_path: str | os.PathLike[str], timeout: float = 20.0,
    _identity_resolver=None,
) -> UploadResult:
    """Upload one verified pending occurrence; uncertain attempts are never resent.

    Token secrets are used only in headers. A 201 is acceptance, not indexing.
    Every attempted chunk POST is durably marked before control enters HTTP.
    """
    origin = _clean_endpoint(endpoint)
    if adapter.endpoint != origin or not adapter.uses_access_token(access_token):
        return UploadResult(UploadState.INDETERMINATE, media_kind, "", error_code="adapter_auth_context_mismatch")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    if not access_token:
        raise ValueError("access token required")
    if media_kind not in (FireshareMediaKind.VIDEO, FireshareMediaKind.IMAGE):
        raise ValueError("unsupported media kind")
    if private_default_proof is None or not (
        private_default_proof.endpoint == origin
        and private_default_proof.provenance == "effective_instance_config_readback"
        and isinstance(private_default_proof.reference, str)
        and bool(private_default_proof.reference.strip())
        and private_default_proof.effective_private_default is True
    ):
        return UploadResult(UploadState.PRIVACY_UNVERIFIED, media_kind, "")

    db_path = Path(database_path).expanduser().resolve()
    resolver = _identity_resolver or resolve_volume_identity
    try:
        root = _registered_root(volume_id, db_path)
        registered_identity = resolver(root)
        if not isinstance(registered_identity, VolumeIdentity):
            raise ValueError("identity provider returned no persistent volume identity")
        verified = verify_content(
            volume_id, relative_path, database_path=db_path, identity_resolver=resolver
        )
    except Exception:
        return UploadResult(UploadState.INDETERMINATE, media_kind, "", error_code="source_identity_unverified")
    if verified.review_required:
        return UploadResult(UploadState.INDETERMINATE, media_kind, "", error_code="review_required")
    connection = _connect(db_path)
    try:
        row = connection.execute(
            "SELECT s.root_path,s.policy,o.disposition,o.verification_state,o.review_required,o.content_sha256, "
            "o.device_id,o.inode,o.size,o.mtime_ns "
            "FROM sources s JOIN occurrences o USING(volume_id) "
            "WHERE s.volume_id=? AND o.relative_path=?", (volume_id, relative_path)
        ).fetchone()
        if row is None or row["policy"] != "historic" or row["disposition"] != "pending_import" or row["verification_state"] != "verified" or row["review_required"] or row["content_sha256"] != verified.sha256:
            return UploadResult(UploadState.INDETERMINATE, media_kind, "", error_code="not_eligible")
        path = Path(row["root_path"]) / relative_path
        if not _same_registered_volume(resolver, Path(row["root_path"]), registered_identity):
            return UploadResult(UploadState.INDETERMINATE, media_kind, "", error_code="source_identity_changed")
        with _open_registered(Path(row["root_path"]), relative_path, row) as verify_stream:
            sha256, remote_id, size, chunk_hashes = _hashes(verify_stream)
        if not _same_registered_volume(resolver, Path(row["root_path"]), registered_identity):
            return UploadResult(UploadState.INDETERMINATE, media_kind, remote_id, error_code="source_identity_changed")
        if size == 0 or sha256 != verified.sha256 or size != verified.size:
            return UploadResult(UploadState.INDETERMINATE, media_kind, remote_id, error_code="source_changed")

        # Existing intent always wins: it may already have sent bytes before a crash.
        prior = connection.execute(
            "SELECT operation_id,state,content_sha256 FROM fireshare_upload_operations WHERE endpoint=? AND media_kind=? AND fireshare_id=?",
            (origin, media_kind.value, remote_id),
        ).fetchone()
        if prior:
            state = UploadState.ACCEPTED_NOT_INDEXED if prior["state"] == "accepted_not_indexed" and prior["content_sha256"] == sha256 else UploadState.PENDING_RECONCILIATION
            code = "prior_intent_no_resend" if prior["content_sha256"] == sha256 else "remote_prefix_collision_review"
            return UploadResult(state, media_kind, remote_id, prior["operation_id"], error_code=code)
    finally:
        connection.close()

    capabilities = adapter.capabilities()
    if capabilities.state is CapabilityState.INDETERMINATE or (media_kind is FireshareMediaKind.IMAGE and capabilities.images_enabled is not True):
        return UploadResult(UploadState.INDETERMINATE, media_kind, remote_id, error_code="capability_unavailable")
    suffix = path.suffix.lower().lstrip(".")
    supported = capabilities.supported_video_types if media_kind is FireshareMediaKind.VIDEO else capabilities.supported_image_types
    if suffix not in {value.lower().lstrip(".") for value in supported}:
        return UploadResult(UploadState.INDETERMINATE, media_kind, remote_id, error_code="unsupported_format")
    lookup = adapter.lookup(media_kind, remote_id, capabilities=capabilities)
    if lookup.state is RemoteCheckState.EXISTS:
        return UploadResult(UploadState.DUPLICATE_CANDIDATE, media_kind, remote_id, error_code="prefix_id_candidate_exists")
    if lookup.state is not RemoteCheckState.ABSENT:
        return UploadResult(UploadState.INDETERMINATE, media_kind, remote_id, error_code="remote_check_indeterminate")

    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    chunks = max(1, (size + CHUNK_SIZE - 1) // CHUNK_SIZE)
    checksum = uuid.uuid4().hex
    operation_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    request_json = json.dumps({"file_name": path.name, "mime": mime, "chunk_checksum": checksum,
                               "privacy_gate_source": private_default_proof.provenance,
                               "private_default_verified": True}, sort_keys=True)
    connection = _connect(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        # Recheck uniqueness while holding the write transaction.
        prior = connection.execute(
            "SELECT operation_id,state,content_sha256 FROM fireshare_upload_operations WHERE endpoint=? AND media_kind=? AND fireshare_id=?",
            (origin, media_kind.value, remote_id),
        ).fetchone()
        if prior:
            connection.rollback()
            state = UploadState.ACCEPTED_NOT_INDEXED if prior["state"] == "accepted_not_indexed" and prior["content_sha256"] == sha256 else UploadState.PENDING_RECONCILIATION
            code = "prior_intent_no_resend" if prior["content_sha256"] == sha256 else "remote_prefix_collision_review"
            return UploadResult(state, media_kind, remote_id, prior["operation_id"], error_code=code)
        connection.execute(
            "INSERT INTO fireshare_upload_operations(operation_id,endpoint,volume_id,relative_path,content_sha256,media_kind,fireshare_id,size,request_json,state,next_chunk,chunk_count,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'intent',1,?,?,?)",
            (operation_id, origin, volume_id, relative_path, sha256, media_kind.value, remote_id, size, request_json, chunks, now, now),
        )
        connection.commit()
    finally:
        connection.close()

    headers = {"Authorization": f"Bearer {access_token}"}
    try:
        with _open_registered(Path(row["root_path"]), relative_path, row) as stream:
            for part in range(1, chunks + 1):
                data = stream.read(CHUNK_SIZE)
                if hashlib.sha256(data).hexdigest() != chunk_hashes[part - 1]:
                    return UploadResult(UploadState.INDETERMINATE if part == 1 else UploadState.PENDING_RECONCILIATION, media_kind, remote_id, operation_id if part > 1 else None, error_code="source_changed_during_stream")
                # Persist possible-send state before invoking the HTTP stack.
                connection = _connect(db_path)
                try:
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute("UPDATE fireshare_upload_operations SET state='pending_reconciliation',next_chunk=?,updated_at=? WHERE operation_id=?", (part, datetime.now(timezone.utc).isoformat(), operation_id))
                    connection.commit()
                finally:
                    connection.close()
                if not _same_registered_volume(resolver, Path(row["root_path"]), registered_identity):
                    return UploadResult(
                        UploadState.INDETERMINATE if part == 1 else UploadState.PENDING_RECONCILIATION,
                        media_kind, remote_id, operation_id if part > 1 else None,
                        error_code="source_identity_changed_before_chunk",
                    )
                response = session.post(
                    f"{origin}/api/upload/token/chunked", headers=headers,
                    data={"chunkPart": str(part), "totalChunks": str(chunks), "checkSum": checksum,
                          "fileName": path.name, "fileSize": str(size)},
                    files={"blob": (path.name, data, mime)}, timeout=timeout,
                    verify=True, allow_redirects=False,
                )
                expected = 201 if part == chunks else 202
                if response.status_code != expected:
                    return UploadResult(UploadState.PENDING_RECONCILIATION, media_kind, remote_id, operation_id, response.status_code, "unexpected_chunk_status")
                if part == chunks:
                    connection = _connect(db_path)
                    try:
                        connection.execute("BEGIN IMMEDIATE")
                        connection.execute("UPDATE fireshare_upload_operations SET state='accepted_not_indexed',next_chunk=?,updated_at=? WHERE operation_id=?", (chunks + 1, datetime.now(timezone.utc).isoformat(), operation_id))
                        connection.commit()
                    finally:
                        connection.close()
                    return UploadResult(UploadState.ACCEPTED_NOT_INDEXED, media_kind, remote_id, operation_id, 201)
        return UploadResult(UploadState.PENDING_RECONCILIATION, media_kind, remote_id, operation_id, error_code="no_acceptance")
    except requests.RequestException:
        return UploadResult(UploadState.PENDING_RECONCILIATION, media_kind, remote_id, operation_id, error_code="transport_uncertain")
    except Exception:
        return UploadResult(UploadState.PENDING_RECONCILIATION, media_kind, remote_id, operation_id, error_code="upload_error_uncertain")
