"""Offline tests for conservative Fireshare upload-intent readback."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import requests

from cli.core.fireshare_reconcile import (
    DetailsState, FireshareDetailsReader, reconcile_upload_operation,
)
from cli.core.fireshare_remote import FireshareMediaKind
from cli.core.inventory import ImportPolicy, scan_source, verify_content

ORIGIN = "https://fireshare.example.test"
FID = "a" * 32


class Response:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.body = body
    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


class Session:
    def __init__(self, response):
        self.response = response
        self.calls = []
    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.response
    def post(self, *args, **kwargs):
        raise AssertionError("reconciliation must never POST")
    def put(self, *args, **kwargs):
        raise AssertionError("reconciliation must never PUT")
    def delete(self, *args, **kwargs):
        raise AssertionError("reconciliation must never DELETE")


class FireshareReconcileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "inventory.sqlite3"
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "sample.mp4").write_bytes(b"synthetic bytes")
        scan_source(self.source, volume_id="test-volume", policy=ImportPolicy.HISTORIC, database_path=self.db_path)
        verify_content("test-volume", "sample.mp4", database_path=self.db_path)
        with closing(sqlite3.connect(self.db_path)) as db:
            row = db.execute("SELECT content_sha256,size FROM occurrences WHERE relative_path='sample.mp4'").fetchone()
            db.execute(
                "INSERT INTO fireshare_upload_operations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("op-test", ORIGIN, "test-volume", "sample.mp4", row[0], "video", FID, row[1],
                 json.dumps({"title": "synthetic"}), "accepted_not_indexed", 2, 1, "created", "updated"),
            )
            db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def reconcile(self, response, *, kind=FireshareMediaKind.VIDEO):
        session = Session(response)
        reader = FireshareDetailsReader(ORIGIN, session=session)
        result = reconcile_upload_operation(database_path=self.db_path, operation_id="op-test", reader=reader)
        return result, session

    def observation(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            return db.execute("SELECT * FROM fireshare_reconciliation_observations WHERE operation_id='op-test'").fetchone()

    def test_video_private_indexed_candidate_persists_and_repeat_is_idempotent(self):
        body = {"video_id": FID, "available": True, "info": {"private": True, "title": "not persisted"}}
        first, session = self.reconcile(Response(200, body))
        self.assertEqual(first.details.state, DetailsState.PRIVATE_VERIFIED_CANDIDATE)
        self.assertTrue(first.observation_saved)
        self.assertEqual(session.calls[0][0], "GET")
        self.assertTrue(session.calls[0][2]["verify"])
        self.assertFalse(session.calls[0][2]["allow_redirects"])
        indexed_at = self.observation()[8]
        self.reconcile(Response(200, body))
        self.assertEqual(self.observation()[8], indexed_at)
        private_at = self.observation()[9]
        self.assertIsNotNone(private_at)
        self.assertNotIn("title", repr(self.observation()))
        self.reconcile(Response(404, {}))
        self.assertEqual(self.observation()[8], indexed_at)
        self.assertEqual(self.observation()[9], private_at)
        self.assertEqual(self.observation()[1], "indeterminate")
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute("SELECT state FROM fireshare_upload_operations WHERE operation_id='op-test'").fetchone()[0], "accepted_not_indexed")

    def test_public_asset_is_indexed_candidate_not_private_verified(self):
        result, _ = self.reconcile(Response(200, {"video_id": FID, "available": True, "info": {"private": False}}))
        self.assertEqual(result.details.state, DetailsState.INDEXED_CANDIDATE)
        self.assertIsNone(self.observation()[9])

    def test_image_details_uses_image_route_and_private_candidate(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute("UPDATE fireshare_upload_operations SET media_kind='image' WHERE operation_id='op-test'")
            db.commit()
        session = Session(Response(200, {"image_id": FID, "available": True, "info": {"private": True}}))
        reader = FireshareDetailsReader(ORIGIN, session=session)
        result = reconcile_upload_operation(database_path=self.db_path, operation_id="op-test", reader=reader)
        self.assertEqual(result.details.state, DetailsState.PRIVATE_VERIFIED_CANDIDATE)
        self.assertIn("/api/image/details/", session.calls[0][1])

    def test_404_auth_server_timeout_malformed_and_mismatch_are_indeterminate(self):
        responses = [
            Response(404, {}), Response(401, {}), Response(403, {}), Response(500, {}),
            Response(200, ValueError("bad json")), Response(200, {"video_id": FID, "available": "yes", "info": {}}),
            Response(200, {"video_id": "b" * 32, "available": True, "info": {"private": True}}),
        ]
        for response in responses:
            with self.subTest(response=response.status_code):
                result, _ = self.reconcile(response)
                self.assertEqual(result.details.state, DetailsState.INDETERMINATE)
                self.assertIsNone(self.observation()[8])

        class TimeoutSession(Session):
            def get(self, *args, **kwargs):
                raise requests.Timeout()
        reader = FireshareDetailsReader(ORIGIN, session=TimeoutSession(None))
        result = reconcile_upload_operation(database_path=self.db_path, operation_id="op-test", reader=reader)
        self.assertEqual(result.details.error_code, "timeout")
        self.assertIsNone(self.observation()[8])

    def test_uncertain_upload_can_be_observed_but_not_resubmitted_or_finalized(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute("UPDATE fireshare_upload_operations SET state='pending_reconciliation' WHERE operation_id='op-test'")
            db.commit()
        result, session = self.reconcile(Response(200, {"video_id": FID, "available": True, "info": {"private": True}}))
        self.assertEqual(result.details.state, DetailsState.PRIVATE_VERIFIED_CANDIDATE)
        self.assertEqual([call[0] for call in session.calls], ["GET"])
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute("SELECT state FROM fireshare_upload_operations WHERE operation_id='op-test'").fetchone()[0], "pending_reconciliation")
            self.assertEqual(db.execute("SELECT last_state FROM fireshare_reconciliation_observations").fetchone()[0], "private_verified_candidate")

    def test_v4_database_migrates_without_losing_upload_operation(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute("DROP TABLE fireshare_reconciliation_observations")
            db.execute("PRAGMA user_version=4")
            db.commit()
        result, _ = self.reconcile(Response(404, {}))
        self.assertEqual(result.details.state, DetailsState.INDETERMINATE)
        with closing(sqlite3.connect(self.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT operation_id FROM fireshare_upload_operations").fetchone()[0], "op-test")

    def test_missing_or_unrelated_operation_fails_without_remote_call(self):
        session = Session(Response(200, {}))
        reader = FireshareDetailsReader(ORIGIN, session=session)
        with self.assertRaises(ValueError):
            reconcile_upload_operation(database_path=self.db_path, operation_id="missing", reader=reader)
        self.assertEqual(session.calls, [])

    def test_reader_rejects_endpoint_mismatch(self):
        reader = FireshareDetailsReader("https://other.example.test", session=Session(Response()))
        with self.assertRaises(ValueError):
            reconcile_upload_operation(database_path=self.db_path, operation_id="op-test", reader=reader)


if __name__ == "__main__":
    unittest.main()
