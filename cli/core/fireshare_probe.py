"""One-item, read-only Fireshare token-API candidate probe."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .fireshare_candidate import LocalFireshareCandidateError, candidate_for_verified_occurrence
from .fireshare_identity import PREFIX_LIMIT
from .fireshare_remote import (
    CapabilityState,
    FireshareMediaKind,
    FireshareRemoteAdapter,
    RemoteCheckState,
)
from .inventory import (
    DatabaseError, _readonly_connection, select_local_deduplicated_video_candidate,
)
from .fireshare_observations import (
    ExistenceObservationError, has_existence_observation_for_group,
    normalize_endpoint, select_next_unobserved_video_candidate,
    validate_existence_observation_target,
)
from .volume_identity import VolumeIdentity, resolve_volume_identity

_VIDEO_EXTENSIONS = frozenset({".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"})
_WATCH_VIDEO_ID = re.compile(r"^/w/([0-9a-fA-F]{32})$")


class FireshareProbeError(ValueError):
    """Sanitized failure carrying only a stable stage and code."""

    def __init__(self, stage: str, error_code: str) -> None:
        self.stage = stage
        self.error_code = error_code
        super().__init__(error_code)


@dataclass(frozen=True)
class ProbeObservation:
    """Internal identity of one completed lookup, never intended for display."""
    endpoint: str = field(repr=False)
    content_sha256: str = field(repr=False)
    media_kind: FireshareMediaKind = field(repr=False)
    fireshare_id: str = field(repr=False)
    result: RemoteCheckState
    checked_at: str
    error_code: str | None = None

@dataclass(frozen=True)
class RemoteProbeResult:
    stage: str
    outcome: str
    capability_state: str
    lookup_state: str
    privacy: str = "unverified"
    local_candidate_ready: bool = False
    exact_content_verified: bool = False
    error_code: str | None = None
    observation_recorded: bool | None = field(default=None, compare=False, repr=False)
    observation_error_code: str | None = field(default=None, compare=False, repr=False)


def validate_probe_arguments(
    *, endpoint: str, max_items: int = 1, max_local_bytes: int = PREFIX_LIMIT,
    timeout_seconds: float = 10, candidate_position: int = 1,
) -> str:
    """Validate fixed safety bounds before prompting for a token or touching data/network."""
    try:
        parsed = urlsplit(endpoint) if isinstance(endpoint, str) else None
    except ValueError:
        raise FireshareProbeError("arguments", "invalid_endpoint") from None
    if (
        parsed is None or endpoint != endpoint.strip() or any(c.isspace() or ord(c) < 32 for c in endpoint)
        or "\\" in endpoint or parsed.scheme != "https" or not parsed.netloc or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment or parsed.path not in ("", "/")
    ):
        raise FireshareProbeError("arguments", "invalid_endpoint")
    try:
        _ = parsed.port
    except ValueError:
        raise FireshareProbeError("arguments", "invalid_endpoint") from None
    if isinstance(max_items, bool) or not isinstance(max_items, int) or max_items != 1:
        raise FireshareProbeError("arguments", "max_items_must_be_one")
    if isinstance(max_local_bytes, bool) or not isinstance(max_local_bytes, int) or max_local_bytes != PREFIX_LIMIT:
        raise FireshareProbeError("arguments", "local_byte_limit_must_be_16_mib")
    if (isinstance(candidate_position, bool) or not isinstance(candidate_position, int)
            or not 1 <= candidate_position <= 6):
        raise FireshareProbeError("arguments", "candidate_position_out_of_range")
    if (
        isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds) or timeout_seconds <= 0 or timeout_seconds > 10
    ):
        raise FireshareProbeError("arguments", "timeout_out_of_range")
    return f"{parsed.scheme}://{parsed.netloc}"


def _watch_link_video_id(watch_url: str, endpoint_origin: str) -> str:
    """Return a video ID only from a same-origin Fireshare watch link."""
    try:
        watch = urlsplit(watch_url) if isinstance(watch_url, str) else None
        endpoint = urlsplit(endpoint_origin)
        if (
            watch is None or not watch_url or watch_url != watch_url.strip()
            or any(c.isspace() or ord(c) < 32 for c in watch_url) or "\\" in watch_url
            or watch.scheme.lower() != "https" or not watch.netloc or not watch.hostname
            or watch.username is not None or watch.password is not None
            or watch.query or watch.fragment
        ):
            raise ValueError
        watch_port = watch.port or 443
        endpoint_port = endpoint.port or 443
        if (watch.hostname.lower(), watch_port) != (endpoint.hostname.lower(), endpoint_port):
            raise ValueError
        match = _WATCH_VIDEO_ID.fullmatch(watch.path)
        if match is None:
            raise ValueError
        return match.group(1).lower()
    except (AttributeError, TypeError, ValueError):
        raise FireshareProbeError("reference", "invalid_watch_link") from None


def validate_remote_watch_link(watch_url: str, endpoint: str) -> str:
    """Validate a hidden user-supplied watch link against a clean HTTPS origin."""
    origin = validate_probe_arguments(endpoint=endpoint)
    return _watch_link_video_id(watch_url, origin)


def probe_known_remote_video(
    *, endpoint: str, access_token: str, watch_url: str, session: Any,
    max_items: int = 1, timeout_seconds: float = 10,
) -> RemoteProbeResult:
    """Validate one owner-supplied watch link using at most two GET-only requests.

    This remote positive control never reads local files or SQLite and cannot
    establish a local-to-remote content match.
    """
    origin = validate_probe_arguments(
        endpoint=endpoint, max_items=max_items, timeout_seconds=timeout_seconds,
    )
    video_id = _watch_link_video_id(watch_url, origin)
    if not isinstance(access_token, str) or not access_token.strip():
        raise FireshareProbeError("authentication", "token_required")

    adapter = FireshareRemoteAdapter(origin, access_token, session=session, timeout=float(timeout_seconds))
    capabilities = adapter.capabilities()
    if capabilities.state is CapabilityState.INDETERMINATE:
        return RemoteProbeResult(
            "capabilities", "indeterminate", capabilities.state.value, "not_run",
            error_code=capabilities.error_code or "capability_check_failed",
        )

    lookup = adapter.lookup(FireshareMediaKind.VIDEO, video_id, capabilities=capabilities)
    if lookup.state is RemoteCheckState.EXISTS:
        outcome = "remote_reference_present_at_check_time"
    elif lookup.state is RemoteCheckState.ABSENT:
        outcome = "reported_absent_at_check_time"
    else:
        outcome = "indeterminate"
    return RemoteProbeResult(
        stage="existence_check", outcome=outcome,
        capability_state=capabilities.state.value, lookup_state=lookup.state.value,
        privacy=capabilities.privacy.value, local_candidate_ready=False,
        exact_content_verified=False, error_code=lookup.error_code,
    )


def _one_verified_video(
    *, volume_id: str, database_path: str | Path, supported_video_types: tuple[str, ...],
    candidate_position: int = 1,
) -> str:
    """Select one 1-based BINARY-sorted eligible video position; not a durable cursor."""
    if (isinstance(candidate_position, bool) or not isinstance(candidate_position, int)
            or not 1 <= candidate_position <= 6):
        raise FireshareProbeError("local_selection", "candidate_position_out_of_range")
    supported = {str(item).lower().lstrip(".") for item in supported_video_types}
    extensions = sorted(extension for extension in _VIDEO_EXTENSIONS if extension[1:] in supported)
    if not extensions:
        raise FireshareProbeError("local_selection", "no_eligible_video")
    connection = None
    try:
        connection = _readonly_connection(database_path)
        if connection is None:
            raise FireshareProbeError("local_selection", "inventory_unavailable")
        if connection.execute("PRAGMA user_version").fetchone()[0] not in (6, 7):
            raise FireshareProbeError("local_selection", "inventory_schema_unsupported")
        suffix_conditions = " OR ".join("lower(o.relative_path) GLOB ?" for _ in extensions)
        rows = connection.execute(
            "SELECT o.relative_path FROM occurrences o "
            "JOIN sources s ON s.volume_id=o.volume_id "
            "WHERE o.volume_id=? AND s.policy='historic' AND s.baseline_complete=1 "
            "AND o.disposition='pending_import' AND o.verification_state='verified' "
            "AND o.review_required=0 AND o.content_sha256 IS NOT NULL "
            f"AND ({suffix_conditions}) "
            "ORDER BY o.relative_path COLLATE BINARY LIMIT 1 OFFSET ?",
            (volume_id, *(f"*{extension}" for extension in extensions), candidate_position - 1),
        ).fetchall()
    except FireshareProbeError:
        raise
    except Exception:
        raise FireshareProbeError("local_selection", "inventory_unavailable") from None
    finally:
        if connection is not None:
            connection.close()
    if not rows:
        raise FireshareProbeError("local_selection", "no_eligible_video")
    return rows[0]["relative_path"]


def probe_one_unique_verified_video(
    *, endpoint: str, access_token: str, database_path: str | Path, session: Any,
    identity_resolver: Callable[[Path], VolumeIdentity] = resolve_volume_identity,
    max_items: int = 1, max_local_bytes: int = PREFIX_LIMIT, timeout_seconds: float = 10,
    candidate_position: int = 1,
    observation_recorder: Callable[[ProbeObservation], Any] | None = None,
    next_unobserved: bool = False,
) -> RemoteProbeResult:
    """Probe one distinct local full-SHA group via the read-only token API.

    Position 1..6 is a bounded selection ordinal, not a durable cursor: inventory
    changes or capability changes can shift it. Fireshare IDs remain 16-MiB
    prefix candidates and never prove full-file equivalence.
    """
    origin = validate_probe_arguments(
        endpoint=endpoint, max_items=max_items, max_local_bytes=max_local_bytes,
        timeout_seconds=timeout_seconds, candidate_position=candidate_position,
    )
    if next_unobserved and observation_recorder is None:
        raise FireshareProbeError("arguments", "next_unobserved_requires_recording")
    if next_unobserved:
        try:
            validate_existence_observation_target(database_path=database_path)
        except ExistenceObservationError as error:
            raise FireshareProbeError("observation", error.code) from None
    if not isinstance(access_token, str) or not access_token.strip():
        raise FireshareProbeError("authentication", "token_required")
    adapter = FireshareRemoteAdapter(origin, access_token, session=session, timeout=float(timeout_seconds))
    capabilities = adapter.capabilities()
    if capabilities.state is CapabilityState.INDETERMINATE:
        return RemoteProbeResult(
            "capabilities", "indeterminate", capabilities.state.value, "not_run",
            error_code=capabilities.error_code or "capability_check_failed",
        )
    supported = {str(value).lower().lstrip(".") for value in capabilities.supported_video_types}
    supported.intersection_update(extension[1:] for extension in _VIDEO_EXTENSIONS)
    if not supported:
        return RemoteProbeResult(
            "capabilities", "indeterminate", capabilities.state.value, "not_run",
            error_code="no_supported_video_types",
        )
    try:
        if next_unobserved:
            selected = select_next_unobserved_video_candidate(
                database_path=database_path, endpoint=origin,
                supported_video_types=tuple(supported),
            )
        else:
            selected = select_local_deduplicated_video_candidate(
                database_path=database_path, supported_video_types=tuple(supported),
                candidate_position=candidate_position,
            )
    except ExistenceObservationError as error:
        raise FireshareProbeError("local_selection", error.code) from None
    except (DatabaseError, ValueError):
        raise FireshareProbeError("local_selection", "inventory_unavailable") from None
    except Exception:
        raise FireshareProbeError("local_selection", "inventory_unavailable") from None
    if selected is None:
        code = "no_unobserved_video_candidate" if next_unobserved else "candidate_position_unavailable"
        raise FireshareProbeError("local_selection", code)
    try:
        candidate = candidate_for_verified_occurrence(
            volume_id=selected.volume_id, relative_path=selected.relative_path,
            database_path=database_path, identity_resolver=identity_resolver,
            expected_content_sha256=selected.content_sha256,
        )
    except LocalFireshareCandidateError as error:
        raise FireshareProbeError("local_candidate", error.code) from None
    except Exception:
        raise FireshareProbeError("local_candidate", "candidate_unavailable") from None
    if next_unobserved:
        try:
            if has_existence_observation_for_group(
                database_path=database_path, endpoint=origin,
                content_sha256=selected.content_sha256, media_kind=FireshareMediaKind.VIDEO,
            ):
                raise FireshareProbeError("local_selection", "candidate_observed_during_probe")
        except ExistenceObservationError as error:
            raise FireshareProbeError("local_selection", error.code) from None
    lookup = adapter.lookup(FireshareMediaKind.VIDEO, candidate.fireshare_id, capabilities=capabilities)
    checked_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    if lookup.state is RemoteCheckState.EXISTS:
        outcome = "remote_exists_candidate"
    elif lookup.state is RemoteCheckState.ABSENT:
        outcome = "reported_absent_at_check_time"
    else:
        outcome = "indeterminate"
    observation_recorded = None
    observation_error_code = None
    if observation_recorder is not None:
        try:
            observation_recorder(ProbeObservation(
                endpoint=origin, content_sha256=selected.content_sha256,
                media_kind=FireshareMediaKind.VIDEO, fireshare_id=candidate.fireshare_id,
                result=lookup.state, checked_at=checked_at, error_code=lookup.error_code,
            ))
        except Exception:
            observation_recorded = False
            observation_error_code = "observation_write_failed"
        else:
            observation_recorded = True
    return RemoteProbeResult(
        stage="existence_check", outcome=outcome,
        capability_state=capabilities.state.value, lookup_state=lookup.state.value,
        privacy=capabilities.privacy.value, local_candidate_ready=True,
        exact_content_verified=False, error_code=lookup.error_code,
        observation_recorded=observation_recorded,
        observation_error_code=observation_error_code,
    )

def probe_one_verified_video(
    *,
    endpoint: str,
    access_token: str,
    volume_id: str,
    database_path: str | Path,
    session: Any,
    identity_resolver: Callable[[Path], VolumeIdentity] = resolve_volume_identity,
    max_items: int = 1,
    max_local_bytes: int = PREFIX_LIMIT,
    timeout_seconds: float = 10,
    candidate_position: int = 1,
) -> RemoteProbeResult:
    """Run at most two sequential token GETs around one verified local prefix read.

    No remote detail request, media write, database write, or upload is possible
    through this operation. `exists=False` is only an observation at check time.
    """
    origin = validate_probe_arguments(
        endpoint=endpoint, max_items=max_items, max_local_bytes=max_local_bytes,
        timeout_seconds=timeout_seconds, candidate_position=candidate_position,
    )
    if not isinstance(access_token, str) or not access_token.strip():
        raise FireshareProbeError("authentication", "token_required")
    if not isinstance(volume_id, str) or not volume_id.strip() or volume_id != volume_id.strip():
        raise FireshareProbeError("arguments", "invalid_volume_id")

    adapter = FireshareRemoteAdapter(
        origin, access_token, session=session, timeout=float(timeout_seconds),
    )
    capabilities = adapter.capabilities()
    if capabilities.state is CapabilityState.INDETERMINATE:
        return RemoteProbeResult(
            "capabilities", "indeterminate", capabilities.state.value, "not_run",
            error_code=capabilities.error_code or "capability_check_failed",
        )
    supported = capabilities.supported_video_types
    if not supported:
        return RemoteProbeResult(
            "capabilities", "indeterminate", capabilities.state.value, "not_run",
            error_code="video_types_unavailable",
        )

    relative_path = _one_verified_video(
        volume_id=volume_id, database_path=database_path, supported_video_types=supported,
        candidate_position=candidate_position,
    )
    try:
        candidate = candidate_for_verified_occurrence(
            volume_id=volume_id,
            relative_path=relative_path,
            database_path=database_path,
            identity_resolver=identity_resolver,
        )
    except LocalFireshareCandidateError as error:
        # Only the candidate helper's stable code is allowed into diagnostics.
        raise FireshareProbeError("local_candidate", error.code) from None
    except Exception:
        raise FireshareProbeError("local_candidate", "candidate_unavailable") from None

    lookup = adapter.lookup(FireshareMediaKind.VIDEO, candidate.fireshare_id, capabilities=capabilities)
    if lookup.state is RemoteCheckState.INDETERMINATE:
        outcome = "indeterminate"
    elif lookup.state is RemoteCheckState.EXISTS:
        outcome = "remote_exists_candidate"
    elif lookup.state is RemoteCheckState.ABSENT:
        outcome = "reported_absent_at_check_time"
    else:
        outcome = "indeterminate"
    return RemoteProbeResult(
        stage="existence_check",
        outcome=outcome,
        capability_state=capabilities.state.value,
        lookup_state=lookup.state.value,
        privacy=capabilities.privacy.value,
        local_candidate_ready=True,
        exact_content_verified=False,
        error_code=lookup.error_code,
    )
