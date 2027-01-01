"""Low-level ZIP/ZIP64 reader, local file header parser, and layout safety checks."""

from __future__ import annotations

import hashlib
import os
import struct
import zipfile
from pathlib import Path
from typing import BinaryIO

from .constants import (
    DATA_DESCRIPTOR_SIG,
    EOCD_SIG,
    FLAG_DATA_DESCRIPTOR,
    FLAG_ENCRYPTED,
    FLAG_STRONG_ENCRYPTED,
    LOCAL_FILE_HEADER_SIG,
    SUPPORTED_METHODS,
    ZIP64_EOCD_LOCATOR_SIG,
    ZIP64_EOCD_SIG,
)
from .exceptions import ArchiveFormatError
from .models import EntryRecord
from .validation import validate_entry_path

_LFH_STRUCT = struct.Struct("<4sHHHHHIIIHH")
_EOCD_STRUCT = struct.Struct("<4sHHHHIIH")
_ZIP64_LOCATOR_STRUCT = struct.Struct("<4sIQI")
_ZIP64_EOCD_STRUCT = struct.Struct("<4sQHHIIQQQQ")


def find_central_directory_info(stream: BinaryIO, archive_size: int) -> tuple[int, bool]:
    """Locate the Central Directory offset and verify single-disk archive.

    Returns (central_dir_offset, is_zip64). Refuses split / multi-disk ZIPs.
    """
    if archive_size < 22:
        raise ArchiveFormatError("File is too small to be a valid ZIP archive.")

    search_size = min(archive_size, 65535 + 22)
    stream.seek(archive_size - search_size)
    tail = stream.read(search_size)

    eocd_rel = tail.rfind(EOCD_SIG)
    if eocd_rel < 0:
        raise ArchiveFormatError("End of Central Directory (EOCD) record not found.")

    eocd_abs = archive_size - search_size + eocd_rel
    if eocd_rel + _EOCD_STRUCT.size > len(tail):
        raise ArchiveFormatError("Truncated End of Central Directory record.")

    (
        _sig,
        disk_num,
        cd_disk_num,
        disk_entries,
        total_entries,
        cd_size,
        cd_offset,
        comment_len,
    ) = _EOCD_STRUCT.unpack_from(tail, eocd_rel)

    if eocd_abs + _EOCD_STRUCT.size + comment_len != archive_size:
        raise ArchiveFormatError(
            "Archive has unexpected trailing data after EOCD; truncation is unsafe."
        )

    # Check for ZIP64 locator immediately before the classic EOCD record.
    is_zip64 = False
    loc_offset = eocd_abs - _ZIP64_LOCATOR_STRUCT.size
    if loc_offset >= 0:
        stream.seek(loc_offset)
        loc_data = stream.read(_ZIP64_LOCATOR_STRUCT.size)
        if len(loc_data) == _ZIP64_LOCATOR_STRUCT.size and loc_data.startswith(
            ZIP64_EOCD_LOCATOR_SIG
        ):
            is_zip64 = True
            _loc_sig, z64_disk, z64_eocd_offset, total_disks = _ZIP64_LOCATOR_STRUCT.unpack(
                loc_data
            )
            if total_disks != 1 or z64_disk != 0:
                raise ArchiveFormatError(
                    "Split or multi-disk ZIP64 archives are not supported."
                )
            if z64_eocd_offset + _ZIP64_EOCD_STRUCT.size > loc_offset:
                raise ArchiveFormatError("ZIP64 EOCD offset is invalid.")

            stream.seek(z64_eocd_offset)
            z64_data = stream.read(_ZIP64_EOCD_STRUCT.size)
            if not z64_data.startswith(ZIP64_EOCD_SIG):
                raise ArchiveFormatError("Invalid ZIP64 EOCD signature.")

            (
                _zsig,
                _zsize,
                _ver_made,
                _ver_needed,
                z_disk_num,
                z_cd_disk_num,
                z_disk_entries,
                z_total_entries,
                z_cd_size,
                z_cd_offset,
            ) = _ZIP64_EOCD_STRUCT.unpack(z64_data)

            if (
                z_disk_num != 0
                or z_cd_disk_num != 0
                or z_disk_entries != z_total_entries
            ):
                raise ArchiveFormatError(
                    "Split or multi-disk ZIP64 archives are not supported."
                )
            cd_offset = z_cd_offset
            cd_size = z_cd_size
            if cd_offset + cd_size > z64_eocd_offset:
                raise ArchiveFormatError(
                    "ZIP64 central directory overlaps ZIP64 EOCD record."
                )
            return cd_offset, True

    # Classic single-disk check.
    if disk_num != 0 or cd_disk_num != 0 or disk_entries != total_entries:
        raise ArchiveFormatError("Split or multi-disk ZIP archives are not supported.")

    if cd_offset == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        raise ArchiveFormatError(
            "Archive uses ZIP64 sentinel values without a valid ZIP64 EOCD locator."
        )

    if cd_offset + cd_size > eocd_abs:
        raise ArchiveFormatError(
            "Central directory extends past EOCD record; layout is unsafe."
        )

    return cd_offset, is_zip64


def parse_local_file_header(
    stream: BinaryIO,
    header_offset: int,
    archive_size: int,
    compressed_size: int,
    flags: int,
    entry_name: str,
    expected_method: int | None = None,
) -> tuple[int, int, str]:
    """Read a local file header to determine (data_offset, entry_end, header_sha256).

    Validates signature, bounds, encryption flags, compression method, and
    optional trailing data descriptor size.
    """
    if header_offset < 0 or header_offset + _LFH_STRUCT.size > archive_size:
        raise ArchiveFormatError(
            f"Local file header out of bounds for {entry_name!r} at {header_offset}."
        )

    stream.seek(header_offset)
    fixed = stream.read(_LFH_STRUCT.size)
    if len(fixed) != _LFH_STRUCT.size:
        raise ArchiveFormatError(f"Short read on local header for {entry_name!r}.")

    (
        sig,
        _ver_needed,
        lfh_flags,
        lfh_method,
        _mod_time,
        _mod_date,
        _crc,
        _comp_size,
        _uncomp_size,
        fname_len,
        extra_len,
    ) = _LFH_STRUCT.unpack(fixed)

    if sig != LOCAL_FILE_HEADER_SIG:
        raise ArchiveFormatError(
            f"Bad local file header signature for {entry_name!r} at offset {header_offset}."
        )

    if (lfh_flags & FLAG_ENCRYPTED) or (lfh_flags & FLAG_STRONG_ENCRYPTED):
        raise ArchiveFormatError(f"Encrypted entry is not supported: {entry_name!r}")

    if lfh_method not in SUPPORTED_METHODS:
        raise ArchiveFormatError(
            f"Unsupported compression method {lfh_method} in local header for {entry_name!r}."
        )

    if expected_method is not None and lfh_method != expected_method:
        raise ArchiveFormatError(
            f"Compression method mismatch for {entry_name!r}: "
            f"central directory says {expected_method}, local header says {lfh_method}."
        )

    variable_len = fname_len + extra_len
    header_len = _LFH_STRUCT.size + variable_len
    data_offset = header_offset + header_len
    if data_offset > archive_size:
        raise ArchiveFormatError(
            f"Local file header metadata overflows archive for {entry_name!r}."
        )

    variable = stream.read(variable_len)
    if len(variable) != variable_len:
        raise ArchiveFormatError(f"Short read on local header fields for {entry_name!r}.")

    header_sha256 = hashlib.sha256(fixed + variable).hexdigest()

    entry_end = data_offset + compressed_size
    if entry_end > archive_size:
        raise ArchiveFormatError(
            f"Compressed data overflows archive for {entry_name!r}."
        )

    # Account for optional data descriptor when flag bit 3 (0x08) is set.
    if (flags & FLAG_DATA_DESCRIPTOR) or (lfh_flags & FLAG_DATA_DESCRIPTOR):
        dd_peek_len = min(24, archive_size - entry_end)
        if dd_peek_len >= 12:
            stream.seek(entry_end)
            dd_bytes = stream.read(dd_peek_len)
            has_sig = dd_bytes.startswith(DATA_DESCRIPTOR_SIG)
            # Standard DD is 12 bytes (16 with signature); ZIP64 DD is 20 bytes (24 with sig).
            base = 4 if has_sig else 0
            if dd_peek_len >= base + 20:
                entry_end += base + 20
            elif dd_peek_len >= base + 12:
                entry_end += base + 12
        # Clamp strictly to archive_size only if exact remaining bytes match DD size.
        if entry_end > archive_size:
            raise ArchiveFormatError(
                f"Data descriptor overflows archive for {entry_name!r}."
            )

    return data_offset, entry_end, header_sha256


def read_archive_entries(
    archive_path: Path,
    *,
    selected_names: set[str] | None = None,
    validate_paths: bool = True,
    require_safe_layout: bool = True,
) -> tuple[list[EntryRecord], int, int, bool]:
    """Read ZIP/ZIP64 entries and verify layout safety for truncation.

    Returns (entries_sorted_by_offset_asc, archive_size, central_dir_offset, is_zip64).
    """
    if not archive_path.exists() or not archive_path.is_file():
        raise ArchiveFormatError(f"Archive file does not exist: {archive_path}")

    archive_size = archive_path.stat().st_size

    with open(archive_path, "rb") as stream:
        cd_offset, is_zip64 = find_central_directory_info(stream, archive_size)

        try:
            with zipfile.ZipFile(archive_path, mode="r", allowZip64=True) as zf:
                infos = zf.infolist()
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
            raise ArchiveFormatError(f"Cannot read ZIP archive: {exc}") from exc

        records: list[EntryRecord] = []
        for idx, info in enumerate(infos):
            if selected_names is not None and info.filename not in selected_names:
                continue

            if info.volume != 0:
                raise ArchiveFormatError(
                    f"Split archive entry on disk {info.volume} is not supported: "
                    f"{info.filename!r}"
                )

            if (info.flag_bits & FLAG_ENCRYPTED) or (
                info.flag_bits & FLAG_STRONG_ENCRYPTED
            ):
                raise ArchiveFormatError(
                    f"Encrypted ZIP entry is not supported: {info.filename!r}"
                )

            if info.compress_type not in SUPPORTED_METHODS:
                raise ArchiveFormatError(
                    f"Unsupported compression method ({info.compress_type}) for "
                    f"{info.filename!r}. Only Stored (0), Deflate (8), and "
                    "Zstandard (93) are supported."
                )

            if info.file_size < 0 or info.compress_size < 0:
                raise ArchiveFormatError(
                    f"Invalid negative size for entry {info.filename!r}."
                )

            if validate_paths:
                safe_rel, is_dir = validate_entry_path(info.filename, info.external_attr)
            else:
                is_dir = info.is_dir()
                safe_rel = info.filename.rstrip("/")

            if is_dir and info.compress_size != 0:
                raise ArchiveFormatError(
                    f"Directory entry unexpectedly contains data: {info.filename!r}"
                )

            data_offset, entry_end, header_sha256 = parse_local_file_header(
                stream=stream,
                header_offset=info.header_offset,
                archive_size=archive_size,
                compressed_size=info.compress_size,
                flags=info.flag_bits,
                entry_name=info.filename,
                expected_method=info.compress_type,
            )

            records.append(
                EntryRecord(
                    index=idx,
                    name=info.filename,
                    safe_rel_path=safe_rel,
                    is_dir=is_dir,
                    header_offset=info.header_offset,
                    data_offset=data_offset,
                    entry_end=entry_end,
                    compressed_size=info.compress_size,
                    file_size=info.file_size,
                    crc32=info.CRC & 0xFFFFFFFF,
                    method=info.compress_type,
                    flags=info.flag_bits,
                    external_attr=info.external_attr,
                    local_header_sha256=header_sha256,
                )
            )

    if not records:
        return [], archive_size, cd_offset, is_zip64

    records.sort(key=lambda rec: rec.header_offset)

    if require_safe_layout:
        validate_archive_layout(records, cd_offset, archive_size)

    return records, archive_size, cd_offset, is_zip64


def validate_archive_layout(
    entries_asc: list[EntryRecord],
    central_dir_offset: int,
    archive_size: int,
) -> None:
    """Reject overlapping entries, shared offsets, or entries past the central directory."""
    if not entries_asc:
        return

    prev: EntryRecord | None = None
    for entry in entries_asc:
        if entry.header_offset < 0:
            raise ArchiveFormatError(
                f"Negative header offset for entry {entry.name!r}."
            )
        if entry.entry_end > archive_size:
            raise ArchiveFormatError(
                f"Entry {entry.name!r} extends past end of archive."
            )
        if entry.header_offset >= central_dir_offset:
            raise ArchiveFormatError(
                f"Entry {entry.name!r} starts inside or after the central directory; "
                "truncation is unsafe."
            )
        if entry.entry_end > central_dir_offset:
            # Handle the exact case where a trailing non-ZIP64 data descriptor peek
            # overestimated by 8 bytes when it actually abuts the central directory.
            if (entry.flags & FLAG_DATA_DESCRIPTOR) and (
                entry.data_offset + entry.compressed_size <= central_dir_offset
            ):
                # Re-adjust conservatively to the exact central directory boundary.
                gap = central_dir_offset - (entry.data_offset + entry.compressed_size)
                if gap in (0, 12, 16, 20, 24):
                    entry.entry_end = central_dir_offset
                else:
                    raise ArchiveFormatError(
                        f"Entry {entry.name!r} data descriptor overlaps central directory."
                    )
            else:
                raise ArchiveFormatError(
                    f"Entry {entry.name!r} overlaps the central directory; "
                    "truncation is unsafe."
                )

        if prev is not None:
            if entry.header_offset == prev.header_offset:
                raise ArchiveFormatError(
                    f"Overlapping entries share offset {entry.header_offset}: "
                    f"{prev.name!r} and {entry.name!r}."
                )
            if prev.entry_end > entry.header_offset:
                # Same conservative adjustment if previous entry had a data descriptor.
                prev_raw_end = prev.data_offset + prev.compressed_size
                gap = entry.header_offset - prev_raw_end
                if (prev.flags & FLAG_DATA_DESCRIPTOR) and gap in (0, 12, 16, 20, 24):
                    prev.entry_end = entry.header_offset
                else:
                    raise ArchiveFormatError(
                        f"Overlapping ZIP entries detected: {prev.name!r} "
                        f"(ends at {prev.entry_end}) overlaps {entry.name!r} "
                        f"(starts at {entry.header_offset})."
                    )
        prev = entry


def read_local_data_offset(stream: BinaryIO, header_offset: int) -> int:
    """Re-read a local file header right before streaming to locate payload start."""
    stream.seek(header_offset)
    fixed = stream.read(_LFH_STRUCT.size)
    if len(fixed) != _LFH_STRUCT.size:
        raise ArchiveFormatError(
            f"Cannot read local file header at offset {header_offset}."
        )
    unpacked = _LFH_STRUCT.unpack(fixed)
    if unpacked[0] != LOCAL_FILE_HEADER_SIG:
        raise ArchiveFormatError(
            f"Invalid local file header signature at offset {header_offset}."
        )
    fname_len = unpacked[9]
    extra_len = unpacked[10]
    return header_offset + _LFH_STRUCT.size + fname_len + extra_len
