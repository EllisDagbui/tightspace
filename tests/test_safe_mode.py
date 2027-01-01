"""Tests for Safe Mode extraction."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tightspace.engine import TightSpaceEngine
from tightspace.exceptions import PathValidationError
from tightspace.models import ExtractionMode

from .helpers import make_standard_zip


def test_safe_mode_preserves_zip_and_extracts_all(tmp_path: Path) -> None:
    archive = tmp_path / "sample.zip"
    dest = tmp_path / "out"
    entries = [
        ("folder/", None, zipfile.ZIP_STORED),
        ("folder/alpha.txt", b"Hello stored world!" * 20, zipfile.ZIP_STORED),
        ("beta.bin", bytes(range(256)) * 40, zipfile.ZIP_DEFLATED),
    ]
    make_standard_zip(archive, entries)
    original_bytes = archive.read_bytes()

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        chunk_size=1024,
        free_space_provider=lambda _p: 100 * 1024 * 1024,
        volume_resolver=lambda p: f"vol-{p.name}",  # Different volumes allowed in Safe mode
    )
    result = engine.extract_safe(archive, dest)

    assert result.mode == ExtractionMode.SAFE
    assert result.archive_deleted is False
    assert result.extracted_files == 2
    assert archive.read_bytes() == original_bytes
    assert (dest / "folder" / "alpha.txt").read_bytes() == b"Hello stored world!" * 20
    assert (dest / "beta.bin").read_bytes() == bytes(range(256)) * 40


def test_safe_mode_selective_extraction(tmp_path: Path) -> None:
    archive = tmp_path / "select.zip"
    dest = tmp_path / "out"
    make_standard_zip(
        archive,
        [
            ("keep.txt", b"keep me", zipfile.ZIP_DEFLATED),
            ("skip.txt", b"skip me", zipfile.ZIP_DEFLATED),
        ],
    )
    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
    )
    result = engine.extract_safe(archive, dest, selected_names={"keep.txt"})
    assert result.extracted_files == 1
    assert (dest / "keep.txt").read_bytes() == b"keep me"
    assert not (dest / "skip.txt").exists()


def test_safe_mode_refuses_overwrite(tmp_path: Path) -> None:
    archive = tmp_path / "dup.zip"
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "note.txt").write_bytes(b"existing")
    make_standard_zip(archive, [("note.txt", b"new", zipfile.ZIP_STORED)])

    engine = TightSpaceEngine(
        safety_margin_bytes=0,
        free_space_provider=lambda _p: 10 * 1024 * 1024,
    )
    with pytest.raises(PathValidationError, match="overwrite"):
        engine.extract_safe(archive, dest)
    assert (dest / "note.txt").read_bytes() == b"existing"
