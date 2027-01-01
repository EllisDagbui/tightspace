"""Tests for Space-Saver mode reverse-offset extraction, ZIP64, and truncation."""

from __future__ import annotations

import zipfile
from pathlib import Path

from tightspace.engine import TightSpaceEngine
from tightspace.journal import default_journal_path
from tightspace.models import ExtractionMode, ProgressEvent

from .helpers import (
    make_standard_zip,
    make_zip64_zip,
    make_zip_with_data_descriptor,
)


def test_space_saver_reverse_order_and_cleanup(tmp_path: Path) -> None:
    archive = tmp_path / "big.zip"
    dest = tmp_path / "extracted"
    payloads = {
        "first.bin": b"1" * 16384,
        "sub/second.txt": (b"Compressible line of text\n" * 800),
        "third.bin": bytes((i * 17) % 256 for i in range(12000)),
    }
    make_standard_zip(
        archive,
        [
            ("sub/", None, zipfile.ZIP_STORED),
            ("first.bin", payloads["first.bin"], zipfile.ZIP_STORED),
            ("sub/second.txt", payloads["sub/second.txt"], zipfile.ZIP_DEFLATED),
            ("third.bin", payloads["third.bin"], zipfile.ZIP_DEFLATED),
        ],
    )
    initial_size = archive.stat().st_size
    events: list[ProgressEvent] = []
    truncated_order: list[str] = []

    def on_progress(evt: ProgressEvent) -> None:
        events.append(evt)
        if evt.phase == "truncated":
            truncated_order.append(evt.current_file)

    engine = TightSpaceEngine(
        safety_margin_bytes=1024,
        chunk_size=1024,
        free_space_provider=lambda _p: 512 * 1024,
        volume_resolver=lambda _p: "same-volume-guid",
    )
    result = engine.extract_space_saver(archive, dest, progress_cb=on_progress)

    assert result.mode == ExtractionMode.SPACE_SAVER
    assert result.archive_deleted is True
    assert result.journal_deleted is True
    assert not archive.exists()
    assert not default_journal_path(archive).exists()
    assert result.reclaimed_bytes == initial_size
    # Highest header_offset (third.bin) MUST be processed and truncated first.
    assert truncated_order[0] == "third.bin"
    assert truncated_order[-1] == "sub/"

    for rel, expected in payloads.items():
        assert (dest / rel).read_bytes() == expected

    # Confirm archive size monotonically decreased during truncation events.
    sizes = [e.archive_size_bytes for e in events if e.phase == "truncated" and e.archive_size_bytes is not None]
    assert sizes == sorted(sizes, reverse=True)
    assert sizes[-1] == 0


def test_space_saver_supports_zip64_records(tmp_path: Path) -> None:
    archive = tmp_path / "archive64.zip"
    dest = tmp_path / "out64"
    files = {
        "a/one.txt": b"ZIP64 alpha payload! " * 300,
        "b/two.bin": bytes((i * 31) % 256 for i in range(4096)),
    }
    make_zip64_zip(archive, files)

    engine = TightSpaceEngine(
        safety_margin_bytes=512,
        chunk_size=512,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    info = engine.inspect_archive(archive, dest)
    assert info.is_zip64 is True
    assert not info.validation_errors

    result = engine.extract_space_saver(archive, dest)
    assert result.archive_deleted is True
    assert result.journal_deleted is True
    for rel, expected in files.items():
        assert (dest / rel).read_bytes() == expected


def test_space_saver_supports_data_descriptor_flag(tmp_path: Path) -> None:
    archive = tmp_path / "dd.zip"
    dest = tmp_path / "out_dd"
    files = {
        "part1.txt": b"Streaming entry one " * 150,
        "part2.txt": b"Streaming entry two " * 200,
    }
    make_zip_with_data_descriptor(archive, files)

    engine = TightSpaceEngine(
        safety_margin_bytes=256,
        chunk_size=512,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    result = engine.extract_space_saver(archive, dest)
    assert result.archive_deleted is True
    for rel, expected in files.items():
        assert (dest / rel).read_bytes() == expected


def test_space_saver_reclaims_space_on_tight_disk(tmp_path: Path) -> None:
    """Verify simulation allows extraction when total extracted > free, via tail cuts."""
    archive = tmp_path / "tight.zip"
    dest = tmp_path / "out"
    # Use stored incompressible-like blocks so truncating frees space immediately.
    block = bytes((i * 7 + 3) % 256 for i in range(40_000))
    make_standard_zip(
        archive,
        [
            ("c1.bin", block, zipfile.ZIP_STORED),
            ("c2.bin", block, zipfile.ZIP_STORED),
            ("c3.bin", block, zipfile.ZIP_STORED),
        ],
    )
    # Only 50,000 B free — LESS than total extracted (120,000 B)!
    # Safe mode cannot fit, but space-saver mode can because each cut reclaims ~40,000 B.
    simulated_free = 50_000
    initial_zip_size = archive.stat().st_size

    def dynamic_free(_p: Path) -> int:
        # Compute realistic free space based on current archive size and extracted files.
        extracted_now = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file()) if dest.exists() else 0
        arc_now = archive.stat().st_size if archive.exists() else 0
        return simulated_free + (initial_zip_size - arc_now) - extracted_now

    engine = TightSpaceEngine(
        safety_margin_bytes=5_000,
        chunk_size=4096,
        free_space_provider=dynamic_free,
        volume_resolver=lambda _p: "vol-tight",
    )
    inspection = engine.inspect_archive(archive, dest)
    assert inspection.safe_mode_fits is False
    assert inspection.space_saver_simulation is not None
    assert inspection.space_saver_simulation.fits is True

    result = engine.extract_space_saver(archive, dest)
    assert result.archive_deleted is True
    assert result.journal_deleted is True
    for name in ("c1.bin", "c2.bin", "c3.bin"):
        assert (dest / name).read_bytes() == block
