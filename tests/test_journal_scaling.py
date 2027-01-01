"""Tests proving journal writes grow linearly O(N) and handle torn WAL tail lines."""

from __future__ import annotations

import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from tightspace import engine as engine_mod
from tightspace import journal as journal_mod
from tightspace.engine import TightSpaceEngine
from tightspace.exceptions import JournalError
from tightspace.journal import default_journal_log_path, default_journal_path
from tightspace.models import EntryRecord

from .helpers import make_standard_zip


class _SimulatedCrash(RuntimeError):
    pass


def _measure_journal_writes(tmp_path: Path, file_count: int) -> tuple[int, int]:
    """Extract file_count files in space-saver mode and return (manifest_writes, total_bytes)."""
    archive = tmp_path / f"many_{file_count}.zip"
    dest = tmp_path / f"out_{file_count}"
    entries = [
        (f"f_{i:05d}.bin", f"payload-{i:05d}".encode("ascii"), zipfile.ZIP_STORED)
        for i in range(file_count)
    ]
    make_standard_zip(archive, entries)

    manifest_writes = 0
    total_bytes_written = 0

    real_save = engine_mod.save_journal_atomic
    real_append = journal_mod.JournalLogWriter._append_record

    def counting_save(journal_path: Path, journal_data):
        nonlocal manifest_writes, total_bytes_written
        written = real_save(journal_path, journal_data)
        manifest_writes += 1
        total_bytes_written += written
        return written

    def counting_append(self, record):
        nonlocal total_bytes_written
        written = real_append(self, record)
        total_bytes_written += written
        return written

    eng = TightSpaceEngine(
        safety_margin_bytes=1024,
        chunk_size=4096,
        free_space_provider=lambda _p: 500 * 1024 * 1024,
        volume_resolver=lambda _p: "same-vol",
    )

    with (
        patch.object(engine_mod, "save_journal_atomic", counting_save),
        patch.object(journal_mod.JournalLogWriter, "_append_record", counting_append),
    ):
        result = eng.extract_space_saver(archive, dest)

    assert result.archive_deleted is True
    assert result.journal_deleted is True
    assert not archive.exists()
    j_path = default_journal_path(archive)
    assert not j_path.exists()
    assert not default_journal_log_path(j_path).exists()
    assert result.extracted_files == file_count

    # Spot-check first, middle, and last extracted files.
    for idx in (0, file_count // 2, file_count - 1):
        assert (dest / f"f_{idx:05d}.bin").read_bytes() == f"payload-{idx:05d}".encode(
            "ascii"
        )

    return manifest_writes, total_bytes_written


def test_journal_bytes_grow_linearly_5000_files(tmp_path: Path) -> None:
    """Base manifest is written once and total journal bytes grow O(N), not O(N^2)."""
    manifest_500, bytes_500 = _measure_journal_writes(tmp_path, 500)
    manifest_5000, bytes_5000 = _measure_journal_writes(tmp_path, 5000)

    assert manifest_500 == 1
    assert manifest_5000 == 1

    # With 10x more files, linear O(N) writes grow ~10x (quadratic O(N^2) would grow ~100x).
    ratio = bytes_5000 / bytes_500
    assert ratio < 15.0, f"Journal writes appear super-linear: ratio={ratio:.2f}x"


@pytest.mark.parametrize(
    "torn_tail",
    [
        b'{"op":"state","i":1,"s":"commit',  # no newline, partial JSON
        b'{"op":"state","i":1,"s":"commit"}\n'[:20],  # truncated mid-token
        b'{"op":"state","bad":}\n',  # malformed JSON on final line
        b'{"op":"unknown_future_op"}\n',  # invalid op on final line
    ],
)
def test_resume_ignores_half_written_last_log_line(
    tmp_path: Path, torn_tail: bytes
) -> None:
    archive = tmp_path / "torn.zip"
    dest = tmp_path / "out"
    files = {
        "a.bin": b"A" * 2048,
        "b.bin": b"B" * 2048,
        "c.bin": b"C" * 2048,
    }
    make_standard_zip(
        archive,
        [(name, data, zipfile.ZIP_DEFLATED) for name, data in files.items()],
    )
    j_path = default_journal_path(archive)
    log_path = default_journal_log_path(j_path)

    def stop_middle(point: str, entry: EntryRecord) -> None:
        if point == "after_committed" and entry.name == "b.bin":
            raise _SimulatedCrash("stop")

    eng = TightSpaceEngine(
        safety_margin_bytes=1024,
        chunk_size=1024,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(_SimulatedCrash):
        eng.extract_space_saver(archive, dest, crash_hook=stop_middle)

    assert j_path.exists()
    assert log_path.exists()

    # Append a half-written/torn line simulating a crash during WAL append.
    with open(log_path, "ab") as fh:
        fh.write(torn_tail)

    result = eng.resume_space_saver(j_path)
    assert result.resumed is True
    assert result.archive_deleted is True
    assert result.journal_deleted is True
    assert not j_path.exists()
    assert not log_path.exists()

    for name, expected in files.items():
        assert (dest / name).read_bytes() == expected


def test_resume_rejects_corrupt_earlier_log_line(tmp_path: Path) -> None:
    archive = tmp_path / "mid_corrupt.zip"
    dest = tmp_path / "out"
    make_standard_zip(
        archive,
        [
            ("a.bin", b"A" * 1024, zipfile.ZIP_STORED),
            ("b.bin", b"B" * 1024, zipfile.ZIP_STORED),
        ],
    )
    j_path = default_journal_path(archive)
    log_path = default_journal_log_path(j_path)

    def stop_first(point: str, entry: EntryRecord) -> None:
        if point == "after_verified" and entry.name == "b.bin":
            raise _SimulatedCrash("stop")

    eng = TightSpaceEngine(
        safety_margin_bytes=1024,
        free_space_provider=lambda _p: 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(_SimulatedCrash):
        eng.extract_space_saver(archive, dest, crash_hook=stop_first)

    # Inject corruption BEFORE a valid trailing line.
    lines = log_path.read_bytes().splitlines(keepends=True)
    assert lines
    log_path.write_bytes(b"{corrupt-earlier-line\n" + lines[-1])

    with pytest.raises(JournalError, match="Corrupt journal state log"):
        eng.resume_space_saver(j_path)
