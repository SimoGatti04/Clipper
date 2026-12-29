"""Offline tests for persistent volume identity and safe reattachment."""
import plistlib
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from cli import clipper
from cli.core.volume_identity import VolumeIdentity, VolumeIdentityError, resolve_volume_identity


class TestVolumeIdentityProvider(unittest.TestCase):
    def _runner(self, mount: Path, plist_mount: Path | None = None, uuid_value: str | None = "7E57A11E-1111-4222-8333-123456789ABC"):
        reported = mount if plist_mount is None else plist_mount
        document = {"MountPoint": str(reported)}
        if uuid_value is not None:
            document["VolumeUUID"] = uuid_value
        payload = plistlib.dumps(document)
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            if args[:2] == ["/bin/df", "-P"]:
                return subprocess.CompletedProcess(args, 0, f"Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/disk9s1 1 1 1 50% {mount}\n", "")
            return subprocess.CompletedProcess(args, 0, payload, b"")

        return runner, calls

    def test_nested_source_uses_os_mountpoint_for_diskutil_and_persistent_uuid(self):
        with tempfile.TemporaryDirectory() as directory:
            mount = Path(directory)
            root = mount / "nested" / "clips"
            root.mkdir(parents=True)
            runner, calls = self._runner(mount)
            identity = resolve_volume_identity(root, platform_name="darwin", runner=runner)
            self.assertEqual(identity.provider, "macos-volume-uuid")
            self.assertEqual(identity.persistent_id, "7e57a11e-1111-4222-8333-123456789abc")
            self.assertEqual(Path(identity.mount_point), mount.resolve())
            self.assertEqual(calls[0][:3], ["/bin/df", "-P", str(root.resolve())])
            self.assertEqual(calls[1], ["/usr/sbin/diskutil", "info", "-plist", str(mount.resolve())])

    def test_uses_os_mount_result_for_non_descendant_firmlink_style_path(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            mount = base / "mount-record"
            mount.mkdir()
            root = base / "firmlinked" / "clips"
            root.mkdir(parents=True)
            runner, _ = self._runner(mount)
            identity = resolve_volume_identity(root, platform_name="darwin", runner=runner)
            self.assertEqual(Path(identity.mount_point), mount.resolve())

    def test_rejects_spoofed_diskutil_mount_and_missing_uuid(self):
        with tempfile.TemporaryDirectory() as directory:
            mount = Path(directory)
            root = mount / "clips"
            root.mkdir()
            runner, _ = self._runner(mount, plist_mount=Path("/tmp"))
            with self.assertRaises(VolumeIdentityError):
                resolve_volume_identity(root, platform_name="darwin", runner=runner)
            runner, _ = self._runner(mount, uuid_value=None)
            with self.assertRaises(VolumeIdentityError):
                resolve_volume_identity(root, platform_name="darwin", runner=runner)

    def test_fails_closed_when_mount_unavailable_or_platform_unsupported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(VolumeIdentityError):
                resolve_volume_identity(root, platform_name="linux", runner=lambda *_a, **_k: self.fail())
            failed = lambda args, **kwargs: subprocess.CompletedProcess(args, 1, "", "not mounted")
            with self.assertRaises(VolumeIdentityError):
                resolve_volume_identity(root, platform_name="darwin", runner=failed)


class TestR1VolumeRegistration(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "mounted" / "clips"
        self.root.mkdir(parents=True)
        (self.root / "capture.mp4").write_bytes(b"synthetic media only")
        self.database = self.base / "state.sqlite3"
        self.identity = VolumeIdentity("test-provider", "volume-uuid-1", str(self.root.parent))

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, *args, identity=None):
        stdout, stderr = StringIO(), StringIO()
        with patch("cli.clipper.resolve_volume_identity", return_value=identity or self.identity):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = clipper.main(["r1", *args])
        return result, stdout.getvalue(), stderr.getvalue()

    def configure(self, volume_id="external-source-id", identity=None):
        return self.invoke(
            "config", "--root", str(self.root), "--volume-id", volume_id,
            "--policy", "historic", "--database", str(self.database), identity=identity,
        )

    def source_rows(self):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute(
                "SELECT volume_id, root_path, device_id, policy, identity_provider, persistent_volume_id "
                "FROM sources ORDER BY volume_id"
            ).fetchall()

    def occurrence_rows(self):
        with closing(sqlite3.connect(self.database)) as connection:
            return connection.execute(
                "SELECT volume_id, relative_path, disposition, size, mtime_ns "
                "FROM occurrences ORDER BY volume_id, relative_path"
            ).fetchall()

    def test_config_without_supported_uuid_fails_before_database_creation(self):
        stdout, stderr = StringIO(), StringIO()
        with patch("cli.clipper.resolve_volume_identity", side_effect=VolumeIdentityError(
            "filesystem does not expose a supported persistent volume UUID"
        )):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = clipper.main([
                    "r1", "config", "--root", str(self.root), "--volume-id", "source-id",
                    "--policy", "historic", "--database", str(self.database),
                ])
        self.assertNotEqual(result, 0)
        self.assertIn("persistent volume UUID", stderr.getvalue())
        self.assertFalse(self.database.exists())

    def test_initial_registration_and_same_volume_reattach_survive_device_change(self):
        result, _, error = self.configure()
        self.assertEqual(result, 0, error)
        first = self.source_rows()
        self.assertEqual(first[0][-1], "volume-uuid-1")

        # Simulate the OS reporting a different device number after remount.
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("UPDATE sources SET device_id = device_id + 100000")
            connection.commit()
        result, _, error = self.configure()
        self.assertEqual(result, 0, error)
        second = self.source_rows()
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0][0], "external-source-id")
        self.assertEqual(second[0][-1], "volume-uuid-1")
        self.assertEqual(second[0][2], self.root.stat().st_dev)

    def test_different_volume_at_same_mountpoint_fails_without_inventory_change(self):
        self.assertEqual(self.configure()[0], 0)
        before = self.source_rows()
        occurrences_before = self.occurrence_rows()
        different = VolumeIdentity("test-provider", "volume-uuid-2", str(self.root.parent))
        result, _, error = self.configure(identity=different)
        self.assertNotEqual(result, 0)
        self.assertIn("different persistent volume", error)
        self.assertEqual(self.source_rows(), before)
        self.assertEqual(self.occurrence_rows(), occurrences_before)

    def test_one_physical_volume_cannot_be_registered_twice(self):
        self.assertEqual(self.configure()[0], 0)
        result, _, error = self.invoke(
            "config", "--root", str(self.root), "--volume-id", "accidental-second-id",
            "--policy", "historic", "--database", str(self.database),
        )
        self.assertNotEqual(result, 0)
        self.assertIn("already registered", error)
        self.assertEqual(len(self.source_rows()), 1)

    def test_missing_mount_keeps_existing_inventory_and_does_not_delete_records(self):
        self.assertEqual(self.configure()[0], 0)
        before = self.source_rows()
        occurrences_before = self.occurrence_rows()
        hidden_root = self.root.with_name("temporarily-unmounted")
        self.root.rename(hidden_root)
        try:
            result, _, error = self.invoke(
                "config", "--root", str(self.root), "--volume-id", "external-source-id",
                "--policy", "historic", "--database", str(self.database),
            )
            self.assertNotEqual(result, 0)
            self.assertTrue(error)
            self.assertEqual(self.source_rows(), before)
            self.assertEqual(self.occurrence_rows(), occurrences_before)
        finally:
            hidden_root.rename(self.root)

    def test_same_volume_reattaches_at_a_new_mount_path(self):
        self.assertEqual(self.configure()[0], 0)
        moved_root = self.base / "remounted" / "clips"
        moved_root.parent.mkdir()
        self.root.rename(moved_root)
        self.root = moved_root
        self.identity = VolumeIdentity("test-provider", "volume-uuid-1", str(moved_root.parent))
        result, _, error = self.configure()
        self.assertEqual(result, 0, error)
        self.assertEqual(len(self.source_rows()), 1)
        self.assertEqual(self.source_rows()[0][1], str(moved_root.resolve()))

    def test_run_rejects_replacement_volume_without_changing_inventory(self):
        self.assertEqual(self.configure()[0], 0)
        before = self.source_rows()
        occurrences_before = self.occurrence_rows()
        different = VolumeIdentity("test-provider", "volume-uuid-2", str(self.root.parent))
        stdout, stderr = StringIO(), StringIO()
        with patch("cli.core.coordinator.resolve_volume_identity", return_value=different):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                result = clipper.main([
                    "r1", "run", "--volume-id", "external-source-id", "--local-only",
                    "--database", str(self.database),
                ])
        self.assertNotEqual(result, 0)
        self.assertIn("different persistent volume", stderr.getvalue())
        self.assertEqual(self.source_rows(), before)

    def test_v5_schema_migration_preserves_source_and_fails_closed_on_unknown_identity(self):
        self.assertEqual(self.configure()[0], 0)
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("DROP INDEX sources_persistent_identity")
            connection.execute("ALTER TABLE sources DROP COLUMN persistent_volume_id")
            connection.execute("ALTER TABLE sources DROP COLUMN identity_provider")
            connection.execute("PRAGMA user_version = 5")
            connection.commit()
        with closing(sqlite3.connect(self.database)) as connection:
            before = connection.execute(
                "SELECT volume_id, root_path, device_id, policy FROM sources"
            ).fetchall()
        status, _, status_error = self.invoke("status", "--database", str(self.database))
        self.assertEqual(status, 0, status_error)
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 5)
        result, _, error = self.configure()
        self.assertNotEqual(result, 0)
        self.assertIn("predates persistent volume identity", error)
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(connection.execute("SELECT count(*) FROM occurrences").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT count(*) FROM contents").fetchone()[0], 0)
        after = self.source_rows()
        self.assertEqual(before[0], after[0][:4])
        self.assertIsNone(after[0][4])
        self.assertIsNone(after[0][5])


class TestDeclaredVolumesMountGuard(unittest.TestCase):
    def test_accepts_declared_mount_for_nested_path_with_spaces(self):
        from cli.core.volume_identity import _require_expected_mount

        _require_expected_mount(
            Path("/Volumes/Mock Capture SSD/clips/nested"),
            Path("/Volumes/Mock Capture SSD"),
        )

    def test_rejects_host_placeholder_and_discordant_mount_before_diskutil(self):
        from cli.core.volume_identity import _mount_point_for_path

        for mount_kind in ("host-placeholder", "data-volume", "other-volume"):
            with self.subTest(mount_kind=mount_kind), tempfile.TemporaryDirectory() as directory:
                actual_root = Path(directory)
                calls = []

                def runner(args, **kwargs):
                    calls.append(args)
                    if args[:2] == ["/bin/df", "-P"]:
                        mount = {
                            "host-placeholder": actual_root,
                            "data-volume": Path("/System/Volumes/Data"),
                            "other-volume": Path("/Volumes/Spoofed SSD"),
                        }[mount_kind]
                        return subprocess.CompletedProcess(
                            args, 0,
                            f"Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                            f"/dev/mock 1 1 1 50% {mount}\n", ""
                        )
                    return subprocess.CompletedProcess(args, 1, b"", b"")

                with self.assertRaisesRegex(ValueError, "declared volume mount"):
                    _mount_point_for_path(
                        actual_root, runner,
                        declared_path=Path("/Volumes/Expected SSD/clips"),
                    )
                self.assertEqual(len(calls), 1, "diskutil must not run for a mismatched mount")

    def test_non_volumes_host_paths_keep_existing_behavior(self):
        from cli.core.volume_identity import _require_expected_mount

        _require_expected_mount(Path("/tmp/clipper-fixture"), Path("/"))
