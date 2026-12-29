"""Offline contract tests for the read-only Fireshare adapter."""
from __future__ import annotations

import unittest
from collections import deque

import requests

from cli.core.fireshare_remote import (
    CapabilityState,
    FireshareMediaKind,
    FireshareRemoteAdapter,
    PrivacyState,
    RemoteCheckState,
)


class FakeResponse:
    def __init__(self, status_code, body=None, json_error=None):
        self.status_code = status_code
        self.body = body
        self.json_error = json_error

    def json(self):
        if self.json_error:
            raise self.json_error
        return self.body


class FakeSession:
    def __init__(self, *responses):
        self.responses = deque(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.popleft()
        if isinstance(response, BaseException):
            raise response
        return response


def capabilities_body(images_enabled=True):
    return {
        "username": "must-not-be-returned",
        "default_folder": "uploads",
        "images_enabled": images_enabled,
        "supported_video_types": ["mp4", "mov"],
        "supported_image_types": ["png", "jpg"],
    }


def adapter(session, token="synthetic-token-for-test"):
    return FireshareRemoteAdapter(
        "https://fireshare.invalid", token, session=session, timeout=3
    )


class TestR1FireshareRemote(unittest.TestCase):
    digest = "a" * 32

    def test_capabilities_parse_without_returning_identity_and_keep_privacy_unverified(self):
        session = FakeSession(FakeResponse(200, capabilities_body()))
        result = adapter(session).capabilities()

        self.assertEqual(result.state, CapabilityState.AVAILABLE)
        self.assertTrue(result.images_enabled)
        self.assertEqual(result.supported_video_types, ("mov", "mp4"))
        self.assertEqual(result.supported_image_types, ("jpg", "png"))
        self.assertEqual(result.privacy, PrivacyState.UNVERIFIED)
        self.assertFalse(hasattr(result, "username"))
        headers = session.calls[0][1]["headers"]
        self.assertEqual(headers, {"Authorization": "Bearer synthetic-token-for-test"})
        self.assertNotIn("synthetic-token-for-test", session.calls[0][0])

    def test_images_disabled_is_explicit_and_prevents_image_exists_request(self):
        session = FakeSession(FakeResponse(200, capabilities_body(images_enabled=False)))
        client = adapter(session)
        caps = client.capabilities()
        result = client.lookup(FireshareMediaKind.IMAGE, self.digest, capabilities=caps)

        self.assertEqual(caps.state, CapabilityState.IMAGES_DISABLED)
        self.assertEqual(result.state, RemoteCheckState.IMAGES_DISABLED)
        self.assertEqual(len(session.calls), 1)

    def test_video_positive_is_candidate_not_exact_content_match(self):
        session = FakeSession(FakeResponse(200, {"exists": True, "sha256": "different-full-file-hash"}))
        result = adapter(session).lookup(FireshareMediaKind.VIDEO, self.digest)

        self.assertEqual(result.state, RemoteCheckState.EXISTS)
        self.assertEqual(result.identity_basis, "xxh3_128_first_16_mib_only")
        self.assertFalse(result.exact_content_verified)
        url, kwargs = session.calls[0]
        self.assertTrue(url.endswith("/api/upload/token/exists"))
        self.assertEqual(kwargs["params"], {"video_id": self.digest})

    def test_image_positive_uses_image_id_only_after_enabled_capability(self):
        session = FakeSession(
            FakeResponse(200, capabilities_body()),
            FakeResponse(200, {"exists": True}),
        )
        client = adapter(session)
        caps = client.capabilities()
        result = client.lookup(FireshareMediaKind.IMAGE, self.digest, capabilities=caps)

        self.assertEqual(result.state, RemoteCheckState.EXISTS)
        self.assertEqual(session.calls[1][1]["params"], {"image_id": self.digest})

    def test_image_lookup_requires_successful_capability_probe(self):
        session = FakeSession()
        result = adapter(session).lookup(FireshareMediaKind.IMAGE, self.digest)
        self.assertEqual(result.state, RemoteCheckState.INDETERMINATE)
        self.assertEqual(result.error_code, "image_capability_unverified")
        self.assertEqual(session.calls, [])

    def test_explicit_absence_is_only_reported_for_valid_200_boolean(self):
        session = FakeSession(FakeResponse(200, {"exists": False}))
        result = adapter(session).lookup(FireshareMediaKind.VIDEO, self.digest)
        self.assertEqual(result.state, RemoteCheckState.ABSENT)
        self.assertEqual(result.http_status, 200)

    def test_auth_server_timeout_and_bad_payload_are_indeterminate(self):
        cases = (
            (FakeResponse(401, {}), "auth_or_permission_denied"),
            (FakeResponse(403, {}), "auth_or_permission_denied"),
            (FakeResponse(503, {}), "server_error"),
            (FakeResponse(404, {}), "unexpected_http_status"),
            (requests.Timeout("Bearer must-not-leak"), "timeout"),
            (FakeResponse(200, {"exists": "false"}), "invalid_schema"),
            (FakeResponse(200, json_error=ValueError("bad JSON")), "invalid_json"),
        )
        for response, error_code in cases:
            with self.subTest(error_code=error_code):
                result = adapter(FakeSession(response)).lookup(
                    FireshareMediaKind.VIDEO, self.digest
                )
                self.assertEqual(result.state, RemoteCheckState.INDETERMINATE)
                self.assertEqual(result.error_code, error_code)
                self.assertNotIn("must-not-leak", repr(result))

    def test_invalid_digest_fails_before_http(self):
        session = FakeSession()
        with self.assertRaises(ValueError):
            adapter(session).lookup(FireshareMediaKind.IMAGE, "not-a-digest")
        self.assertEqual(session.calls, [])

    def test_bad_capability_schema_does_not_infer_images_enabled(self):
        session = FakeSession(FakeResponse(200, {"images_enabled": True}))
        result = adapter(session).capabilities()
        self.assertEqual(result.state, CapabilityState.INDETERMINATE)
        self.assertIsNone(result.images_enabled)
        self.assertEqual(result.error_code, "invalid_schema")


if __name__ == "__main__":
    unittest.main()
