"""Tests for Zip Slip, Windows naming rules, symlinks, duplicates, and conflicts."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tightspace.exceptions import PathValidationError
from tightspace.models import EntryRecord
from tightspace.validation import validate_entry_path, validate_entry_set


@pytest.mark.parametrize(
    "bad_name",
    [
        "../evil.txt",
        "dir/../../evil.txt",
        "/absolute/path.txt",
        "\\windows\\path.txt",
        "C:/Windows/System32/cmd.exe",
        "C:relative.txt",
        "folder/file.txt:hidden_stream",
        "CON",
        "con.txt",
        "PRN.log",
        "AUX",
        "NUL.bin",
        "COM1",
        "com9.dat",
        "LPT1.txt",
        "lpt9",
        "trailing_space /file.txt",
        "dir/trailing_dot.",
        "dir/trailing_space ",
        "bad<name>.txt",
        "bad|pipe.txt",
        "bad?query.txt",
        "bad*star.txt",
        "bad\"quote.txt",
        "null\x00byte.txt",
        "ctrl\x07bell.txt",
    ],
)
def test_bad_names_and_zip_slip_blocked(bad_name: str) -> None:
    with pytest.raises(PathValidationError):
        validate_entry_path(bad_name)


def test_symlink_and_reparse_point_blocked() -> None:
    symlink_attr = 0o120777 << 16
    with pytest.raises(PathValidationError):
        validate_entry_path("link.txt", symlink_attr)

    reparse_attr = 0x0400  # FILE_ATTRIBUTE_REPARSE_POINT
    with pytest.raises(PathValidationError):
        validate_entry_path("junction/file.txt", reparse_attr)


def test_valid_paths_accepted() -> None:
    rel, is_dir = validate_entry_path("docs/reports/2026_summary.pdf", 0o100644 << 16)
    assert rel == "docs/reports/2026_summary.pdf"
    assert is_dir is False

    dir_rel, dir_flag = validate_entry_path("assets/images/", 0o040755 << 16)
    assert dir_rel == "assets/images"
    assert dir_flag is True


def _stub_entry(index: int, name: str, rel: str, is_dir: bool) -> EntryRecord:
    return EntryRecord(
        index=index,
        name=name,
        safe_rel_path=rel,
        is_dir=is_dir,
        header_offset=index * 100,
        data_offset=index * 100 + 30,
        entry_end=index * 100 + 50,
        compressed_size=0,
        file_size=0,
        crc32=0,
        method=zipfile.ZIP_STORED,
        flags=0,
        external_attr=0,
    )


def test_case_insensitive_duplicate_blocked(tmp_path: Path) -> None:
    entries = [
        _stub_entry(0, "Folder/Report.txt", "Folder/Report.txt", False),
        _stub_entry(1, "folder/report.TXT", "folder/report.TXT", False),
    ]
    with pytest.raises(PathValidationError, match="duplicate"):
        validate_entry_set(entries, tmp_path)


def test_file_folder_conflict_blocked(tmp_path: Path) -> None:
    entries = [
        _stub_entry(0, "alpha/data", "alpha/data", False),
        _stub_entry(1, "ALPHA/DATA/nested.txt", "ALPHA/DATA/nested.txt", False),
    ]
    with pytest.raises(PathValidationError, match="conflict"):
        validate_entry_set(entries, tmp_path)


def test_existing_file_never_overwritten(tmp_path: Path) -> None:
    existing = tmp_path / "keep.txt"
    existing.write_bytes(b"original content")
    entries = [_stub_entry(0, "keep.txt", "keep.txt", False)]
    with pytest.raises(PathValidationError, match="overwrite"):
        validate_entry_set(entries, tmp_path)
