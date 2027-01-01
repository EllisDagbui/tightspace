"""Tests for actual volume verification (mount points/junctions) and file locking."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from tightspace.engine import TightSpaceEngine
from tightspace.exceptions import ArchiveLockError, VolumeError
from tightspace.locking import LockedArchiveHandle

from .helpers import make_standard_zip


def test_mount_point_same_drive_letter_different_volume_blocked(tmp_path: Path) -> None:
    archive = tmp_path / "src.zip"
    dest = tmp_path / "mounted_folder"
    dest.mkdir()
    make_standard_zip(archive, [("a.txt", b"data", zipfile.ZIP_STORED)])

    # Simulate two paths under C:\ that actually resolve to different volume GUIDs.
    def fake_volume(path: Path) -> str:
        if "mounted_folder" in str(path):
            return r"\\?\volume{22222222-2222-2222-2222-222222222222}"
        return r"\\?\volume{11111111-1111-1111-1111-111111111111}"

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=fake_volume,
    )
    with pytest.raises(VolumeError, match="same actual volume"):
        engine.extract_space_saver(archive, dest)


def test_exclusive_lock_blocks_second_handle(tmp_path: Path) -> None:
    archive = tmp_path / "locked.zip"
    make_standard_zip(archive, [("x.txt", b"hello", zipfile.ZIP_STORED)])

    with LockedArchiveHandle(archive):
        with pytest.raises(ArchiveLockError):
            with LockedArchiveHandle(archive):
                pass

    # After exiting the context manager, locking succeeds again.
    if os.name != "nt":
        with LockedArchiveHandle(archive):
            assert archive.exists()
