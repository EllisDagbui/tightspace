"""Tests proving temp files never collide with real entries or delete unowned files."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tightspace.engine import TightSpaceEngine
from tightspace.exceptions import IntegrityError
from tightspace.journal import (
    JournalLogWriter,
    default_journal_log_path,
    default_journal_path,
    load_journal,
)
from tightspace.models import EntryRecord

from .helpers import make_single_raw_zip, make_standard_zip


class _SimulatedCrash(RuntimeError):
    pass


def test_safe_mode_preserves_a_txt_and_a_txt_tightspace_part(tmp_path: Path) -> None:
    archive = tmp_path / "collision_safe.zip"
    dest = tmp_path / "out"
    payload_a = b"real file A content" * 20
    payload_part = b"real file named like old part suffix" * 15
    make_standard_zip(
        archive,
        [
            ("a.txt", payload_a, zipfile.ZIP_DEFLATED),
            ("a.txt.tightspace.part", payload_part, zipfile.ZIP_STORED),
        ],
    )

    eng = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
    )
    res = eng.extract_safe(archive, dest)

    assert res.extracted_files == 2
    assert (dest / "a.txt").read_bytes() == payload_a
    assert (dest / "a.txt.tightspace.part").read_bytes() == payload_part


def test_space_saver_preserves_a_txt_and_a_txt_tightspace_part(tmp_path: Path) -> None:
    archive = tmp_path / "collision_saver.zip"
    dest = tmp_path / "out"
    payload_a = b"space saver file A" * 30
    payload_part = b"space saver file matching legacy .tightspace.part" * 25
    make_standard_zip(
        archive,
        [
            ("a.txt", payload_a, zipfile.ZIP_STORED),
            ("a.txt.tightspace.part", payload_part, zipfile.ZIP_DEFLATED),
        ],
    )

    eng = TightSpaceEngine(
        safety_margin_bytes=512,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    res = eng.extract_space_saver(archive, dest)

    assert res.extracted_files == 2
    assert res.archive_deleted is True
    assert res.journal_deleted is True
    assert (dest / "a.txt").read_bytes() == payload_a
    assert (dest / "a.txt.tightspace.part").read_bytes() == payload_part


def test_safe_mode_skips_colliding_temp_names_and_existing_files(tmp_path: Path) -> None:
    archive = tmp_path / "safe_factory.zip"
    dest = tmp_path / "out"
    dest.mkdir()
    preexisting = dest / "existing_temp.tmp"
    preexisting.write_bytes(b"do not touch me")
    preexisting_inode = preexisting.stat().st_ino

    make_standard_zip(
        archive,
        [
            ("a.txt", b"alpha", zipfile.ZIP_STORED),
            ("b.txt", b"beta", zipfile.ZIP_STORED),
        ],
    )

    # First name collides with archive entry "b.txt", second collides with existing file on disk.
    candidates = iter(
        [
            "b.txt",
            "existing_temp.tmp",
            ".ts-safe-unique-01.tmp",
            ".ts-safe-unique-02.tmp",
        ]
    )
    eng = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
        temp_name_factory=lambda: next(candidates),
    )
    res = eng.extract_safe(archive, dest)

    assert res.extracted_files == 2
    assert (dest / "a.txt").read_bytes() == b"alpha"
    assert (dest / "b.txt").read_bytes() == b"beta"
    assert preexisting.read_bytes() == b"do not touch me"
    assert preexisting.stat().st_ino == preexisting_inode


def test_space_saver_skips_colliding_temp_names_and_existing_files(
    tmp_path: Path,
) -> None:
    archive = tmp_path / "saver_factory.zip"
    dest = tmp_path / "out"
    dest.mkdir()
    preexisting = dest / "preexisting.tmp"
    preexisting.write_bytes(b"user data")
    legacy_part = dest / "alpha.txt.tightspace.part"
    legacy_part.write_bytes(b"legacy user file")

    make_standard_zip(
        archive,
        [
            ("alpha.txt", b"alpha payload", zipfile.ZIP_STORED),
            ("beta.txt", b"beta payload", zipfile.ZIP_DEFLATED),
        ],
    )

    candidates = iter(
        [
            "ALPHA.TXT",  # case-insensitive collision with archive entry
            "preexisting.tmp",  # collision with existing file on disk
            ".ts-saver-unique-01.tmp",
            ".ts-saver-unique-02.tmp",
        ]
    )
    eng = TightSpaceEngine(
        safety_margin_bytes=256,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
        temp_name_factory=lambda: next(candidates),
    )
    res = eng.extract_space_saver(archive, dest)

    assert res.extracted_files == 2
    assert res.archive_deleted is True
    assert (dest / "alpha.txt").read_bytes() == b"alpha payload"
    assert (dest / "beta.txt").read_bytes() == b"beta payload"
    assert preexisting.read_bytes() == b"user data"
    assert legacy_part.read_bytes() == b"legacy user file"


def test_safe_mode_error_never_deletes_unowned_files(tmp_path: Path) -> None:
    archive = tmp_path / "bad_safe.zip"
    dest = tmp_path / "out"
    dest.mkdir()
    bystander = dest / "item.bin.tightspace.part"
    bystander.write_bytes(b"keep me")
    ts_bystander = dest / ".ts-other-session.tmp"
    ts_bystander.write_bytes(b"other app file")

    make_single_raw_zip(
        archive, "item.bin", b"bad payload", crc_override=0x12345678
    )

    eng = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
    )
    with pytest.raises(IntegrityError, match="CRC32 mismatch"):
        eng.extract_safe(archive, dest)

    assert bystander.read_bytes() == b"keep me"
    assert ts_bystander.read_bytes() == b"other app file"
    assert not (dest / "item.bin").exists()


def test_resume_deletes_only_journal_recorded_temp_file(tmp_path: Path) -> None:
    archive = tmp_path / "dirty_resume.zip"
    dest = tmp_path / "out"
    dest.mkdir()
    bystander_ts = dest / ".ts-not-ours.tmp"
    bystander_ts.write_bytes(b"unrelated temp file")
    bystander_legacy = dest / "file.bin.tightspace.part"
    bystander_legacy.write_bytes(b"real unrelated file")

    payload = b"authentic data" * 200
    make_standard_zip(archive, [("file.bin", payload, zipfile.ZIP_DEFLATED)])
    j_path = default_journal_path(archive)
    log_path = default_journal_log_path(j_path)

    def crash_verified(point: str, _entry: EntryRecord) -> None:
        if point == "after_verified":
            raise _SimulatedCrash("simulated hard crash")

    eng = TightSpaceEngine(
        safety_margin_bytes=256,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(_SimulatedCrash):
        eng.extract_space_saver(archive, dest, crash_hook=crash_verified)

    journal = load_journal(j_path)
    recorded_part = Path(journal.entries[0].part_path)
    assert recorded_part.exists()
    # Corrupt the journal-recorded temp file so resume must delete and recreate it.
    recorded_part.write_bytes(b"corrupted partial bytes")

    # Sanity-check our journal log stays valid on resume.
    assert log_path.exists()

    res = eng.resume_space_saver(j_path)
    assert res.resumed is True
    assert res.archive_deleted is True
    assert not recorded_part.exists()
    assert (dest / "file.bin").read_bytes() == payload
    # Unrelated files MUST remain untouched.
    assert bystander_ts.read_bytes() == b"unrelated temp file"
    assert bystander_legacy.read_bytes() == b"real unrelated file"


def test_resume_ignores_unrecorded_tampered_part_outside_dest(tmp_path: Path) -> None:
    archive = tmp_path / "escape_part.zip"
    dest = tmp_path / "out"
    outside = tmp_path / "outside_precious.txt"
    outside.write_bytes(b"never delete outside dest")

    payload = b"hello world" * 100
    make_standard_zip(archive, [("hello.txt", payload, zipfile.ZIP_STORED)])
    j_path = default_journal_path(archive)
    log_path = default_journal_log_path(j_path)

    def crash_verified(point: str, _entry: EntryRecord) -> None:
        if point == "after_verified":
            raise _SimulatedCrash("stop")

    eng = TightSpaceEngine(
        safety_margin_bytes=256,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
        volume_resolver=lambda _p: "vol-1",
    )
    with pytest.raises(_SimulatedCrash):
        eng.extract_space_saver(archive, dest, crash_hook=crash_verified)

    journal = load_journal(j_path)
    entry_idx = journal.entries[0].index
    # Tamper the journal log to point part_path outside dest.
    with JournalLogWriter(log_path) as writer:
        writer.record_part_created(entry_idx, str(outside))

    res = eng.resume_space_saver(j_path)
    assert res.archive_deleted is True
    assert (dest / "hello.txt").read_bytes() == payload
    assert outside.read_bytes() == b"never delete outside dest"
