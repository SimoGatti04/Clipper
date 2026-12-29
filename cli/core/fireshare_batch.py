"""Bounded, sequential, opt-in Fireshare existence reconciliation.

The batch runner only reuses the existing one-item GET-only probe and the v7
append-only observation journal. It has no upload, detail, delete, or metadata
write path. A batch lock serializes cooperating CLI invocations, but file locks
are advisory and cannot stop an unrelated process from bypassing this code.
"""
from __future__ import annotations

import math
import os
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

try:  # macOS/Linux target; fail closed on platforms without advisory locks.
    import fcntl
except ImportError:  # pragma: no cover - exercised only on non-POSIX hosts
    fcntl = None  # type: ignore[assignment]

from .fireshare_identity import PREFIX_LIMIT
from .fireshare_observations import (
    ExistenceObservationError, ReconcileProgress, read_reconcile_progress,
)
from .fireshare_probe import (
    FireshareProbeError, ProbeObservation, RemoteProbeResult,
    probe_one_unique_verified_video, validate_probe_arguments,
)
from .volume_identity import VolumeIdentity, resolve_volume_identity

MAX_BATCH_ITEMS = 3
MIN_BATCH_INTERVAL_SECONDS = 30.0
DEFAULT_BATCH_INTERVAL_SECONDS = 60.0

class ReconcileBatchError(ValueError):
    """Sanitized batch failure; only a stable code is exposed."""

    def __init__(self, stage: str, code: str) -> None:
        self.stage = stage
        self.code = code
        super().__init__(code)

@dataclass(frozen=True)
class ReconcileBatchResult:
    state: str
    processed: int = 0
    remote_exists_candidate: int = 0
    reported_absent_at_check_time: int = 0
    indeterminate: int = 0
    stopped_error_code: str | None = None

    @property
    def completed(self) -> bool:
        return self.state in {"complete", "no_candidates"}

def validate_reconcile_batch_options(
    *, endpoint: str, max_items: int, min_interval_seconds: float,
    timeout_seconds: float,
) -> str:
    """Validate all fixed bounds before a token prompt or network request."""
    origin = validate_probe_arguments(
        endpoint=endpoint, max_items=1, max_local_bytes=PREFIX_LIMIT,
        timeout_seconds=timeout_seconds, candidate_position=1,
    )
    if isinstance(max_items, bool) or not isinstance(max_items, int) or not 1 <= max_items <= MAX_BATCH_ITEMS:
        raise ReconcileBatchError("arguments", "max_items_out_of_range")
    if (
        isinstance(min_interval_seconds, bool)
        or not isinstance(min_interval_seconds, (int, float))
        or not math.isfinite(min_interval_seconds)
        or min_interval_seconds < MIN_BATCH_INTERVAL_SECONDS
    ):
        raise ReconcileBatchError("arguments", "min_interval_too_small")
    return origin

def read_reconcile_batch_preflight(
    *, database_path: str | Path, endpoint: str, max_items: int = 1,
    min_interval_seconds: float = DEFAULT_BATCH_INTERVAL_SECONDS,
    timeout_seconds: float = 10.0,
) -> ReconcileProgress:
    """Read aggregate endpoint-scoped progress without media or network access."""
    origin = validate_reconcile_batch_options(
        endpoint=endpoint, max_items=max_items,
        min_interval_seconds=min_interval_seconds, timeout_seconds=timeout_seconds,
    )
    try:
        return read_reconcile_progress(database_path=database_path, endpoint=origin)
    except ExistenceObservationError as error:
        raise ReconcileBatchError("observation", error.code) from None
    except Exception:
        raise ReconcileBatchError("observation", "inventory_unavailable") from None

def _validate_database_path(database_path: str | Path) -> Path:
    try:
        path = Path(database_path).expanduser().resolve(strict=False)
        if not path.is_file():
            raise ReconcileBatchError("lock", "inventory_unavailable")
        return path
    except ReconcileBatchError:
        raise
    except OSError:
        raise ReconcileBatchError("lock", "inventory_unavailable") from None

@contextmanager
def reconcile_batch_lock(database_path: str | Path) -> Iterator[None]:
    """Hold a fail-fast advisory lock next to the existing SQLite database."""
    if fcntl is None:
        raise ReconcileBatchError("lock", "lock_unavailable")
    path = _validate_database_path(database_path)
    lock_path = path.with_name(path.name + ".reconcile.lock")
    descriptor = -1
    try:
        try:
            existing = os.lstat(lock_path)
        except FileNotFoundError:
            existing = None
        except OSError:
            raise ReconcileBatchError("lock", "lock_unavailable") from None
        if existing is not None:
            if stat.S_ISLNK(existing.st_mode):
                raise ReconcileBatchError("lock", "lock_invalid")
            if not stat.S_ISREG(existing.st_mode):
                raise ReconcileBatchError("lock", "lock_invalid")
            if existing.st_uid != os.geteuid() or existing.st_mode & 0o077:
                raise ReconcileBatchError("lock", "lock_permissions_invalid")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except FileExistsError:
            raise ReconcileBatchError("lock", "lock_invalid") from None
        except OSError:
            raise ReconcileBatchError("lock", "lock_unavailable") from None
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_uid != os.geteuid()
            or opened.st_mode & 0o077
        ):
            raise ReconcileBatchError("lock", "lock_permissions_invalid")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReconcileBatchError("lock", "lock_held") from None
        except OSError:
            raise ReconcileBatchError("lock", "lock_unavailable") from None
        try:
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        if descriptor >= 0:
            os.close(descriptor)

def run_reconcile_batch(
    *, endpoint: str, access_token: str, database_path: str | Path, session: Any,
    observation_recorder: Callable[[ProbeObservation], Any],
    identity_resolver: Callable[[Path], VolumeIdentity] = resolve_volume_identity,
    max_items: int = 1,
    min_interval_seconds: float = DEFAULT_BATCH_INTERVAL_SECONDS,
    timeout_seconds: float = 10.0,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    probe: Callable[..., RemoteProbeResult] = probe_one_unique_verified_video,
) -> ReconcileBatchResult:
    """Run at most three sequential next-unobserved probes, stopping on doubt.

    Existing journal rows determine selection. The runner never retries an
    indeterminate result and never treats a missing remote candidate as an
    upload permission. A failure after any GET stops the batch immediately.
    """
    origin = validate_reconcile_batch_options(
        endpoint=endpoint, max_items=max_items,
        min_interval_seconds=min_interval_seconds, timeout_seconds=timeout_seconds,
    )
    if not isinstance(access_token, str) or not access_token.strip():
        raise ReconcileBatchError("authentication", "token_required")
    if not callable(observation_recorder):
        raise ReconcileBatchError("arguments", "observation_recorder_required")
    try:
        progress = read_reconcile_progress(database_path=database_path, endpoint=origin)
    except ExistenceObservationError as error:
        raise ReconcileBatchError("observation", error.code) from None
    except Exception:
        raise ReconcileBatchError("observation", "inventory_unavailable") from None
    if progress.never_observed_groups == 0:
        return ReconcileBatchResult("no_candidates")

    previous_start: float | None = None
    processed = exists = absent = indeterminate = 0
    for _ in range(max_items):
        now = monotonic()
        if previous_start is not None:
            remaining = min_interval_seconds - (now - previous_start)
            if remaining > 0:
                sleep(remaining)
                now = monotonic()
        previous_start = now
        try:
            result = probe(
                endpoint=origin, access_token=access_token, database_path=database_path,
                session=session, identity_resolver=identity_resolver,
                max_items=1, max_local_bytes=PREFIX_LIMIT, timeout_seconds=timeout_seconds,
                candidate_position=1, observation_recorder=observation_recorder,
                next_unobserved=True,
            )
        except FireshareProbeError as error:
            if error.error_code == "no_unobserved_video_candidate":
                return ReconcileBatchResult(
                    "complete", processed, exists, absent, indeterminate,
                )
            return ReconcileBatchResult(
                "stopped", processed, exists, absent, indeterminate, error.error_code,
            )
        except Exception:
            return ReconcileBatchResult(
                "stopped", processed, exists, absent, indeterminate, "batch_probe_failed",
            )
        if result.observation_recorded is not True:
            return ReconcileBatchResult(
                "stopped", processed, exists, absent, indeterminate,
                result.observation_error_code or "observation_not_recorded",
            )
        processed += 1
        if result.outcome == "remote_exists_candidate":
            exists += 1
        elif result.outcome == "reported_absent_at_check_time":
            absent += 1
        elif result.outcome == "indeterminate":
            indeterminate += 1
            return ReconcileBatchResult(
                "stopped", processed, exists, absent, indeterminate,
                result.error_code or "indeterminate",
            )
        else:
            return ReconcileBatchResult(
                "stopped", processed, exists, absent, indeterminate, "unexpected_outcome",
            )
    return ReconcileBatchResult("complete", processed, exists, absent, indeterminate)

MAX_SESSION_ITEMS = 100
MAX_SESSION_RUNTIME_SECONDS = 1800.0
DEFAULT_SESSION_ITEMS = 10
DEFAULT_SESSION_RUNTIME_SECONDS = 900.0
MIN_SESSION_INTERVAL_SECONDS = 5.0
DEFAULT_SESSION_INTERVAL_SECONDS = 10.0

@dataclass(frozen=True)
class ReconcileSessionResult:
    state: str
    processed: int = 0
    remote_exists_candidate: int = 0
    reported_absent_at_check_time: int = 0
    indeterminate: int = 0
    stopped_error_code: str | None = None
    elapsed_seconds: float = 0.0

    @property
    def completed(self) -> bool:
        return self.state in {"complete", "no_candidates", "limit_reached"}

def validate_reconcile_session_options(
    *, endpoint: str, max_items: int, max_runtime_seconds: float,
    min_interval_seconds: float, timeout_seconds: float,
) -> str:
    """Validate session bounds; never relax the 100-item/30-minute hard caps."""
    origin = validate_probe_arguments(
        endpoint=endpoint, max_items=1, max_local_bytes=PREFIX_LIMIT,
        timeout_seconds=timeout_seconds, candidate_position=1,
    )
    if (
        isinstance(max_items, bool) or not isinstance(max_items, int)
        or not 1 <= max_items <= MAX_SESSION_ITEMS
    ):
        raise ReconcileBatchError("arguments", "max_items_out_of_range")
    if (
        isinstance(max_runtime_seconds, bool)
        or not isinstance(max_runtime_seconds, (int, float))
        or not math.isfinite(max_runtime_seconds)
        or not 1 <= max_runtime_seconds <= MAX_SESSION_RUNTIME_SECONDS
    ):
        raise ReconcileBatchError("arguments", "runtime_out_of_range")
    if (
        isinstance(min_interval_seconds, bool)
        or not isinstance(min_interval_seconds, (int, float))
        or not math.isfinite(min_interval_seconds)
        or min_interval_seconds < MIN_SESSION_INTERVAL_SECONDS
    ):
        raise ReconcileBatchError("arguments", "min_interval_too_small")
    return origin

def read_reconcile_session_preflight(
    *, database_path: str | Path, endpoint: str,
    max_items: int = DEFAULT_SESSION_ITEMS,
    max_runtime_seconds: float = DEFAULT_SESSION_RUNTIME_SECONDS,
    min_interval_seconds: float = DEFAULT_SESSION_INTERVAL_SECONDS,
    timeout_seconds: float = 10.0,
) -> ReconcileProgress:
    origin = validate_reconcile_session_options(
        endpoint=endpoint, max_items=max_items,
        max_runtime_seconds=max_runtime_seconds,
        min_interval_seconds=min_interval_seconds, timeout_seconds=timeout_seconds,
    )
    try:
        return read_reconcile_progress(database_path=database_path, endpoint=origin)
    except ExistenceObservationError as error:
        raise ReconcileBatchError("observation", error.code) from None
    except Exception:
        raise ReconcileBatchError("observation", "inventory_unavailable") from None

def run_reconcile_session(
    *, endpoint: str, access_token: str, database_path: str | Path, session: Any,
    observation_recorder: Callable[[ProbeObservation], Any],
    identity_resolver: Callable[[Path], VolumeIdentity] = resolve_volume_identity,
    max_items: int = DEFAULT_SESSION_ITEMS,
    max_runtime_seconds: float = DEFAULT_SESSION_RUNTIME_SECONDS,
    min_interval_seconds: float = DEFAULT_SESSION_INTERVAL_SECONDS,
    timeout_seconds: float = 10.0,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    probe: Callable[..., RemoteProbeResult] = probe_one_unique_verified_video,
) -> ReconcileSessionResult:
    """Run one owner-started bounded session; restart progress comes from v7 journal.

    Runtime is a soft wall-clock budget: no new probe starts unless the remaining
    budget accommodates the configured interval (after item one) plus two GET
    timeouts. An already-started request is not forcibly killed. KeyboardInterrupt
    is converted to a sanitized partial result; each completed observation was
    committed before the next item could begin.
    """
    origin = validate_reconcile_session_options(
        endpoint=endpoint, max_items=max_items,
        max_runtime_seconds=max_runtime_seconds,
        min_interval_seconds=min_interval_seconds, timeout_seconds=timeout_seconds,
    )
    if not isinstance(access_token, str) or not access_token.strip():
        raise ReconcileBatchError("authentication", "token_required")
    if not callable(observation_recorder):
        raise ReconcileBatchError("arguments", "observation_recorder_required")
    try:
        progress = read_reconcile_progress(database_path=database_path, endpoint=origin)
    except ExistenceObservationError as error:
        raise ReconcileBatchError("observation", error.code) from None
    except Exception:
        raise ReconcileBatchError("observation", "inventory_unavailable") from None
    if progress.never_observed_groups == 0:
        return ReconcileSessionResult("no_candidates")

    started = monotonic()
    previous_start: float | None = None
    processed = exists = absent = indeterminate = 0

    def elapsed() -> float:
        return max(0.0, monotonic() - started)

    for _ in range(max_items):
        try:
            now = monotonic()
            wait = 0.0
            if previous_start is not None:
                # Adaptive spacing: slow lookups already consumed part or all
                # of the interval; only sleep for the remainder.
                wait = max(0.0, min_interval_seconds - (now - previous_start))
            remaining_budget = max_runtime_seconds - (now - started)
            if remaining_budget < wait + 2 * float(timeout_seconds):
                state = "limit_reached" if processed else "runtime_budget_insufficient"
                return ReconcileSessionResult(
                    state, processed, exists, absent, indeterminate,
                    "runtime_budget_insufficient" if not processed else None, elapsed(),
                )
            if wait > 0:
                sleep(wait)
                now = monotonic()
                # Recheck after actual sleep before starting any local or remote probe.
                remaining_budget = max_runtime_seconds - (now - started)
                if remaining_budget < 2 * float(timeout_seconds):
                    return ReconcileSessionResult(
                        "limit_reached", processed, exists, absent, indeterminate,
                        elapsed_seconds=elapsed(),
                    )
            previous_start = now
            result = probe(
                endpoint=origin, access_token=access_token, database_path=database_path,
                session=session, identity_resolver=identity_resolver,
                max_items=1, max_local_bytes=PREFIX_LIMIT, timeout_seconds=timeout_seconds,
                candidate_position=1, observation_recorder=observation_recorder,
                next_unobserved=True,
            )
        except KeyboardInterrupt:
            return ReconcileSessionResult(
                "interrupted", processed, exists, absent, indeterminate,
                "interrupted", elapsed(),
            )
        except FireshareProbeError as error:
            if error.error_code == "no_unobserved_video_candidate":
                return ReconcileSessionResult(
                    "complete", processed, exists, absent, indeterminate,
                    elapsed_seconds=elapsed(),
                )
            return ReconcileSessionResult(
                "stopped", processed, exists, absent, indeterminate,
                error.error_code, elapsed(),
            )
        except Exception:
            return ReconcileSessionResult(
                "stopped", processed, exists, absent, indeterminate,
                "session_probe_failed", elapsed(),
            )
        if result.observation_recorded is not True:
            if result.observation_recorded is False:
                code = result.observation_error_code or "observation_not_recorded"
            else:
                code = result.error_code or "observation_not_recorded"
            return ReconcileSessionResult(
                "stopped", processed, exists, absent, indeterminate,
                code, elapsed(),
            )
        processed += 1
        if result.outcome == "remote_exists_candidate":
            exists += 1
        elif result.outcome == "reported_absent_at_check_time":
            absent += 1
        elif result.outcome == "indeterminate":
            indeterminate += 1
            return ReconcileSessionResult(
                "stopped", processed, exists, absent, indeterminate,
                result.error_code or "indeterminate", elapsed(),
            )
        else:
            return ReconcileSessionResult(
                "stopped", processed, exists, absent, indeterminate,
                "unexpected_outcome", elapsed(),
            )
    return ReconcileSessionResult(
        "limit_reached", processed, exists, absent, indeterminate,
        elapsed_seconds=elapsed(),
    )
