"""Helper builders for generating small valid, ZIP64, corrupt, and malicious ZIPs."""

from __future__ import annotations

import struct
import zipfile
import zlib
from pathlib import Path


def make_standard_zip(
    zip_path: Path,
    entries: list[tuple[str, bytes | None, int]],
    *,
    allow_zip64: bool = True,
) -> Path:
    """Create a ZIP from (arcname, payload_or_None_for_dir, compress_type) tuples."""
    with zipfile.ZipFile(zip_path, "w", allowZip64=allow_zip64) as zf:
        for arcname, payload, method in entries:
            if payload is None:
                info = zipfile.ZipInfo(arcname if arcname.endswith("/") else f"{arcname}/")
                info.external_attr = 0o040755 << 16
                zf.writestr(info, b"")
            else:
                info = zipfile.ZipInfo(arcname)
                info.compress_type = method
                info.external_attr = 0o100644 << 16
                zf.writestr(info, payload, compress_type=method)
    return zip_path


def make_zip64_zip(zip_path: Path, files: dict[str, bytes]) -> Path:
    """Build a genuine ZIP64-formatted archive with ZIP64 EOCD and locator records."""
    local_parts: list[bytes] = []
    cd_parts: list[bytes] = []
    offset = 0

    for name, data in files.items():
        name_bytes = name.encode("utf-8")
        crc = zlib.crc32(data) & 0xFFFFFFFF
        compressor = zlib.compressobj(level=6, wbits=-15)
        comp = compressor.compress(data) + compressor.flush()
        comp_size = len(comp)
        uncomp_size = len(data)

        # Put ZIP64 extra field (tag 0x0001) on local header using sentinel sizes.
        z64_lfh_extra = struct.pack("<HHQQ", 0x0001, 16, uncomp_size, comp_size)
        lfh = (
            struct.pack(
                "<4sHHHHHIIIHH",
                b"PK\x03\x04",
                45,
                0x0800,
                zipfile.ZIP_DEFLATED,
                0,
                0,
                crc,
                0xFFFFFFFF,
                0xFFFFFFFF,
                len(name_bytes),
                len(z64_lfh_extra),
            )
            + name_bytes
            + z64_lfh_extra
        )
        local_parts.append(lfh + comp)

        z64_cd_extra = struct.pack("<HHQQQ", 0x0001, 24, uncomp_size, comp_size, offset)
        cd = (
            struct.pack(
                "<4sHHHHHHIIIHHHHHII",
                b"PK\x01\x02",
                45,
                45,
                0x0800,
                zipfile.ZIP_DEFLATED,
                0,
                0,
                crc,
                0xFFFFFFFF,
                0xFFFFFFFF,
                len(name_bytes),
                len(z64_cd_extra),
                0,
                0,
                0,
                0o100644 << 16,
                0xFFFFFFFF,
            )
            + name_bytes
            + z64_cd_extra
        )
        cd_parts.append(cd)
        offset += len(lfh) + len(comp)

    cd_offset = offset
    cd_blob = b"".join(cd_parts)
    cd_size = len(cd_blob)
    z64_eocd_offset = cd_offset + cd_size

    z64_eocd = struct.pack(
        "<4sQHHIIQQQQ",
        b"PK\x06\x06",
        44,
        45,
        45,
        0,
        0,
        len(files),
        len(files),
        cd_size,
        cd_offset,
    )
    z64_locator = struct.pack(
        "<4sIQI",
        b"PK\x06\x07",
        0,
        z64_eocd_offset,
        1,
    )
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        len(files),
        len(files),
        0xFFFFFFFF,
        0xFFFFFFFF,
        0,
    )
    zip_path.write_bytes(b"".join(local_parts) + cd_blob + z64_eocd + z64_locator + eocd)
    return zip_path


def make_zip_with_data_descriptor(zip_path: Path, files: dict[str, bytes]) -> Path:
    """Create a ZIP using flag bit 3 (0x08) and trailing PK\\x07\\x08 data descriptors."""
    local_parts: list[bytes] = []
    cd_parts: list[bytes] = []
    offset = 0

    for name, data in files.items():
        name_bytes = name.encode("utf-8")
        crc = zlib.crc32(data) & 0xFFFFFFFF
        compressor = zlib.compressobj(level=6, wbits=-15)
        comp = compressor.compress(data) + compressor.flush()
        lfh = (
            struct.pack(
                "<4sHHHHHIIIHH",
                b"PK\x03\x04",
                20,
                0x0808,  # UTF-8 + data descriptor
                zipfile.ZIP_DEFLATED,
                0,
                0,
                0,
                0,
                0,
                len(name_bytes),
                0,
            )
            + name_bytes
        )
        dd = struct.pack("<4sIII", b"PK\x07\x08", crc, len(comp), len(data))
        local_parts.append(lfh + comp + dd)

        cd = (
            struct.pack(
                "<4sHHHHHHIIIHHHHHII",
                b"PK\x01\x02",
                20,
                20,
                0x0808,
                zipfile.ZIP_DEFLATED,
                0,
                0,
                crc,
                len(comp),
                len(data),
                len(name_bytes),
                0,
                0,
                0,
                0,
                0o100644 << 16,
                offset,
            )
            + name_bytes
        )
        cd_parts.append(cd)
        offset += len(lfh) + len(comp) + len(dd)

    cd_blob = b"".join(cd_parts)
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        len(files),
        len(files),
        len(cd_blob),
        offset,
        0,
    )
    zip_path.write_bytes(b"".join(local_parts) + cd_blob + eocd)
    return zip_path


def make_single_raw_zip(
    zip_path: Path,
    name: str,
    payload: bytes,
    *,
    flags: int = 0,
    method: int = zipfile.ZIP_STORED,
    crc_override: int | None = None,
    disk_num: int = 0,
    external_attr: int = 0o100644 << 16,
) -> Path:
    """Create a minimal single-entry ZIP with controllable headers for negative tests."""
    name_bytes = name.encode("utf-8")
    crc = crc_override if crc_override is not None else (zlib.crc32(payload) & 0xFFFFFFFF)
    comp = payload
    lfh = (
        struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04",
            20,
            flags,
            method,
            0,
            0,
            crc,
            len(comp),
            len(payload),
            len(name_bytes),
            0,
        )
        + name_bytes
    )
    cd = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02",
            20,
            20,
            flags,
            method,
            0,
            0,
            crc,
            len(comp),
            len(payload),
            len(name_bytes),
            0,
            0,
            disk_num,
            0,
            external_attr,
            0,
        )
        + name_bytes
    )
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        disk_num,
        disk_num,
        1,
        1,
        len(cd),
        len(lfh) + len(comp),
        0,
    )
    zip_path.write_bytes(lfh + comp + cd + eocd)
    return zip_path


def make_overlapping_zip(zip_path: Path) -> Path:
    """Create a ZIP where two central-directory entries overlap in local byte range."""
    data_a = b"A" * 64
    data_b = b"B" * 32
    name_a = b"alpha.bin"
    name_b = b"beta.bin"

    lfh_a = (
        struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04",
            20,
            0,
            0,
            0,
            0,
            zlib.crc32(data_a) & 0xFFFFFFFF,
            len(data_a),
            len(data_a),
            len(name_a),
            0,
        )
        + name_a
    )
    # Place beta's local header inside alpha's payload region.
    lfh_b = (
        struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04",
            20,
            0,
            0,
            0,
            0,
            zlib.crc32(data_b) & 0xFFFFFFFF,
            len(data_b),
            len(data_b),
            len(name_b),
            0,
        )
        + name_b
    )
    body = lfh_a + data_a
    overlap_offset = len(lfh_a) + 8
    # Splice lfh_b signature cleanly at overlap_offset so both parse as valid headers.
    body = body[:overlap_offset] + lfh_b + data_b

    cd_a = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02",
            20,
            20,
            0,
            0,
            0,
            0,
            zlib.crc32(data_a) & 0xFFFFFFFF,
            len(data_a),
            len(data_a),
            len(name_a),
            0,
            0,
            0,
            0,
            0o100644 << 16,
            0,
        )
        + name_a
    )
    cd_b = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02",
            20,
            20,
            0,
            0,
            0,
            0,
            zlib.crc32(data_b) & 0xFFFFFFFF,
            len(data_b),
            len(data_b),
            len(name_b),
            0,
            0,
            0,
            0,
            0o100644 << 16,
            overlap_offset,
        )
        + name_b
    )
    cd = cd_a + cd_b
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        2,
        2,
        len(cd),
        len(body),
        0,
    )
    zip_path.write_bytes(body + cd + eocd)
    return zip_path


def make_zstd_zip(
    zip_path: Path,
    entries: list[tuple[str, bytes | None, int]],
    *,
    raw_compressed_overrides: dict[str, bytes] | None = None,
    crc_overrides: dict[str, int] | None = None,
    file_size_overrides: dict[str, int] | None = None,
    lfh_method_overrides: dict[str, int] | None = None,
    zstd_level: int = 3,
    force_zip64: bool = False,
) -> Path:
    """Build a ZIP archive that can contain compression method 93 (Zstandard) entries.

    Python 3.11's zipfile cannot write method 93 entries, so headers are emitted directly.
    `entries` is a list of (arcname, payload_or_None_for_dir, compress_method).
    """
    import zstandard

    raw_overrides = raw_compressed_overrides or {}
    crc_ov = crc_overrides or {}
    size_ov = file_size_overrides or {}
    lfh_ov = lfh_method_overrides or {}

    compressor = zstandard.ZstdCompressor(level=zstd_level)
    local_parts: list[bytes] = []
    cd_parts: list[bytes] = []
    offset = 0

    for arcname, payload, method in entries:
        is_dir = payload is None
        final_name = (
            arcname if (not is_dir or arcname.endswith("/")) else f"{arcname}/"
        )
        name_bytes = final_name.encode("utf-8")

        if is_dir:
            comp = b""
            uncomp_size = 0
            crc = 0
            cd_method = zipfile.ZIP_STORED
            ext_attr = 0o040755 << 16
        else:
            raw = payload
            uncomp_size = size_ov.get(arcname, len(raw))
            crc = crc_ov.get(arcname, zlib.crc32(raw) & 0xFFFFFFFF)
            cd_method = method
            ext_attr = 0o100644 << 16

            if arcname in raw_overrides:
                comp = raw_overrides[arcname]
            elif method == zipfile.ZIP_STORED:
                comp = raw
            elif method == zipfile.ZIP_DEFLATED:
                dc = zlib.compressobj(level=6, wbits=-15)
                comp = dc.compress(raw) + dc.flush()
            elif method == 93:
                comp = compressor.compress(raw)
            else:
                raise ValueError(f"Unsupported test helper method: {method}")

        comp_size = len(comp)
        lfh_method = lfh_ov.get(arcname, cd_method)
        ver_needed = 63 if cd_method == 93 or force_zip64 else 20
        ver_needed = max(ver_needed, 45) if force_zip64 else ver_needed

        if force_zip64:
            z64_lfh_extra = struct.pack("<HHQQ", 0x0001, 16, uncomp_size, comp_size)
            lfh_comp_field = 0xFFFFFFFF
            lfh_uncomp_field = 0xFFFFFFFF
            z64_cd_extra = struct.pack(
                "<HHQQQ", 0x0001, 24, uncomp_size, comp_size, offset
            )
            cd_comp_field = 0xFFFFFFFF
            cd_uncomp_field = 0xFFFFFFFF
            cd_offset_field = 0xFFFFFFFF
        else:
            z64_lfh_extra = b""
            lfh_comp_field = comp_size
            lfh_uncomp_field = uncomp_size
            z64_cd_extra = b""
            cd_comp_field = comp_size
            cd_uncomp_field = uncomp_size
            cd_offset_field = offset

        lfh = (
            struct.pack(
                "<4sHHHHHIIIHH",
                b"PK\x03\x04",
                ver_needed,
                0x0800,
                lfh_method,
                0,
                0,
                crc,
                lfh_comp_field,
                lfh_uncomp_field,
                len(name_bytes),
                len(z64_lfh_extra),
            )
            + name_bytes
            + z64_lfh_extra
        )
        local_parts.append(lfh + comp)

        cd = (
            struct.pack(
                "<4sHHHHHHIIIHHHHHII",
                b"PK\x01\x02",
                ver_needed,
                ver_needed,
                0x0800,
                cd_method,
                0,
                0,
                crc,
                cd_comp_field,
                cd_uncomp_field,
                len(name_bytes),
                len(z64_cd_extra),
                0,
                0,
                0,
                ext_attr,
                cd_offset_field,
            )
            + name_bytes
            + z64_cd_extra
        )
        cd_parts.append(cd)
        offset += len(lfh) + comp_size

    cd_blob = b"".join(cd_parts)
    if force_zip64:
        z64_eocd_offset = offset + len(cd_blob)
        z64_eocd = struct.pack(
            "<4sQHHIIQQQQ",
            b"PK\x06\x06",
            44,
            45,
            45,
            0,
            0,
            len(entries),
            len(entries),
            len(cd_blob),
            offset,
        )
        z64_locator = struct.pack("<4sIQI", b"PK\x06\x07", 0, z64_eocd_offset, 1)
        eocd = struct.pack(
            "<4sHHHHIIH",
            b"PK\x05\x06",
            0,
            0,
            len(entries),
            len(entries),
            0xFFFFFFFF,
            0xFFFFFFFF,
            0,
        )
        zip_path.write_bytes(b"".join(local_parts) + cd_blob + z64_eocd + z64_locator + eocd)
    else:
        eocd = struct.pack(
            "<4sHHHHIIH",
            b"PK\x05\x06",
            0,
            0,
            len(entries),
            len(entries),
            len(cd_blob),
            offset,
            0,
        )
        zip_path.write_bytes(b"".join(local_parts) + cd_blob + eocd)
    return zip_path

