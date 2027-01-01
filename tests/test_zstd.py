"""Tests for ZIP compression method 93 (Zstandard) extraction and safety checks."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest
import zstandard

from tightspace.constants import ZIP_ZSTD
from tightspace.engine import TightSpaceEngine, _BoundedReader, _stream_entry_payload
from tightspace.exceptions import ArchiveFormatError, IntegrityError
from tightspace.journal import default_journal_path
from tightspace.zip_format import read_archive_entries

from .helpers import make_zstd_zip


def _engine(chunk_size: int = 8192) -> TightSpaceEngine:
    return TightSpaceEngine(
        safety_margin_bytes=0,
        chunk_size=chunk_size,
        free_space_provider=lambda _p: 100 * 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )


def test_zstd_safe_mode_and_mixed_methods(tmp_path: Path) -> None:
    archive = tmp_path / "mixed.zip"
    dest = tmp_path / "out"
    payload_zstd = b"TightSpace Zstandard payload! " * 500
    payload_deflate = b"Deflate entry bytes " * 200
    payload_stored = b"Stored literal bytes"

    make_zstd_zip(
        archive,
        [
            ("sub/", None, zipfile.ZIP_STORED),
            ("sub/hello.txt", payload_zstd, ZIP_ZSTD),
            ("empty.bin", b"", ZIP_ZSTD),
            ("deflated.txt", payload_deflate, zipfile.ZIP_DEFLATED),
            ("stored.txt", payload_stored, zipfile.ZIP_STORED),
        ],
    )
    original_bytes = archive.read_bytes()

    result = _engine(chunk_size=1024).extract_safe(archive, dest)
    assert result.archive_deleted is False
    assert archive.read_bytes() == original_bytes
    assert (dest / "sub" / "hello.txt").read_bytes() == payload_zstd
    assert (dest / "empty.bin").read_bytes() == b""
    assert (dest / "deflated.txt").read_bytes() == payload_deflate
    assert (dest / "stored.txt").read_bytes() == payload_stored


def test_zstd_integrity_test_does_not_write(tmp_path: Path) -> None:
    archive = tmp_path / "verify.zip"
    data = b"Verify me with zstd!\n" * 1000
    make_zstd_zip(archive, [("data.txt", data, ZIP_ZSTD)])

    entries, _size, _cd, _z64 = read_archive_entries(archive)
    _engine(chunk_size=512).test_archive_integrity(archive, entries)
    assert archive.exists()


def test_zstd_space_saver_and_zip64(tmp_path: Path) -> None:
    archive = tmp_path / "zstd64.zip"
    dest = tmp_path / "out"
    files = {
        "a.bin": b"ALPHA" * 12_000,
        "b.bin": b"BETA!" * 15_000,
        "c.bin": bytes(range(256)) * 200,
    }
    make_zstd_zip(
        archive,
        [(name, data, ZIP_ZSTD) for name, data in files.items()],
        force_zip64=True,
    )

    result = _engine(chunk_size=4096).extract_space_saver(archive, dest)
    assert result.archive_deleted is True
    assert result.journal_deleted is True
    assert not archive.exists()
    assert not default_journal_path(archive).exists()
    for name, expected in files.items():
        assert (dest / name).read_bytes() == expected


def test_zstd_large_file_streaming_small_chunks(tmp_path: Path) -> None:
    archive = tmp_path / "large.zip"
    dest_safe = tmp_path / "out_safe"
    dest_saver = tmp_path / "out_saver"

    # ~3 MiB pseudo-random-ish compressible payload larger than chunk_size.
    block = hashlib.sha256(b"tightspace-zstd-seed").digest() * 256  # 8 KiB
    large_data = (block + b"Z" * 8192) * 192  # 3 MiB
    make_zstd_zip(archive, [("large.bin", large_data, ZIP_ZSTD)])

    engine = _engine(chunk_size=4096)
    engine.extract_safe(archive, dest_safe)
    assert (dest_safe / "large.bin").read_bytes() == large_data

    entries, _size, _cd, _z64 = read_archive_entries(archive)
    engine.test_archive_integrity(archive, entries)

    res = engine.extract_space_saver(archive, dest_saver)
    assert res.archive_deleted is True
    assert (dest_saver / "large.bin").read_bytes() == large_data


def test_zstd_multiframe_supported(tmp_path: Path) -> None:
    archive = tmp_path / "multiframe.zip"
    dest = tmp_path / "out"
    comp = zstandard.ZstdCompressor(level=3)
    part1 = b"First frame bytes. " * 200
    part2 = b"Second frame bytes. " * 200
    combined = part1 + part2
    multi_compressed = comp.compress(part1) + comp.compress(part2)

    make_zstd_zip(
        archive,
        [("multi.bin", combined, ZIP_ZSTD)],
        raw_compressed_overrides={"multi.bin": multi_compressed},
    )
    _engine(chunk_size=512).extract_safe(archive, dest)
    assert (dest / "multi.bin").read_bytes() == combined


def test_bounded_reader_never_reads_past_limit() -> None:
    raw = io.BytesIO(b"0123456789ABCDEF")
    bounded = _BoundedReader(raw, limit=6)
    assert bounded.read(100) == b"012345"
    assert bounded.read(10) == b""
    assert bounded.remaining == 0
    assert bounded.eof_hit is False
    # Underlying stream must still sit right after byte 6.
    assert raw.tell() == 6


def test_zstd_stream_never_reads_past_compressed_size(tmp_path: Path) -> None:
    """Confirm trailing sentinel bytes after an entry are never read."""
    archive = tmp_path / "exact_bounds.zip"
    payload = b"Exact boundary check! " * 300
    next_payload = b"Next entry untouched!"
    make_zstd_zip(
        archive,
        [
            ("first.txt", payload, ZIP_ZSTD),
            ("second.txt", next_payload, zipfile.ZIP_STORED),
        ],
    )
    entries, _size, _cd, _z64 = read_archive_entries(archive)
    first = next(e for e in entries if e.name == "first.txt")

    class _TrackingStream:
        def __init__(self, inner) -> None:
            self._inner = inner
            self.max_end = 0

        def seek(self, offset: int, whence: int = 0) -> int:
            return self._inner.seek(offset, whence)

        def tell(self) -> int:
            return self._inner.tell()

        def read(self, size: int = -1) -> bytes:
            pos = self._inner.tell()
            data = self._inner.read(size)
            self.max_end = max(self.max_end, pos + len(data))
            return data

    with open(archive, "rb") as fh:
        tracker = _TrackingStream(fh)
        written, _crc = _stream_entry_payload(
            tracker, first, chunk_size=256, writer=None
        )
    assert written == len(payload)
    assert tracker.max_end <= first.data_offset + first.compressed_size


def test_zstd_rejects_truncated_data(tmp_path: Path) -> None:
    archive = tmp_path / "trunc.zip"
    dest = tmp_path / "out"
    payload = b"Truncate my zstd stream! " * 500
    comp = zstandard.ZstdCompressor().compress(payload)
    truncated = comp[:-5]

    make_zstd_zip(
        archive,
        [("trunc.bin", payload, ZIP_ZSTD)],
        raw_compressed_overrides={"trunc.bin": truncated},
    )
    original_bytes = archive.read_bytes()

    with pytest.raises(IntegrityError, match="Zstandard|mismatch"):
        _engine(chunk_size=256).extract_space_saver(archive, dest)

    assert archive.read_bytes() == original_bytes
    assert not default_journal_path(archive).exists()
    assert not (dest / "trunc.bin").exists()


def test_zstd_rejects_empty_compressed_payload(tmp_path: Path) -> None:
    archive = tmp_path / "empty_comp.zip"
    dest = tmp_path / "out"
    make_zstd_zip(
        archive,
        [("zero.bin", b"", ZIP_ZSTD)],
        raw_compressed_overrides={"zero.bin": b""},
    )
    with pytest.raises(IntegrityError, match="Truncated Zstandard"):
        _engine().extract_safe(archive, dest)


def test_zstd_rejects_corrupt_data_and_trailing_garbage(tmp_path: Path) -> None:
    payload = b"Authentic zstd payload! " * 400
    comp = zstandard.ZstdCompressor().compress(payload)

    # Flipped byte inside payload.
    bad_mid = bytearray(comp)
    bad_mid[len(bad_mid) // 2] ^= 0xFF
    arc_corrupt = tmp_path / "corrupt.zip"
    make_zstd_zip(
        arc_corrupt,
        [("bad.bin", payload, ZIP_ZSTD)],
        raw_compressed_overrides={"bad.bin": bytes(bad_mid)},
    )
    with pytest.raises(IntegrityError, match="Zstandard|mismatch"):
        _engine().extract_safe(arc_corrupt, tmp_path / "out1")

    # Trailing garbage appended inside compressed_size.
    arc_garbage = tmp_path / "garbage.zip"
    make_zstd_zip(
        arc_garbage,
        [("bad.bin", payload, ZIP_ZSTD)],
        raw_compressed_overrides={"bad.bin": comp + b"JUNK"},
    )
    with pytest.raises(IntegrityError, match="Zstandard|mismatch"):
        _engine().extract_safe(arc_garbage, tmp_path / "out2")


def test_zstd_rejects_wrong_output_size_and_crc(tmp_path: Path) -> None:
    payload = b"Metadata integrity check! " * 300

    # Header claims smaller output size -> rejected fast during streaming.
    arc_small = tmp_path / "small_size.zip"
    make_zstd_zip(
        arc_small,
        [("f.bin", payload, ZIP_ZSTD)],
        file_size_overrides={"f.bin": len(payload) - 10},
    )
    with pytest.raises(IntegrityError, match="Size mismatch"):
        _engine(chunk_size=256).extract_safe(arc_small, tmp_path / "out_small")

    # Header claims larger output size -> rejected after stream completes.
    arc_large = tmp_path / "large_size.zip"
    make_zstd_zip(
        arc_large,
        [("f.bin", payload, ZIP_ZSTD)],
        file_size_overrides={"f.bin": len(payload) + 10},
    )
    with pytest.raises(IntegrityError, match="Size mismatch"):
        _engine(chunk_size=256).extract_safe(arc_large, tmp_path / "out_large")

    # Header has wrong CRC32.
    arc_crc = tmp_path / "bad_crc.zip"
    make_zstd_zip(
        arc_crc,
        [("f.bin", payload, ZIP_ZSTD)],
        crc_overrides={"f.bin": 0xDEADBEEF},
    )
    original_bytes = arc_crc.read_bytes()
    with pytest.raises(IntegrityError, match="CRC32 mismatch"):
        _engine(chunk_size=256).extract_space_saver(arc_crc, tmp_path / "out_crc")
    assert arc_crc.read_bytes() == original_bytes
    assert not default_journal_path(arc_crc).exists()


def test_zstd_rejects_lfh_cd_method_mismatch(tmp_path: Path) -> None:
    archive = tmp_path / "mismatch.zip"
    make_zstd_zip(
        archive,
        [("f.bin", b"data" * 50, ZIP_ZSTD)],
        lfh_method_overrides={"f.bin": zipfile.ZIP_STORED},
    )
    with pytest.raises(ArchiveFormatError, match="mismatch"):
        _engine().extract_safe(archive, tmp_path / "out")


@pytest.mark.parametrize(
    "crash_point",
    [
        "during_part_write",
        "after_part_fsync",
        "after_verified",
        "after_rename",
        "after_committed",
        "after_truncate_before_journal",
    ],
)
def test_zstd_crash_and_resume_at_every_step(
    tmp_path: Path, crash_point: str
) -> None:
    archive = tmp_path / f"crash_{crash_point}.zip"
    dest = tmp_path / f"out_{crash_point}"
    files = {
        "first.bin": b"FIRST-" * 1000,
        "second.bin": b"SECOND-" * 1200,
        "third.bin": b"THIRD-" * 800,
    }
    make_zstd_zip(
        archive, [(name, data, ZIP_ZSTD) for name, data in files.items()]
    )

    class _SimulatedCrash(RuntimeError):
        pass

    fired = {"done": False}

    def hook(point: str, entry) -> None:
        if point == crash_point and entry.name == "second.bin" and not fired["done"]:
            fired["done"] = True
            raise _SimulatedCrash(f"Crash at {point}")

    engine = _engine(chunk_size=512)
    with pytest.raises(_SimulatedCrash):
        engine.extract_space_saver(archive, dest, crash_hook=hook)

    journal_path = default_journal_path(archive)
    assert journal_path.exists()
    assert archive.exists()

    resumed = engine.resume_space_saver(journal_path)
    assert resumed.resumed is True
    assert resumed.archive_deleted is True
    assert resumed.journal_deleted is True
    assert not archive.exists()
    assert not journal_path.exists()

    for name, expected in files.items():
        assert (dest / name).read_bytes() == expected
