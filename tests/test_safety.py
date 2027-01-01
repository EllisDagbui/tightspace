"""Tests for corrupt CRC, unsafe formats, low space, pause, and emergency stop."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tightspace.engine import TightSpaceEngine
from tightspace.exceptions import (
    ArchiveFormatError,
    IntegrityError,
    SpaceError,
)
from tightspace.journal import default_journal_path

from .helpers import (
    make_overlapping_zip,
    make_single_raw_zip,
    make_standard_zip,
)


def test_corrupt_crc_stops_before_modifying_zip(tmp_path: Path) -> None:
    archive = tmp_path / "corrupt.zip"
    dest = tmp_path / "out"
    make_single_raw_zip(
        archive,
        "broken.bin",
        b"authentic payload bytes",
        crc_override=0xDEADBEEF,
    )
    original_bytes = archive.read_bytes()

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(IntegrityError, match="CRC32 mismatch"):
        engine.extract_space_saver(archive, dest)

    # Archive MUST be completely untouched and no journal/output created.
    assert archive.read_bytes() == original_bytes
    assert not default_journal_path(archive).exists()
    assert not (dest / "broken.bin").exists()


def test_encrypted_archive_refused(tmp_path: Path) -> None:
    archive = tmp_path / "enc.zip"
    dest = tmp_path / "out"
    make_single_raw_zip(archive, "secret.txt", b"data", flags=0x0001)

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(ArchiveFormatError, match="Encrypted"):
        engine.extract_space_saver(archive, dest)


def test_split_archive_refused(tmp_path: Path) -> None:
    archive = tmp_path / "split.zip"
    dest = tmp_path / "out"
    make_single_raw_zip(archive, "part.bin", b"data", disk_num=1)

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(ArchiveFormatError, match="Split"):
        engine.extract_space_saver(archive, dest)


def test_unsupported_compression_method_refused(tmp_path: Path) -> None:
    archive = tmp_path / "bzip.zip"
    dest = tmp_path / "out"
    make_single_raw_zip(archive, "file.bin", b"data", method=12)  # BZIP2

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(ArchiveFormatError, match="Unsupported compression"):
        engine.extract_space_saver(archive, dest)


def test_overlapping_entries_refused(tmp_path: Path) -> None:
    archive = tmp_path / "overlap.zip"
    dest = tmp_path / "out"
    make_overlapping_zip(archive)

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(ArchiveFormatError, match="Overlapping"):
        engine.extract_space_saver(archive, dest)


def test_low_space_simulation_refuses_respecting_margin(tmp_path: Path) -> None:
    archive = tmp_path / "low.zip"
    dest = tmp_path / "out"
    make_standard_zip(archive, [("big.bin", b"X" * 100_000, zipfile.ZIP_STORED)])
    original_size = archive.stat().st_size

    # Free space is 500 MB + 50 KB — short by 50 KB due to the 500 MB safety margin.
    margin = 500 * 1024 * 1024
    engine = TightSpaceEngine(
        safety_margin_bytes=margin,
        free_space_provider=lambda _p: margin + 50_000,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(SpaceError, match="Insufficient space"):
        engine.extract_space_saver(archive, dest)

    assert archive.stat().st_size == original_size
    assert not default_journal_path(archive).exists()


def test_mid_run_free_space_drop_stops_safely(tmp_path: Path) -> None:
    """After truncating the first entry, free space drops unexpectedly; stop safely."""
    archive = tmp_path / "shrink_drop.zip"
    dest = tmp_path / "out"
    make_standard_zip(
        archive,
        [
            ("first.bin", b"1" * 20_000, zipfile.ZIP_STORED),
            ("second.bin", b"2" * 20_000, zipfile.ZIP_STORED),
        ],
    )
    def dropping_free(_p: Path) -> int:
        # Simulation & first extracted entry succeed; after second.bin lands, space collapses.
        if (dest / "second.bin").exists():
            return 100
        return 200_000

    engine = TightSpaceEngine(
        safety_margin_bytes=10_000,
        free_space_provider=dropping_free,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(SpaceError, match="Stopping safely"):
        engine.extract_space_saver(archive, dest)

    # Second entry (processed first) was extracted & truncated cleanly; first remains intact.
    assert (dest / "second.bin").read_bytes() == b"2" * 20_000
    assert not (dest / "first.bin").exists()
    assert archive.exists()
    assert default_journal_path(archive).exists()


def test_emergency_stop_takes_effect_between_files_and_can_resume(tmp_path: Path) -> None:
    archive = tmp_path / "stop.zip"
    dest = tmp_path / "out"
    make_standard_zip(
        archive,
        [
            ("a.bin", b"A" * 4000, zipfile.ZIP_STORED),
            ("b.bin", b"B" * 4000, zipfile.ZIP_STORED),
            ("c.bin", b"C" * 4000, zipfile.ZIP_STORED),
        ],
    )
    stop_flag = {"stop": False}

    def on_progress(evt) -> None:
        if evt.phase == "truncated" and evt.current_file == "c.bin":
            stop_flag["stop"] = True

    engine = TightSpaceEngine(
        safety_margin_bytes=1024,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    stopped_res = engine.extract_space_saver(
        archive,
        dest,
        progress_cb=on_progress,
        should_stop=lambda: stop_flag["stop"],
    )
    assert stopped_res.stopped_by_user is True
    assert stopped_res.archive_deleted is False
    assert (dest / "c.bin").exists()
    assert not (dest / "b.bin").exists()
    assert not (dest / "a.bin").exists()

    # Now resume from the journal and finish cleanly.
    resumed = engine.resume_space_saver(default_journal_path(archive))
    assert resumed.resumed is True
    assert resumed.archive_deleted is True
    assert (dest / "a.bin").read_bytes() == b"A" * 4000
    assert (dest / "b.bin").read_bytes() == b"B" * 4000
    assert (dest / "c.bin").read_bytes() == b"C" * 4000
