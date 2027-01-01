"""Tests simulating crashes at every state transition followed by journal resume."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tightspace.engine import TightSpaceEngine
from tightspace.exceptions import IntegrityError, JournalError
from tightspace.journal import default_journal_path, load_journal, save_journal_atomic
from tightspace.models import EntryRecord, EntryState

from .helpers import make_standard_zip


class SimulatedCrash(RuntimeError):
    """Injected crash used to interrupt extraction at a precise step."""


def _make_engine(free_bytes: int = 2 * 1024 * 1024) -> TightSpaceEngine:
    return TightSpaceEngine(
        safety_margin_bytes=1024,
        chunk_size=1024,
        free_space_provider=lambda _p: free_bytes,
        volume_resolver=lambda _p: "same-vol",
    )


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
def test_crash_at_every_step_and_resume(tmp_path: Path, crash_point: str) -> None:
    archive = tmp_path / f"crash_{crash_point}.zip"
    dest = tmp_path / f"out_{crash_point}"
    files = {
        "one.bin": b"A" * 5000,
        "two.txt": b"Second file payload\n" * 300,
        "three.bin": bytes((i * 13) % 256 for i in range(6000)),
    }
    make_standard_zip(
        archive,
        [
            ("one.bin", files["one.bin"], zipfile.ZIP_STORED),
            ("two.txt", files["two.txt"], zipfile.ZIP_DEFLATED),
            ("three.bin", files["three.bin"], zipfile.ZIP_DEFLATED),
        ],
    )
    journal_path = default_journal_path(archive)
    fired = False

    def crash_on_middle(point: str, entry: EntryRecord) -> None:
        nonlocal fired
        # Crash on the middle entry (two.txt) so we also verify an earlier truncated entry.
        if not fired and point == crash_point and entry.name == "two.txt":
            fired = True
            raise SimulatedCrash(f"Simulated crash at {point} on {entry.name}")

    engine = _make_engine()
    with pytest.raises(SimulatedCrash):
        engine.extract_space_saver(archive, dest, crash_hook=crash_on_middle)

    assert fired is True
    assert journal_path.exists()
    assert archive.exists()

    # On resume, archive central directory may already be gone — engine MUST use journal.
    result = engine.resume_space_saver(journal_path)
    assert result.resumed is True
    assert result.archive_deleted is True
    assert result.journal_deleted is True
    assert not archive.exists()
    assert not journal_path.exists()

    for name, expected in files.items():
        assert (dest / name).read_bytes() == expected


def test_resume_verified_entry_with_existing_matching_final_file(tmp_path: Path) -> None:
    """If state is 'verified' and final file already exists with matching CRC/size,
    resume marks it committed WITHOUT overwriting it."""
    archive = tmp_path / "verified_resume.zip"
    dest = tmp_path / "out"
    files = {"alpha.bin": b"alpha-data" * 500, "beta.bin": b"beta-data" * 500}
    make_standard_zip(
        archive,
        [
            ("alpha.bin", files["alpha.bin"], zipfile.ZIP_STORED),
            ("beta.bin", files["beta.bin"], zipfile.ZIP_DEFLATED),
        ],
    )
    journal_path = default_journal_path(archive)

    def stop_after_rename(point: str, entry: EntryRecord) -> None:
        if point == "after_rename" and entry.name == "beta.bin":
            raise SimulatedCrash("Crash between rename and marking committed")

    engine = _make_engine()
    with pytest.raises(SimulatedCrash):
        engine.extract_space_saver(archive, dest, crash_hook=stop_after_rename)

    journal = load_journal(journal_path)
    beta = next(e for e in journal.entries if e.name == "beta.bin")
    assert beta.state == EntryState.VERIFIED

    final_beta = dest / "beta.bin"
    original_inode = final_beta.stat().st_ino

    result = engine.resume_space_saver(journal_path)
    assert result.archive_deleted is True
    # Confirm file was NOT replaced/overwritten (inode unchanged).
    assert final_beta.stat().st_ino == original_inode
    assert final_beta.read_bytes() == files["beta.bin"]
    assert (dest / "alpha.bin").read_bytes() == files["alpha.bin"]


def test_resume_rejects_mismatched_final_file_for_verified_entry(tmp_path: Path) -> None:
    archive = tmp_path / "mismatch.zip"
    dest = tmp_path / "out"
    make_standard_zip(archive, [("file.bin", b"good-bytes" * 200, zipfile.ZIP_STORED)])
    journal_path = default_journal_path(archive)

    def crash_verified(point: str, _entry: EntryRecord) -> None:
        if point == "after_verified":
            raise SimulatedCrash("stop")

    engine = _make_engine()
    with pytest.raises(SimulatedCrash):
        engine.extract_space_saver(archive, dest, crash_hook=crash_verified)

    # Corrupt/plant a wrong final file at the destination.
    (dest / "file.bin").write_bytes(b"corrupted!" * 200)

    with pytest.raises(IntegrityError, match="mismatched size or CRC32"):
        engine.resume_space_saver(journal_path)


def test_resume_rejects_wrong_destination_folder(tmp_path: Path) -> None:
    archive = tmp_path / "wrong_dest.zip"
    dest = tmp_path / "out_a"
    other = tmp_path / "out_b"
    other.mkdir()
    make_standard_zip(archive, [("a.txt", b"hello" * 100, zipfile.ZIP_STORED)])
    journal_path = default_journal_path(archive)

    def crash_verified(point: str, _entry: EntryRecord) -> None:
        if point == "after_verified":
            raise SimulatedCrash("stop")

    engine = _make_engine()
    with pytest.raises(SimulatedCrash):
        engine.extract_space_saver(archive, dest, crash_hook=crash_verified)

    with pytest.raises(JournalError, match="Destination path|Destination folder"):
        engine.resume_space_saver(journal_path, dest_dir=other)


def test_resume_rejects_corrupt_journal_order(tmp_path: Path) -> None:
    archive = tmp_path / "bad_journal.zip"
    dest = tmp_path / "out"
    make_standard_zip(
        archive,
        [
            ("a.txt", b"aaa" * 100, zipfile.ZIP_STORED),
            ("b.txt", b"bbb" * 100, zipfile.ZIP_STORED),
        ],
    )
    journal_path = default_journal_path(archive)

    def crash_verified(point: str, _entry: EntryRecord) -> None:
        if point == "after_verified":
            raise SimulatedCrash("stop")

    engine = _make_engine()
    with pytest.raises(SimulatedCrash):
        engine.extract_space_saver(archive, dest, crash_hook=crash_verified)

    journal = load_journal(journal_path)
    journal.entries.reverse()  # Break descending offset invariant.
    save_journal_atomic(journal_path, journal)

    with pytest.raises(JournalError, match="descending"):
        engine.resume_space_saver(journal_path)
