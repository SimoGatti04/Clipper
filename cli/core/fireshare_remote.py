"""Read-only Fireshare token-API probes for future reconciliation.

A Fireshare xxh3_128 ID covers only the first 16 MiB. Results therefore identify
remote candidates, never prove byte-for-byte equality or safe re-upload.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any
from urllib.parse import urlsplit

import requests


_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")


class FireshareMediaKind(str, Enum):
    VIDEO = "video"
    IMAGE = "image"


class CapabilityState(str, Enum):
    AVAILABLE = "available"
    IMAGES_DISABLED = "images_disabled"
    INDETERMINATE = "indeterminate"


class RemoteCheckState(str, Enum):
    EXISTS = "remote_exists_candidate"
    ABSENT = "reported_absent_at_check_time"
    IMAGES_DISABLED = "images_disabled"
    INDETERMINATE = "indeterminate"


class PrivacyState(str, Enum):
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class FireshareCapabilities:
    state: CapabilityState
    images_enabled: bool | None = None
    supported_video_types: tuple[str, ...] = ()
    supported_image_types: tuple[str, ...] = ()
    privacy: PrivacyState = PrivacyState.UNVERIFIED
    http_status: int | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class FireshareLookup:
    state: RemoteCheckState
    kind: FireshareMediaKind
    fireshare_id: str
    # The remote key is xxh3_128(first 16 MiB), not a full-file SHA-256.
    identity_basis: str = "xxh3_128_first_16_mib_only"
    exact_content_verified: bool = False
    http_status: int | None = None
    error_code: str | None = None


class FireshareRemoteAdapter:
    """Probe documented token capabilities and existence without media writes.

    `session` is injected so tests can use a fake. The bearer token is sent only
    in the Authorization header; response bodies and exception messages are
    never included in returned diagnostics.
    """

    def __init__(
        self,
        base_url: str,
        access_token: str,
        *,
        session: Any,
        timeout: float = 10.0,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
        ):
            raise ValueError("Fireshare base URL must be a clean HTTPS origin")
        if not isinstance(access_token, str) or not access_token.strip():
            raise ValueError("Fireshare access token is required")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        self._base_url = f"{parsed.scheme}://{parsed.netloc}"
        self._headers = {"Authorization": f"Bearer {access_token}"}
        self._session = session
        self._timeout = timeout

    @property
    def endpoint(self) -> str:
        """Configured HTTPS origin (never includes token material)."""
        return self._base_url

    def uses_access_token(self, token: str) -> bool:
        """Compare auth configuration without returning or logging the token."""
        return self._headers.get("Authorization") == f"Bearer {token}"

    def capabilities(self) -> FireshareCapabilities:
        """Validate the token and report only documented capability fields."""
        try:
            response = self._session.get(
                f"{self._base_url}/api/upload/token",
                headers=self._headers,
                timeout=self._timeout,
                verify=True,
                allow_redirects=False,
            )
        except requests.exceptions.Timeout:
            return FireshareCapabilities(CapabilityState.INDETERMINATE, error_code="timeout")
        except requests.exceptions.RequestException:
            return FireshareCapabilities(CapabilityState.INDETERMINATE, error_code="transport_error")
        except Exception:
            return FireshareCapabilities(CapabilityState.INDETERMINATE, error_code="request_error")

        if response.status_code != 200:
            return FireshareCapabilities(
                CapabilityState.INDETERMINATE,
                http_status=response.status_code,
                error_code=_http_error_code(response.status_code),
            )
        try:
            body = response.json()
        except (ValueError, TypeError):
            return FireshareCapabilities(
                CapabilityState.INDETERMINATE,
                http_status=200,
                error_code="invalid_json",
            )
        if not _valid_capability_body(body):
            return FireshareCapabilities(
                CapabilityState.INDETERMINATE,
                http_status=200,
                error_code="invalid_schema",
            )
        return FireshareCapabilities(
            state=(
                CapabilityState.AVAILABLE
                if body["images_enabled"]
                else CapabilityState.IMAGES_DISABLED
            ),
            images_enabled=body["images_enabled"],
            supported_video_types=tuple(sorted(set(body["supported_video_types"]))),
            supported_image_types=tuple(sorted(set(body["supported_image_types"]))),
            http_status=200,
        )

    def lookup(
        self,
        kind: FireshareMediaKind,
        fireshare_id: str,
        *,
        capabilities: FireshareCapabilities | None = None,
    ) -> FireshareLookup:
        """Check one Fireshare ID; never treat errors as absence.

        Image lookups require an explicit successful capability result so the
        caller cannot mistake a disabled image store for an empty image library.
        """
        if not isinstance(kind, FireshareMediaKind):
            raise ValueError("unsupported Fireshare media kind")
        if not isinstance(fireshare_id, str) or not _ID_RE.fullmatch(fireshare_id):
            raise ValueError("Fireshare ID must be a 32-character hex digest")
        normalized_id = fireshare_id.lower()

        if kind is FireshareMediaKind.IMAGE:
            if capabilities is None:
                return _lookup_result(
                    RemoteCheckState.INDETERMINATE, kind, normalized_id, "image_capability_unverified"
                )
            if (
                capabilities.state is CapabilityState.IMAGES_DISABLED
                and capabilities.images_enabled is False
            ):
                return _lookup_result(RemoteCheckState.IMAGES_DISABLED, kind, normalized_id)
            if (
                capabilities.state is not CapabilityState.AVAILABLE
                or capabilities.images_enabled is not True
            ):
                return _lookup_result(
                    RemoteCheckState.INDETERMINATE, kind, normalized_id, "image_capability_unverified"
                )

        try:
            response = self._session.get(
                f"{self._base_url}/api/upload/token/exists",
                headers=self._headers,
                params={f"{kind.value}_id": normalized_id},
                timeout=self._timeout,
                verify=True,
                allow_redirects=False,
            )
        except requests.exceptions.Timeout:
            return _lookup_result(RemoteCheckState.INDETERMINATE, kind, normalized_id, "timeout")
        except requests.exceptions.RequestException:
            return _lookup_result(RemoteCheckState.INDETERMINATE, kind, normalized_id, "transport_error")
        except Exception:
            return _lookup_result(RemoteCheckState.INDETERMINATE, kind, normalized_id, "request_error")

        if response.status_code != 200:
            return _lookup_result(
                RemoteCheckState.INDETERMINATE,
                kind,
                normalized_id,
                _http_error_code(response.status_code),
                response.status_code,
            )
        try:
            body = response.json()
        except (ValueError, TypeError):
            return _lookup_result(RemoteCheckState.INDETERMINATE, kind, normalized_id, "invalid_json", 200)
        if not isinstance(body, dict) or type(body.get("exists")) is not bool:
            return _lookup_result(RemoteCheckState.INDETERMINATE, kind, normalized_id, "invalid_schema", 200)
        return _lookup_result(
            RemoteCheckState.EXISTS if body["exists"] else RemoteCheckState.ABSENT,
            kind,
            normalized_id,
            http_status=200,
        )


def _valid_capability_body(body: Any) -> bool:
    if not isinstance(body, dict):
        return False
    if not isinstance(body.get("default_folder"), str):
        return False
    if type(body.get("images_enabled")) is not bool:
        return False
    for field in ("supported_video_types", "supported_image_types"):
        values = body.get(field)
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            return False
    return True


def _http_error_code(status: int) -> str:
    if status in (401, 403):
        return "auth_or_permission_denied"
    if status >= 500:
        return "server_error"
    return "unexpected_http_status"


def _lookup_result(
    state: RemoteCheckState,
    kind: FireshareMediaKind,
    fireshare_id: str,
    error_code: str | None = None,
    http_status: int | None = None,
) -> FireshareLookup:
    return FireshareLookup(
        state=state,
        kind=kind,
        fireshare_id=fireshare_id,
        http_status=http_status,
        error_code=error_code,
    )
