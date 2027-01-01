"""Path, Windows naming, symlink, duplicate, and conflict validation."""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath

from .constants import WINDOWS_INVALID_CHARS, WINDOWS_RESERVED_NAMES
from .exceptions import PathValidationError
from .models import EntryRecord


def is_symlink_or_special(external_attr: int) -> bool:
    """Return True if ZIP Unix mode bits indicate a symlink or special file."""
    unix_mode = (external_attr >> 16) & 0xFFFF
    if unix_mode == 0:
        return False
    file_type = stat.S_IFMT(unix_mode)
    if file_type == 0:
        return False
    return file_type not in (stat.S_IFREG, stat.S_IFDIR)


def is_dos_reparse_point(external_attr: int) -> bool:
    """Return True if DOS attributes include FILE_ATTRIBUTE_REPARSE_POINT (0x400)."""
    dos_attrs = external_attr & 0xFFFF
    return bool(dos_attrs & 0x0400)


def validate_entry_path(raw_name: str, external_attr: int = 0) -> tuple[str, bool]:
    """Validate an archive entry name and return (safe_rel_posix_path, is_dir).

    Blocks:
    - symlinks and special Unix nodes / DOS reparse points
    - null bytes and ASCII control characters
    - backslashes, absolute paths, drive-letter prefixes, UNC paths
    - '.' and '..' path traversal (Zip Slip)
    - Windows invalid chars (< > : " | ? *), including ':' for ADS
    - reserved Windows device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
    - trailing spaces or trailing periods in any segment
    """
    if is_symlink_or_special(external_attr):
        raise PathValidationError(f"Symlink or special file blocked: {raw_name!r}")

    if is_dos_reparse_point(external_attr):
        raise PathValidationError(f"Reparse point / junction blocked: {raw_name!r}")

    if not raw_name:
        raise PathValidationError("Archive contains an empty entry name.")

    if "\x00" in raw_name:
        raise PathValidationError(f"Null byte in entry name: {raw_name!r}")

    if any(ord(ch) < 32 for ch in raw_name):
        raise PathValidationError(f"Control character in entry name: {raw_name!r}")

    # Reject backslashes to prevent path separator confusion / Zip Slip on Windows.
    if "\\" in raw_name:
        raise PathValidationError(
            f"Backslash path separator blocked (unsafe on Windows): {raw_name!r}"
        )

    if raw_name.startswith("/"):
        raise PathValidationError(f"Absolute path blocked: {raw_name!r}")

    is_dir = raw_name.endswith("/")
    stripped = raw_name.rstrip("/")
    if not stripped:
        raise PathValidationError(f"Invalid root directory entry: {raw_name!r}")

    segments = stripped.split("/")
    for seg in segments:
        if not seg:
            raise PathValidationError(f"Empty path segment blocked: {raw_name!r}")
        if seg in (".", ".."):
            raise PathValidationError(f"Path traversal (Zip Slip) blocked: {raw_name!r}")
        if seg.endswith(" ") or seg.endswith("."):
            raise PathValidationError(
                f"Trailing space or period blocked in segment {seg!r}: {raw_name!r}"
            )
        if any(ch in WINDOWS_INVALID_CHARS for ch in seg):
            if ":" in seg:
                raise PathValidationError(
                    f"Colon / Alternate Data Stream blocked: {raw_name!r}"
                )
            raise PathValidationError(
                f"Invalid Windows character in segment {seg!r}: {raw_name!r}"
            )
        stem = seg.split(".", 1)[0].upper()
        if stem in WINDOWS_RESERVED_NAMES:
            raise PathValidationError(
                f"Reserved Windows device name {stem!r} blocked: {raw_name!r}"
            )

    safe_rel = "/".join(segments)
    # Extra defense in depth via PurePosixPath.
    parsed = PurePosixPath(safe_rel)
    if parsed.is_absolute() or ".." in parsed.parts:
        raise PathValidationError(f"Unsafe normalized path blocked: {raw_name!r}")

    return safe_rel, is_dir


def resolve_safe_destination(dest_dir: Path, safe_rel_path: str) -> Path:
    """Join dest_dir and safe_rel_path and assert containment inside dest_dir."""
    root = dest_dir.resolve()
    parts = safe_rel_path.split("/")
    candidate = root.joinpath(*parts)

    # Check lexical resolution without following non-existent targets.
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise PathValidationError(
            f"Destination escapes output directory: {safe_rel_path!r}"
        ) from exc

    # Ensure no existing parent component is a symlink escaping the target tree.
    current = root
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise PathValidationError(
                f"Refusing to traverse existing symlink in destination: {current}"
            )
    if candidate.is_symlink():
        raise PathValidationError(
            f"Refusing to target existing symlink in destination: {candidate}"
        )

    return candidate


def validate_entry_set(entries: list[EntryRecord], dest_dir: Path) -> None:
    """Validate cross-entry uniqueness, file/folder conflicts, and existing files."""
    seen_files: dict[str, str] = {}
    seen_dirs: dict[str, str] = {}
    implicit_dirs: dict[str, str] = {}

    for entry in entries:
        key = entry.safe_rel_path.casefold()
        parts = entry.safe_rel_path.split("/")

        # Register ancestor directories required by this entry.
        for depth in range(1, len(parts)):
            parent_rel = "/".join(parts[:depth])
            parent_key = parent_rel.casefold()
            if parent_key in seen_files:
                raise PathValidationError(
                    f"File/folder conflict: {seen_files[parent_key]!r} vs {entry.name!r}"
                )
            implicit_dirs.setdefault(parent_key, parent_rel)

        if entry.is_dir:
            if key in seen_files:
                raise PathValidationError(
                    f"File/folder conflict: {seen_files[key]!r} vs {entry.name!r}"
                )
            if key in seen_dirs:
                raise PathValidationError(
                    f"Case-insensitive duplicate directory: {seen_dirs[key]!r} vs {entry.name!r}"
                )
            seen_dirs[key] = entry.name
        else:
            if key in seen_files:
                raise PathValidationError(
                    f"Case-insensitive duplicate file: {seen_files[key]!r} vs {entry.name!r}"
                )
            if key in seen_dirs or key in implicit_dirs:
                conflict = seen_dirs.get(key) or implicit_dirs.get(key)
                raise PathValidationError(
                    f"File/folder conflict: {entry.name!r} vs directory {conflict!r}"
                )
            seen_files[key] = entry.name

        target = resolve_safe_destination(dest_dir, entry.safe_rel_path)

        # Ensure existing files are never overwritten and parent dirs aren't files.
        parent = dest_dir.resolve()
        for part in parts[:-1]:
            parent = parent / part
            if parent.exists() and not parent.is_dir():
                raise PathValidationError(
                    f"Destination path conflict: {parent} exists as a file."
                )

        if entry.is_dir:
            if target.exists() and not target.is_dir():
                raise PathValidationError(
                    f"Destination conflict: {target} already exists as a file."
                )
        else:
            if target.exists():
                raise PathValidationError(
                    f"Refusing to overwrite existing destination path: {target}"
                )


def atomic_rename_no_overwrite(src: Path, dst: Path) -> None:
    """Atomically move src to dst, failing if dst already exists."""
    if dst.exists():
        raise PathValidationError(f"Refusing to overwrite existing file: {dst}")

    if os.name == "nt":
        # On Windows, os.rename fails with FileExistsError if dst exists.
        os.rename(src, dst)
    else:
        # On POSIX, hard-link + unlink never overwrites an existing dst.
        os.link(src, dst)
        os.unlink(src)


def fsync_directory(directory: Path) -> None:
    """Flush directory entry metadata where supported (POSIX)."""
    if os.name == "nt":
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        # Some virtual filesystems do not support fsync on directories.
        pass
