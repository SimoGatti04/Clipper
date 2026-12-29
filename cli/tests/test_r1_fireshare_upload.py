"""Offline tests for durable, privacy-gated Fireshare upload operations."""
import hashlib
from contextlib import closing
import sqlite3
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

import requests
import xxhash

from cli.core.fireshare_remote import FireshareMediaKind, FireshareRemoteAdapter
from cli.core import fireshare_upload as upload_module
from cli.core.fireshare_upload import (
    PREFIX_LIMIT, PrivateDefaultProof, UploadState, _hashes, upload_pending_occurrence,
)
from cli.core.inventory import ImportPolicy, read_local_plan, scan_source
from cli.core.volume_identity import VolumeIdentity, VolumeIdentityError

ORIGIN = "https://fireshare.invalid"
TOKEN = "fixture-only-token"
PROOF = PrivateDefaultProof(ORIGIN, "effective_instance_config_readback", "fixture contract", True)

class Response:
    def __init__(self, status, body=None):
        self.status_code, self.body = status, body
    def json(self):
        return self.body

class Session:
    def __init__(self, *, exists=False, post_status=201, post_error=None):
        self.gets = deque([Response(200, {"default_folder":"default", "images_enabled":True,
            "supported_video_types":["mp4"], "supported_image_types":["png"]}),
            Response(200, {"exists":exists})])
        self.post_status, self.post_error = post_status, post_error
        self.posts = []
        self.post_hook = None
    def get(self, url, **kwargs):
        return self.gets.popleft()
    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if self.post_hook:
            self.post_hook()
        if self.post_error:
            raise self.post_error
        return Response(self.post_status)

class FireshareUploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = self.base / "source"
        self.source.mkdir()
        self.db = self.base / "db.sqlite"
        self.file = self.source / "sample.mp4"
        self.payload = b"synthetic-video\x00" * 100
        self.file.write_bytes(self.payload)
        scan_source(self.source, volume_id="fixture-volume", policy=ImportPolicy.HISTORIC,
                    database_path=self.db, identity_resolver=self.resolve_identity)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def resolve_identity(root):
        root = Path(root).resolve()
        return VolumeIdentity("fixture-provider", f"test-volume:{root.name}", str(root))

    def invoke(self, session, proof=PROOF, identity_resolver=None):
        adapter = FireshareRemoteAdapter(ORIGIN, TOKEN, session=session)
        return upload_pending_occurrence(volume_id="fixture-volume", relative_path="sample.mp4",
            media_kind=FireshareMediaKind.VIDEO, endpoint=ORIGIN, access_token=TOKEN,
            adapter=adapter, session=session, private_default_proof=proof, database_path=self.db,
            _identity_resolver=identity_resolver or self.resolve_identity)

    def assert_prepost_marker(self):
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT state FROM fireshare_upload_operations").fetchone()[0],
                             "pending_reconciliation")

    def test_schema_v3_remains_readable_and_migrates_on_write(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA user_version=3")
        self.assertEqual(len(read_local_plan(database_path=self.db)), 1)
        fake = Session()
        fake.post_hook = self.assert_prepost_marker
        result = self.invoke(fake)
        self.assertEqual(result.state, UploadState.ACCEPTED_NOT_INDEXED)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)

    def test_201_is_accepted_not_indexed_and_restart_never_posts_again(self):
        original = self.file.read_bytes()
        fake = Session()
        result = self.invoke(fake)
        self.assertEqual(result.state, UploadState.ACCEPTED_NOT_INDEXED)
        self.assertEqual(result.http_status, 201)
        self.assertEqual(len(fake.posts), 1)
        self.assertEqual(result.fireshare_id, xxhash.xxh3_128(self.payload).hexdigest())
        self.assertNotEqual(result.fireshare_id, hashlib.sha256(self.payload).hexdigest())
        with closing(sqlite3.connect(self.db)) as db:
            saved = db.execute("SELECT request_json FROM fireshare_upload_operations").fetchone()[0]
            self.assertNotIn(TOKEN, saved)
        restarted = Session()
        again = self.invoke(restarted)
        self.assertEqual(again.state, UploadState.ACCEPTED_NOT_INDEXED)
        self.assertEqual(len(restarted.posts), 0)
        self.assertEqual(self.file.read_bytes(), original)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)

    def test_image_uses_capability_and_token_api(self):
        image = self.source / "shot.png"
        image.write_bytes(b"synthetic-png")
        scan_source(self.source, volume_id="fixture-volume", database_path=self.db, identity_resolver=self.resolve_identity)
        fake = Session()
        adapter = FireshareRemoteAdapter(ORIGIN, TOKEN, session=fake)
        result = upload_pending_occurrence(volume_id="fixture-volume", relative_path="shot.png",
            media_kind=FireshareMediaKind.IMAGE, endpoint=ORIGIN, access_token=TOKEN,
            adapter=adapter, session=fake, private_default_proof=PROOF, database_path=self.db, _identity_resolver=self.resolve_identity)
        self.assertEqual(result.state, UploadState.ACCEPTED_NOT_INDEXED)
        self.assertTrue(fake.posts[0][0].endswith("/api/upload/token/chunked"))

    def test_duplicate_and_privacy_gate_never_post(self):
        duplicate = Session(exists=True)
        self.assertEqual(self.invoke(duplicate).state, UploadState.DUPLICATE_CANDIDATE)
        self.assertEqual(duplicate.posts, [])
        blocked = Session()
        self.assertEqual(self.invoke(blocked, proof=None).state, UploadState.PRIVACY_UNVERIFIED)
        self.assertEqual(blocked.posts, [])

    def test_post_marker_persistence_failure_prevents_http_post(self):
        real_connect = upload_module._connect
        class FailMarkerConnection:
            def __init__(self, inner):
                self.inner = inner
            def execute(self, sql, *args):
                if "SET state='pending_reconciliation'" in sql:
                    raise sqlite3.OperationalError("fixture marker failure")
                return self.inner.execute(sql, *args)
            def __getattr__(self, name):
                return getattr(self.inner, name)
        fake = Session()
        with patch.object(upload_module, "_connect", side_effect=lambda path: FailMarkerConnection(real_connect(path))):
            result = self.invoke(fake)
        self.assertEqual(result.state, UploadState.PENDING_RECONCILIATION)
        self.assertEqual(fake.posts, [])
        with closing(sqlite3.connect(self.db)) as db:
            state = db.execute("SELECT state FROM fireshare_upload_operations").fetchone()[0]
        self.assertEqual(state, "intent")

    def test_timeout_after_post_persists_pending_and_never_resends(self):
        uncertain = Session(post_error=requests.Timeout())
        result = self.invoke(uncertain)
        self.assertEqual(result.state, UploadState.PENDING_RECONCILIATION)
        self.assertEqual(len(uncertain.posts), 1)
        restart = Session()
        again = self.invoke(restart)
        self.assertEqual(again.state, UploadState.PENDING_RECONCILIATION)
        self.assertEqual(restart.posts, [])

    def test_auth_outage_images_disabled_and_adapter_mismatch_do_not_post(self):
        for status in (401, 403, 500):
            class Outage(Session):
                def __init__(self):
                    super().__init__()
                    self.gets[0] = Response(status)
            fake = Outage()
            self.assertEqual(self.invoke(fake).state, UploadState.INDETERMINATE)
            self.assertEqual(fake.posts, [])

        class ImagesOff(Session):
            def __init__(self):
                super().__init__()
                self.gets[0] = Response(200, {"default_folder":"default", "images_enabled":False,
                    "supported_video_types":["mp4"], "supported_image_types":[]})
        off = ImagesOff()
        adapter = FireshareRemoteAdapter(ORIGIN, TOKEN, session=off)
        result = upload_pending_occurrence(volume_id="fixture-volume", relative_path="sample.mp4",
            media_kind=FireshareMediaKind.IMAGE, endpoint=ORIGIN, access_token=TOKEN,
            adapter=adapter, session=off, private_default_proof=PROOF, database_path=self.db, _identity_resolver=self.resolve_identity)
        self.assertEqual(result.state, UploadState.INDETERMINATE)
        self.assertEqual(off.posts, [])

        wrong_auth = Session()
        adapter = FireshareRemoteAdapter(ORIGIN, "different-fixture-token", session=wrong_auth)
        result = upload_pending_occurrence(volume_id="fixture-volume", relative_path="sample.mp4",
            media_kind=FireshareMediaKind.VIDEO, endpoint=ORIGIN, access_token=TOKEN,
            adapter=adapter, session=wrong_auth, private_default_proof=PROOF, database_path=self.db, _identity_resolver=self.resolve_identity)
        self.assertEqual(result.error_code, "adapter_auth_context_mismatch")
        self.assertEqual(len(wrong_auth.gets), 2)  # mismatch rejected before remote requests
        self.assertEqual(wrong_auth.posts, [])

    def test_intermediate_202_then_final_201_and_bad_status(self):
        big = self.source / "large.mp4"
        big.write_bytes(b"a" * (8 * 1024 * 1024 + 1))
        scan_source(self.source, volume_id="fixture-volume", database_path=self.db, identity_resolver=self.resolve_identity)
        class TwoChunk(Session):
            def __init__(self):
                super().__init__()
                self.statuses = deque([202, 201])
            def post(self, url, **kwargs):
                self.posts.append((url, kwargs))
                return Response(self.statuses.popleft())
        fake = TwoChunk()
        adapter = FireshareRemoteAdapter(ORIGIN, TOKEN, session=fake)
        result = upload_pending_occurrence(volume_id="fixture-volume", relative_path="large.mp4",
            media_kind=FireshareMediaKind.VIDEO, endpoint=ORIGIN, access_token=TOKEN,
            adapter=adapter, session=fake, private_default_proof=PROOF, database_path=self.db, _identity_resolver=self.resolve_identity)
        self.assertEqual(result.state, UploadState.ACCEPTED_NOT_INDEXED)
        self.assertEqual([r[1]["data"]["chunkPart"] for r in fake.posts], ["1", "2"])
        bad = Session(post_status=202)
        self.assertEqual(self.invoke(bad).state, UploadState.PENDING_RECONCILIATION)
        self.assertEqual(len(bad.posts), 1)

    def test_baseline_is_not_upload_eligible(self):
        baseline = self.base / "baseline"
        baseline.mkdir()
        (baseline / "x.mp4").write_bytes(self.payload)
        baseline_db = self.base / "baseline.sqlite"
        scan_source(baseline, volume_id="baseline-volume", policy=ImportPolicy.BASELINE,
                    database_path=baseline_db, identity_resolver=self.resolve_identity)
        fake = Session()
        adapter = FireshareRemoteAdapter(ORIGIN, TOKEN, session=fake)
        result = upload_pending_occurrence(volume_id="baseline-volume", relative_path="x.mp4",
            media_kind=FireshareMediaKind.VIDEO, endpoint=ORIGIN, access_token=TOKEN,
            adapter=adapter, session=fake, private_default_proof=PROOF, database_path=baseline_db,
            _identity_resolver=self.resolve_identity)
        self.assertEqual(result.state, UploadState.INDETERMINATE)
        self.assertEqual(fake.posts, [])

    def test_remote_identity_uses_only_first_16_mib_not_full_file_sha256(self):
        first = self.base / "prefix-a.mp4"
        second = self.base / "prefix-b.mp4"
        prefix = b"p" * PREFIX_LIMIT
        first.write_bytes(prefix + b"a")
        second.write_bytes(prefix + b"b")
        with first.open("rb") as stream:
            sha_a, remote_a, size_a, _ = _hashes(stream)
        with second.open("rb") as stream:
            sha_b, remote_b, size_b, _ = _hashes(stream)
        self.assertEqual(remote_a, remote_b)
        self.assertNotEqual(sha_a, sha_b)
        self.assertEqual((size_a, size_b), (PREFIX_LIMIT + 1, PREFIX_LIMIT + 1))

    def test_volume_identity_failure_or_change_never_posts(self):
        wrong = lambda root: VolumeIdentity("fixture-provider", "different-volume", str(root))
        failed = self.invoke(Session(), identity_resolver=wrong)
        self.assertEqual(failed.error_code, "source_identity_unverified")

        def disappears(_root):
            raise VolumeIdentityError("fixture cannot establish UUID")
        unavailable = self.invoke(Session(), identity_resolver=disappears)
        self.assertEqual(unavailable.error_code, "source_identity_unverified")

        count = 0
        def swaps_after_verified_read(root):
            nonlocal count
            count += 1
            return self.resolve_identity(root) if count < 5 else wrong(root)
        fake = Session()
        changed = self.invoke(fake, identity_resolver=swaps_after_verified_read)
        self.assertEqual(changed.error_code, "source_identity_changed")
        self.assertEqual(fake.posts, [])

        count = 0
        def swaps_before_post(root):
            nonlocal count
            count += 1
            return self.resolve_identity(root) if count < 6 else wrong(root)
        fake = Session()
        changed = self.invoke(fake, identity_resolver=swaps_before_post)
        self.assertEqual(changed.error_code, "source_identity_changed_before_chunk")
        self.assertEqual(fake.posts, [])

if __name__ == "__main__":
    unittest.main()
