"""Core constants for TightSpace extraction engine."""

from __future__ import annotations

import zipfile

# Default free-space safety margin kept available during space-saver mode.
DEFAULT_SAFETY_MARGIN_BYTES: int = 500 * 1024 * 1024  # 500 MB

# Stream chunk size for reading compressed payloads and writing extracted output.
CHUNK_SIZE: int = 1024 * 1024  # 1 MiB

# Supported ZIP compression methods: Stored (0), Deflate (8), and Zstandard (93).
ZIP_ZSTD: int = 93
SUPPORTED_METHODS: frozenset[int] = frozenset(
    {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, ZIP_ZSTD}
)

# File suffixes used for base journal manifest, append-only state log, and temp files.
JOURNAL_SUFFIX: str = ".tightspace-journal.json"
JOURNAL_TMP_SUFFIX: str = ".tightspace-journal.tmp"
JOURNAL_LOG_SUFFIX: str = ".log"
TEMP_FILE_PREFIX: str = ".ts-"
TEMP_FILE_SUFFIX: str = ".tmp"

# Current journal schema version (v2 = immutable manifest + append-only NDJSON log).
JOURNAL_VERSION: int = 2

# ZIP format signatures and constants.
LOCAL_FILE_HEADER_SIG: bytes = b"PK\x03\x04"
DATA_DESCRIPTOR_SIG: bytes = b"PK\x07\x08"
CENTRAL_DIR_SIG: bytes = b"PK\x01\x02"
EOCD_SIG: bytes = b"PK\x05\x06"
ZIP64_EOCD_SIG: bytes = b"PK\x06\x06"
ZIP64_EOCD_LOCATOR_SIG: bytes = b"PK\x06\x07"

FLAG_ENCRYPTED: int = 0x0001
FLAG_DATA_DESCRIPTOR: int = 0x0008
FLAG_STRONG_ENCRYPTED: int = 0x0040
FLAG_UTF8: int = 0x0800

# Bytes sampled from the beginning of the archive for resume identity checks.
PREFIX_FINGERPRINT_BYTES: int = 4096

# Reserved Windows device names (case-insensitive, checked before first dot).
WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

# Characters forbidden in Windows path segments (includes ':' to block ADS).
WINDOWS_INVALID_CHARS: frozenset[str] = frozenset('<>:"|?*')
