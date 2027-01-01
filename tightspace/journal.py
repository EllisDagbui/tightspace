"""Immutable base journal manifest + append-only fsynced state log (O(N) writes)."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from .constants import (
    JOURNAL_LOG_SUFFIX,
    JOURNAL_SUFFIX,
    JOURNAL_TMP_SUFFIX,
    JOURNAL_VERSION,
    PREFIX_FINGERPRINT_BYTES,
)
from .exceptions import JournalError
from .models import EntryRecord, EntryState, JournalData
from .validation import fsync_directory


def default_journal_path(archive_path: Path) -> Path:
    """Return the companion base journal manifest path for an archive."""
    return archive_path.parent / f"{archive_path.name}{JOURNAL_SUFFIX}"


def default_journal_log_path(journal_path: Path) -> Path:
    """Return the companion append-only state log path for a journal manifest."""
    return journal_path.parent / f"{journal_path.name}{JOURNAL_LOG_SUFFIX}"


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def compute_prefix_fingerprint(
    stream: BinaryIO,
    initial_size: int,
    first_entry_offset: int | None = None,
) -> tuple[int, str]:
    """Hash a stable prefix of the archive to verify identity across truncation."""
    sample_len = min(PREFIX_FINGERPRINT_BYTES, initial_size)
    if first_entry_offset is not None and first_entry_offset > 0:
        sample_len = min(sample_len, first_entry_offset)
    # Even when the first entry starts at offset 0, its local header sits at 0
    # and stays untouched until the very last truncation step.
    if sample_len <= 0 and initial_size > 0:
        sample_len = min(30, initial_size)

    stream.seek(0)
    data = stream.read(sample_len)
    if len(data) != sample_len:
        raise JournalError("Failed to read archive prefix for fingerprinting.")
    return sample_len, hashlib.sha256(data).hexdigest()


def create_journal(
    *,
    archive_path: Path,
    archive_volume_id: str,
    dest_dir: Path,
    dest_volume_id: str,
    initial_archive_size: int,
    prefix_fingerprint_len: int,
    prefix_fingerprint_sha256: str,
    safety_margin_bytes: int,
    entries_desc: list[EntryRecord],
) -> JournalData:
    """Build a fresh JournalData record before the ZIP is ever modified."""
    now = utc_now_iso()
    total_extracted = sum(entry.file_size for entry in entries_desc if not entry.is_dir)
    return JournalData(
        version=JOURNAL_VERSION,
        archive_path=str(archive_path.resolve()),
        archive_name=archive_path.name,
        archive_volume_id=archive_volume_id,
        dest_dir=str(dest_dir.resolve()),
        dest_volume_id=dest_volume_id,
        initial_archive_size=initial_archive_size,
        prefix_fingerprint_len=prefix_fingerprint_len,
        prefix_fingerprint_sha256=prefix_fingerprint_sha256,
        total_extracted_bytes=total_extracted,
        total_reclaimed_bytes=0,
        created_at=now,
        updated_at=now,
        safety_margin_bytes=safety_margin_bytes,
        completed=False,
        entries=entries_desc,
    )


def save_journal_atomic(journal_path: Path, journal: JournalData) -> int:
    """Write base journal manifest JSON once atomically (tmp -> fsync -> os.replace).

    Returns number of bytes written to the manifest file.
    """
    journal.updated_at = utc_now_iso()
    tmp_path = journal_path.parent / f"{journal_path.name}{JOURNAL_TMP_SUFFIX}"
    payload = json.dumps(journal.to_dict(), separators=(",", ":")).encode("utf-8")

    try:
        with open(tmp_path, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, journal_path)
        fsync_directory(journal_path.parent)
    except OSError as exc:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise JournalError(f"Failed to save journal atomically: {exc}") from exc

    return len(payload)


class JournalLogWriter:
    """Append-only NDJSON state log writer that fsyncs one small record per change."""

    def __init__(self, log_path: Path, *, truncate_to: int | None = None) -> None:
        self.log_path = log_path
        self._truncate_to = truncate_to
        self._fh: BinaryIO | None = None
        self.bytes_written: int = 0

    def __enter__(self) -> JournalLogWriter:
        is_new = not self.log_path.exists()
        try:
            if not is_new and self._truncate_to is not None:
                with open(self.log_path, "r+b") as repair_fh:
                    repair_fh.seek(0, os.SEEK_END)
                    if repair_fh.tell() > self._truncate_to:
                        repair_fh.truncate(self._truncate_to)
                        repair_fh.flush()
                        os.fsync(repair_fh.fileno())
            self._fh = open(self.log_path, "ab", buffering=0)
            if is_new:
                fsync_directory(self.log_path.parent)
        except OSError as exc:
            raise JournalError(f"Cannot open journal state log {self.log_path}: {exc}") from exc
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
                os.fsync(self._fh.fileno())
            except OSError:
                pass
            finally:
                try:
                    self._fh.close()
                finally:
                    self._fh = None

    def _append_record(self, record: dict[str, Any]) -> int:
        if self._fh is None:
            raise JournalError("Journal state log is not open.")
        record["ts"] = utc_now_iso()
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self._fh.write(line)
            self._fh.flush()
            os.fsync(self._fh.fileno())
        except OSError as exc:
            raise JournalError(f"Failed to append journal log record: {exc}") from exc
        self.bytes_written += len(line)
        return len(line)

    def record_part_created(self, entry_index: int, part_path: str) -> int:
        """Durably record an exclusively created temp file path before writing to it."""
        return self._append_record(
            {"op": "part", "i": entry_index, "p": part_path}
        )

    def record_part_cleared(self, entry_index: int) -> int:
        """Record that a temp file was renamed away or cleanly removed."""
        return self._append_record({"op": "part_clear", "i": entry_index})

    def record_state(
        self,
        entry_index: int,
        state: EntryState,
        *,
        part_path: str | None = None,
        total_reclaimed: int | None = None,
    ) -> int:
        """Append one compact fsynced state transition record."""
        rec: dict[str, Any] = {"op": "state", "i": entry_index, "s": state.value}
        if part_path is not None:
            rec["p"] = part_path
        if total_reclaimed is not None:
            rec["r"] = int(total_reclaimed)
        return self._append_record(rec)

    def record_completed(self, total_reclaimed: int) -> int:
        """Append final completion record after every entry reached truncated."""
        return self._append_record({"op": "complete", "r": int(total_reclaimed)})


def replay_journal_log(
    journal: JournalData,
    log_path: Path,
) -> int:
    """Replay append-only state log onto journal; safely ignore a half-written last line.

    Returns the byte offset of the end of the last complete valid record so callers
    can trim any partial crash tail before appending new records.
    """
    if not log_path.exists():
        return 0

    by_index: dict[int, EntryRecord] = {e.index: e for e in journal.entries}
    valid_end_offset = 0

    try:
        raw_bytes = log_path.read_bytes()
    except OSError as exc:
        raise JournalError(f"Cannot read journal state log {log_path}: {exc}") from exc

    if not raw_bytes:
        return 0

    raw_lines = raw_bytes.splitlines(keepends=True)
    last_idx = len(raw_lines) - 1
    cursor = 0

    for line_idx, raw_line in enumerate(raw_lines):
        is_last = line_idx == last_idx
        has_newline = raw_line.endswith(b"\n")

        # Skip pure empty lines only if newline-terminated.
        stripped = raw_line.strip()
        if not stripped:
            if has_newline:
                cursor += len(raw_line)
                valid_end_offset = cursor
            continue

        if not has_newline:
            if is_last:
                # Half-written trailing line from a crash: ignore safely.
                break
            raise JournalError(
                f"Corrupt journal state log line {line_idx + 1}: missing newline terminator."
            )

        try:
            rec = json.loads(raw_line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if is_last:
                # Torn/partial final line from a crash: ignore safely.
                break
            raise JournalError(
                f"Corrupt journal state log line {line_idx + 1}: {exc}"
            ) from exc

        if not isinstance(rec, dict) or "op" not in rec:
            if is_last:
                break
            raise JournalError(
                f"Invalid journal state log record on line {line_idx + 1}."
            )

        op = rec["op"]
        try:
            if op == "part":
                idx = int(rec["i"])
                if idx not in by_index:
                    raise KeyError(f"unknown entry index {idx}")
                by_index[idx].part_path = str(rec["p"])
            elif op == "part_clear":
                idx = int(rec["i"])
                if idx not in by_index:
                    raise KeyError(f"unknown entry index {idx}")
                by_index[idx].part_path = ""
            elif op == "state":
                idx = int(rec["i"])
                if idx not in by_index:
                    raise KeyError(f"unknown entry index {idx}")
                entry = by_index[idx]
                entry.state = EntryState(str(rec["s"]))
                if "p" in rec:
                    entry.part_path = str(rec["p"])
                if "r" in rec:
                    journal.total_reclaimed_bytes = int(rec["r"])
            elif op == "complete":
                journal.completed = True
                if "r" in rec:
                    journal.total_reclaimed_bytes = int(rec["r"])
            else:
                raise ValueError(f"unknown op {op!r}")
        except (KeyError, ValueError, TypeError) as exc:
            if is_last:
                break
            raise JournalError(
                f"Malformed journal state log record on line {line_idx + 1}: {exc}"
            ) from exc

        if "ts" in rec:
            journal.updated_at = str(rec["ts"])
        cursor += len(raw_line)
        valid_end_offset = cursor

    return valid_end_offset


def load_journal_with_offset(journal_path: Path) -> tuple[JournalData, int]:
    """Load base manifest JSON, replay its state log, and return (journal, valid_log_offset)."""
    if not journal_path.exists():
        raise JournalError(f"Journal file not found: {journal_path}")

    try:
        raw = journal_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise JournalError(f"Journal file is unreadable or corrupt: {exc}") from exc

    if not isinstance(data, dict):
        raise JournalError("Journal root must be a JSON object.")

    version = data.get("version")
    if version != JOURNAL_VERSION:
        raise JournalError(
            f"Unsupported journal version {version!r} (expected {JOURNAL_VERSION})."
        )

    try:
        journal = JournalData.from_dict(data)
    except (KeyError, ValueError, TypeError) as exc:
        raise JournalError(f"Journal schema is invalid: {exc}") from exc

    if not journal.entries:
        raise JournalError("Journal contains no entries.")

    # Verify descending header_offset order required by the space-saver algorithm.
    offsets = [entry.header_offset for entry in journal.entries]
    if offsets != sorted(offsets, reverse=True):
        raise JournalError("Journal entries are not ordered by descending header_offset.")

    log_path = default_journal_log_path(journal_path)
    valid_offset = replay_journal_log(journal, log_path)
    return journal, valid_offset


def load_journal(journal_path: Path) -> JournalData:
    """Read base manifest and replay its append-only state log."""
    journal, _offset = load_journal_with_offset(journal_path)
    return journal


def verify_resume_identity(
    journal: JournalData,
    archive_path: Path,
    dest_dir: Path,
    archive_volume_id: str,
    dest_volume_id: str,
    stream: BinaryIO,
) -> None:
    """Confirm the archive and destination folder match the saved journal."""
    if os.path.normcase(str(archive_path.resolve())) != os.path.normcase(
        journal.archive_path
    ):
        raise JournalError(
            f"Archive path does not match journal "
            f"({archive_path.resolve()} != {journal.archive_path})."
        )

    if os.path.normcase(str(dest_dir.resolve())) != os.path.normcase(journal.dest_dir):
        raise JournalError(
            f"Destination folder does not match journal "
            f"({dest_dir.resolve()} != {journal.dest_dir})."
        )

    if archive_volume_id != journal.archive_volume_id:
        raise JournalError(
            "Archive volume no longer matches the volume recorded in the journal."
        )

    if dest_volume_id != journal.dest_volume_id:
        raise JournalError(
            "Destination volume no longer matches the volume recorded in the journal."
        )

    stream.seek(0, os.SEEK_END)
    current_size = stream.tell()
    if current_size > journal.initial_archive_size:
        raise JournalError(
            f"Archive grew larger ({current_size} B) than recorded initial size "
            f"({journal.initial_archive_size} B); refusing to resume."
        )

    # Confirm intact prefix bytes if the archive hasn't been truncated inside them.
    if current_size >= journal.prefix_fingerprint_len and journal.prefix_fingerprint_len > 0:
        stream.seek(0)
        prefix_bytes = stream.read(journal.prefix_fingerprint_len)
        digest = hashlib.sha256(prefix_bytes).hexdigest()
        if digest != journal.prefix_fingerprint_sha256:
            raise JournalError(
                "Archive prefix fingerprint mismatch — this is not the same ZIP file."
            )

    # Also verify the local header hash of every remaining entry whose header is intact.
    for entry in journal.entries:
        header_len = entry.data_offset - entry.header_offset
        if (
            entry.local_header_sha256
            and entry.header_offset >= 0
            and entry.data_offset <= current_size
            and header_len >= 30
        ):
            stream.seek(entry.header_offset)
            header_bytes = stream.read(header_len)
            if hashlib.sha256(header_bytes).hexdigest() != entry.local_header_sha256:
                raise JournalError(
                    f"Local file header fingerprint mismatch for entry {entry.name!r}."
                )
