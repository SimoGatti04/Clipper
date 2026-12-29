"""Persistent mounted-volume identity for the supported macOS source flow."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .inventory import InventoryError


class VolumeIdentityError(InventoryError):
    """The current filesystem cannot establish a trustworthy volume identity."""


@dataclass(frozen=True)
class VolumeIdentity:
    provider: str
    persistent_id: str
    mount_point: str

    def same_volume(self, other: "VolumeIdentity") -> bool:
        return self.provider == other.provider and self.persistent_id == other.persistent_id


def _expected_volumes_mount(path: Path) -> Path | None:
    """Return the declared /Volumes/<name> mount without resolving symlinks."""
    absolute = Path(os.path.abspath(os.fspath(path)))
    if len(absolute.parts) >= 3 and absolute.parts[:2] == ("/", "Volumes"):
        return Path("/Volumes") / absolute.parts[2]
    return None


def _require_expected_mount(path: Path, mount_point: Path) -> None:
    expected = _expected_volumes_mount(path)
    if expected is not None and os.path.normpath(str(mount_point)) != str(expected):
        raise ValueError("source under /Volumes is not on its declared volume mount")


def _mount_point_for_path(
    source_root: Path,
    runner: Callable[..., subprocess.CompletedProcess],
    *,
    declared_path: Path | None = None,
) -> Path:
    """Ask macOS which mounted filesystem contains a path, including subfolders."""
    result = runner(
        ["/bin/df", "-P", str(source_root)],
        capture_output=True, text=True, timeout=10, check=False,
    )
    if result.returncode != 0 or not isinstance(result.stdout, str):
        raise ValueError("macOS could not determine the source mount point")
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ValueError("macOS returned no filesystem mount point")
    # POSIX df -P has six columns; maxsplit preserves spaces in the final
    # mount-point column. The device and st_dev are deliberately not identity.
    columns = lines[-1].split(None, 5)
    if len(columns) != 6 or not columns[5].startswith("/"):
        raise ValueError("macOS returned an ambiguous filesystem mount point")
    reported_mount = Path(columns[5])
    _require_expected_mount(declared_path or source_root, reported_mount)
    mount_point = reported_mount.resolve(strict=True)
    if not mount_point.is_dir():
        raise ValueError("operating-system mount point is unavailable")
    if source_root.stat().st_dev != mount_point.stat().st_dev:
        raise ValueError("source path changed filesystems during identity lookup")
    _require_expected_mount(declared_path or source_root, mount_point)
    return mount_point

def resolve_volume_identity(
    root: str | Path,
    *,
    platform_name: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> VolumeIdentity:
    """Resolve a mounted volume UUID, never substituting path or st_dev.

    ``diskutil info`` accepts a device or volume mount point, not an arbitrary
    descendant directory. Resolve the containing mount via ``df -P`` first.
    """
    if (platform_name or sys.platform) != "darwin":
        raise VolumeIdentityError("persistent source identity is currently supported only on macOS")
    try:
        declared_root = Path(os.path.abspath(os.fspath(Path(root).expanduser())))
        source_root = declared_root.resolve(strict=True)
        # Keep the lexical user path for the /Volumes policy: resolve(strict=True)
        # above may follow a symlink outside the declared volume.
        mount_point = _mount_point_for_path(
            source_root, runner, declared_path=declared_root
        )
        result = runner(
            ["/usr/sbin/diskutil", "info", "-plist", str(mount_point)],
            capture_output=True, timeout=10, check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise VolumeIdentityError("macOS could not verify the mounted source volume") from error
    if result.returncode != 0:
        raise VolumeIdentityError("macOS could not verify the mounted source volume")
    try:
        info = plistlib.loads(result.stdout)
        raw_id = info.get("VolumeUUID") or info.get("APFSVolumeUUID")
        plist_mount = info.get("MountPoint")
        if not isinstance(raw_id, str) or not isinstance(plist_mount, str) or not plist_mount:
            raise ValueError("persistent volume UUID or mount point missing")
        persistent_id = str(uuid.UUID(raw_id)).lower()
        reported_mount = Path(plist_mount).resolve(strict=True)
        if reported_mount != mount_point:
            raise ValueError("diskutil mount point disagrees with operating-system mount lookup")
        if source_root.stat().st_dev != reported_mount.stat().st_dev:
            raise ValueError("source path changed filesystems during identity lookup")
    except (ValueError, OSError, TypeError, plistlib.InvalidFileException) as error:
        raise VolumeIdentityError(
            "macOS did not provide a consistent persistent volume UUID for this source; refusing registration"
        ) from error
    return VolumeIdentity("macos-volume-uuid", persistent_id, str(mount_point))
