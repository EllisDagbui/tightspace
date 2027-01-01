"""TightSpace extraction engine (completely decoupled from any UI framework)."""

from __future__ import annotations

import os
import secrets
import time
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

import zstandard

from .constants import (
    CHUNK_SIZE,
    DEFAULT_SAFETY_MARGIN_BYTES,
    TEMP_FILE_PREFIX,
    TEMP_FILE_SUFFIX,
    ZIP_ZSTD,
)
from .exceptions import (
    ArchiveFormatError,
    IntegrityError,
    JournalError,
    PathValidationError,
    SpaceError,
    VolumeError,
)
from .journal import (
    JournalLogWriter,
    compute_prefix_fingerprint,
    create_journal,
    default_journal_log_path,
    default_journal_path,
    load_journal_with_offset,
    save_journal_atomic,
    verify_resume_identity,
)
from .locking import LockedArchiveHandle
from .models import (
    ArchiveInspection,
    EntryRecord,
    EntryState,
    ExtractionMode,
    ExtractionResult,
    JournalData,
    ProgressEvent,
    SimulationResult,
    SimulationStep,
)
from .validation import (
    atomic_rename_no_overwrite,
    fsync_directory,
    resolve_safe_destination,
    validate_entry_set,
)
from .volume import are_same_volume, get_free_space, get_volume_id
from .zip_format import read_archive_entries, read_local_data_offset

ProgressCallback = Callable[[ProgressEvent], None]
ControlFlag = Callable[[], bool]
# Optional hook invoked at exact crash points for deterministic crash/resume testing.
CrashHook = Callable[[str, EntryRecord], None]
TempNameFactory = Callable[[], str]


def _default_temp_name() -> str:
    """Return a short, unpredictable, Windows-safe temporary filename."""
    return f"{TEMP_FILE_PREFIX}{secrets.token_hex(12)}{TEMP_FILE_SUFFIX}"


def collect_reserved_names(entries: list[EntryRecord]) -> set[str]:
    """Collect casefolded basenames/segments for every entry in the archive."""
    reserved: set[str] = set()
    for entry in entries:
        for seg in entry.safe_rel_path.split("/"):
            if seg:
                reserved.add(seg.casefold())
        # Also include raw basename if different from normalized segment.
        raw_last = entry.name.rstrip("/").split("/")[-1]
        if raw_last:
            reserved.add(raw_last.casefold())
    return reserved


def create_exclusive_temp_file(
    parent_dir: Path,
    reserved_names_fold: set[str],
    *,
    name_factory: TempNameFactory = _default_temp_name,
    max_attempts: int = 128,
) -> tuple[Path, BinaryIO]:
    """Exclusively create a new temp file that cannot match any entry or existing file."""
    parent_dir.mkdir(parents=True, exist_ok=True)
    open_flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0)

    for _ in range(max_attempts):
        candidate_name = name_factory()
        if not candidate_name or "/" in candidate_name or "\\" in candidate_name:
            raise IntegrityError(f"Invalid temporary filename generated: {candidate_name!r}")
        if candidate_name.casefold() in reserved_names_fold:
            continue

        candidate_path = parent_dir / candidate_name
        try:
            fd = os.open(str(candidate_path), open_flags, 0o600)
        except FileExistsError:
            continue
        except OSError as exc:
            raise IntegrityError(
                f"Failed to create exclusive temporary file in {parent_dir}: {exc}"
            ) from exc

        try:
            fh = os.fdopen(fd, "wb")
        except OSError as exc:
            os.close(fd)
            try:
                candidate_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise IntegrityError(
                f"Failed to wrap exclusive temporary file handle: {exc}"
            ) from exc

        return candidate_path, fh

    raise IntegrityError(
        f"Could not allocate a collision-free temporary file after {max_attempts} attempts."
    )


def _resolve_recorded_part_path(dest: Path, recorded: str) -> Path | None:
    """Return a validated Path for a journal-recorded temp file strictly inside dest."""
    if not recorded:
        return None
    root = dest.resolve()
    candidate = Path(recorded).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _unlink_if_owned(path: Path | None, owned_temps: set[Path]) -> bool:
    """Delete path ONLY if it is tracked as owned by this session or the journal."""
    if path is None:
        return False
    resolved = path.resolve(strict=False)
    if resolved not in owned_temps:
        return False
    try:
        if resolved.exists() and resolved.is_file() and not resolved.is_symlink():
            resolved.unlink()
            owned_temps.discard(resolved)
            return True
    except OSError:
        return False
    owned_temps.discard(resolved)
    return False


class _BoundedReader:
    """Read-only wrapper that strictly forbids reading past `limit` bytes."""

    def __init__(self, stream: BinaryIO, limit: int) -> None:
        self._stream = stream
        self._remaining = max(0, limit)
        self.eof_hit = False

    @property
    def remaining(self) -> int:
        return self._remaining

    def read(self, size: int = -1) -> bytes:
        if self._remaining <= 0:
            return b""
        to_read = (
            self._remaining
            if size is None or size < 0
            else min(size, self._remaining)
        )
        data = self._stream.read(to_read)
        if not data:
            self.eof_hit = True
            return b""
        self._remaining -= len(data)
        return data

    def close(self) -> None:
        # Never close the underlying locked archive stream.
        return None


def _stream_entry_payload(
    stream: BinaryIO,
    entry: EntryRecord,
    *,
    chunk_size: int,
    writer: Callable[[bytes], None] | None = None,
) -> tuple[int, int]:
    """Stream compressed payload from locked archive handle, returning (size, crc32).

    Supports Stored (0), raw Deflate (8, wbits=-15), and Zstandard (93).
    Never reads past entry.compressed_size.
    """
    data_offset = read_local_data_offset(stream, entry.header_offset)
    if data_offset != entry.data_offset:
        raise IntegrityError(
            f"Local header data offset changed for {entry.name!r} "
            f"({data_offset} != {entry.data_offset})."
        )

    stream.seek(data_offset)
    remaining = entry.compressed_size
    bytes_written = 0
    running_crc = 0

    if entry.method == zipfile.ZIP_STORED:
        while remaining > 0:
            to_read = min(chunk_size, remaining)
            chunk = stream.read(to_read)
            if not chunk:
                raise IntegrityError(
                    f"Unexpected EOF while reading Stored entry {entry.name!r}."
                )
            remaining -= len(chunk)
            running_crc = zlib.crc32(chunk, running_crc)
            bytes_written += len(chunk)
            if writer is not None:
                writer(chunk)
    elif entry.method == zipfile.ZIP_DEFLATED:
        decompressor = zlib.decompressobj(wbits=-15)
        try:
            while remaining > 0:
                to_read = min(chunk_size, remaining)
                comp_chunk = stream.read(to_read)
                if not comp_chunk:
                    raise IntegrityError(
                        f"Unexpected EOF while reading Deflate entry {entry.name!r}."
                    )
                remaining -= len(comp_chunk)
                out_chunk = decompressor.decompress(comp_chunk)
                if out_chunk:
                    running_crc = zlib.crc32(out_chunk, running_crc)
                    bytes_written += len(out_chunk)
                    if bytes_written > entry.file_size:
                        raise IntegrityError(
                            f"Size mismatch for {entry.name!r}: "
                            f"decompressed output exceeded expected {entry.file_size} B."
                        )
                    if writer is not None:
                        writer(out_chunk)

            tail = decompressor.flush()
            if tail:
                running_crc = zlib.crc32(tail, running_crc)
                bytes_written += len(tail)
                if bytes_written > entry.file_size:
                    raise IntegrityError(
                        f"Size mismatch for {entry.name!r}: "
                        f"decompressed output exceeded expected {entry.file_size} B."
                    )
                if writer is not None:
                    writer(tail)
        except zlib.error as exc:
            raise IntegrityError(
                f"Corrupt Deflate stream for {entry.name!r}: {exc}"
            ) from exc

        if not decompressor.eof:
            raise IntegrityError(
                f"Incomplete Deflate stream (missing EOF marker) for {entry.name!r}."
            )
    elif entry.method == ZIP_ZSTD:
        if entry.compressed_size <= 0:
            raise IntegrityError(
                f"Truncated Zstandard stream (empty compressed payload) for {entry.name!r}."
            )
        safe_chunk = max(1, chunk_size)
        bounded = _BoundedReader(stream, entry.compressed_size)
        dctx = zstandard.ZstdDecompressor()
        try:
            with dctx.stream_reader(
                bounded,
                read_size=safe_chunk,
                read_across_frames=True,
                closefd=False,
            ) as reader:
                while True:
                    out_chunk = reader.read(safe_chunk)
                    if not out_chunk:
                        break
                    running_crc = zlib.crc32(out_chunk, running_crc)
                    bytes_written += len(out_chunk)
                    if bytes_written > entry.file_size:
                        raise IntegrityError(
                            f"Size mismatch for {entry.name!r}: "
                            f"decompressed output exceeded expected {entry.file_size} B."
                        )
                    if writer is not None:
                        writer(out_chunk)
        except (zstandard.ZstdError, OSError) as exc:
            raise IntegrityError(
                f"Corrupt or truncated Zstandard stream for {entry.name!r}: {exc}"
            ) from exc

        if bounded.eof_hit:
            raise IntegrityError(
                f"Truncated Zstandard stream (unexpected EOF) for {entry.name!r}."
            )
        if bounded.remaining != 0:
            raise IntegrityError(
                f"Incomplete or malformed Zstandard stream for {entry.name!r}: "
                f"{bounded.remaining} unread compressed bytes."
            )
    else:
        raise ArchiveFormatError(
            f"Unsupported compression method {entry.method} for {entry.name!r}."
        )

    final_crc = running_crc & 0xFFFFFFFF
    if bytes_written != entry.file_size:
        raise IntegrityError(
            f"Size mismatch for {entry.name!r}: "
            f"expected {entry.file_size} B, got {bytes_written} B."
        )
    if final_crc != entry.crc32:
        raise IntegrityError(
            f"CRC32 mismatch for {entry.name!r}: "
            f"expected {entry.crc32:08x}, got {final_crc:08x}."
        )

    return bytes_written, final_crc


def verify_file_crc_and_size(
    path: Path, expected_size: int, expected_crc: int, chunk_size: int
) -> bool:
    """Return True if an existing file matches exact size and CRC32."""
    try:
        if not path.exists() or not path.is_file():
            return False
        if path.stat().st_size != expected_size:
            return False
        running_crc = 0
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                running_crc = zlib.crc32(chunk, running_crc)
        return (running_crc & 0xFFFFFFFF) == expected_crc
    except OSError:
        return False


def simulate_space_saver(
    entries_asc: list[EntryRecord],
    archive_size: int,
    initial_free_bytes: int,
    safety_margin_bytes: int,
) -> SimulationResult:
    """Dry-run the entire reverse-offset truncation schedule before touching disk."""
    entries_desc = sorted(entries_asc, key=lambda rec: rec.header_offset, reverse=True)
    extracted_total = sum(rec.file_size for rec in entries_desc if not rec.is_dir)

    sim_free = initial_free_bytes
    sim_archive_len = archive_size
    min_free = initial_free_bytes
    total_reclaimed = 0
    steps: list[SimulationStep] = []
    failing_entry: str | None = None
    max_shortfall = 0
    all_fit = True

    for entry in entries_desc:
        needed = 0 if entry.is_dir else entry.file_size
        free_during = sim_free - needed
        min_free = min(min_free, free_during)

        reclaimed = max(0, sim_archive_len - entry.header_offset)
        required_free = needed + safety_margin_bytes
        step_fits = sim_free >= required_free
        shortfall = max(0, required_free - sim_free)

        if not step_fits:
            all_fit = False
            if failing_entry is None:
                failing_entry = entry.name
            max_shortfall = max(max_shortfall, shortfall)

        free_after = free_during + reclaimed
        sim_archive_len = min(sim_archive_len, entry.header_offset)
        total_reclaimed += reclaimed

        steps.append(
            SimulationStep(
                entry_name=entry.name,
                header_offset=entry.header_offset,
                file_size=needed,
                free_before=sim_free,
                free_during_write=free_during,
                reclaimed_bytes=reclaimed,
                free_after=free_after,
                fits=step_fits,
                shortfall_bytes=shortfall,
            )
        )
        sim_free = free_after

    return SimulationResult(
        fits=all_fit,
        initial_free_bytes=initial_free_bytes,
        safety_margin_bytes=safety_margin_bytes,
        archive_size_bytes=archive_size,
        extracted_size_bytes=extracted_total,
        min_free_during_run_bytes=min_free,
        total_reclaimed_bytes=total_reclaimed,
        failing_entry=failing_entry,
        shortfall_bytes=max_shortfall,
        steps=steps,
    )


class TightSpaceEngine:
    """Core extraction engine supporting Safe mode, Space-Saver mode, and Resume."""

    def __init__(
        self,
        *,
        safety_margin_bytes: int = DEFAULT_SAFETY_MARGIN_BYTES,
        chunk_size: int = CHUNK_SIZE,
        free_space_provider: Callable[[Path], int] = get_free_space,
        volume_resolver: Callable[[Path], str] = get_volume_id,
        temp_name_factory: TempNameFactory = _default_temp_name,
    ) -> None:
        self.safety_margin_bytes = safety_margin_bytes
        self.chunk_size = chunk_size
        self.free_space_provider = free_space_provider
        self.volume_resolver = volume_resolver
        self.temp_name_factory = temp_name_factory

    def inspect_archive(
        self,
        archive_path: str | Path,
        dest_dir: str | Path | None = None,
    ) -> ArchiveInspection:
        """Inspect archive metadata, validate safety, and simulate space fit."""
        archive = Path(archive_path)
        dest = Path(dest_dir) if dest_dir is not None else None
        errors: list[str] = []
        entries: list[EntryRecord] = []
        archive_size = archive.stat().st_size if archive.exists() else 0
        cd_offset = 0
        is_zip64 = False

        try:
            entries, archive_size, cd_offset, is_zip64 = read_archive_entries(
                archive,
                validate_paths=True,
                require_safe_layout=True,
            )
        except Exception as exc:
            errors.append(str(exc))

        if dest is not None and not errors:
            try:
                validate_entry_set(entries, dest)
            except Exception as exc:
                errors.append(str(exc))

        extracted_size = sum(e.file_size for e in entries if not e.is_dir)
        file_count = sum(1 for e in entries if not e.is_dir)
        dir_count = sum(1 for e in entries if e.is_dir)

        free_space: int | None = None
        same_vol: bool | None = None
        safe_fits: bool | None = None
        sim: SimulationResult | None = None

        if dest is not None:
            try:
                free_space = self.free_space_provider(dest)
                safe_fits = free_space >= (extracted_size + self.safety_margin_bytes)
                if entries:
                    sim = simulate_space_saver(
                        entries_asc=entries,
                        archive_size=archive_size,
                        initial_free_bytes=free_space,
                        safety_margin_bytes=self.safety_margin_bytes,
                    )
            except Exception as exc:
                errors.append(f"Could not read free space: {exc}")

            try:
                same_vol, _a, _b = are_same_volume(
                    archive, dest, volume_resolver=self.volume_resolver
                )
            except Exception as exc:
                errors.append(f"Could not verify volume identity: {exc}")

        return ArchiveInspection(
            archive_path=str(archive),
            archive_size=archive_size,
            extracted_size=extracted_size,
            entry_count=len(entries),
            file_count=file_count,
            dir_count=dir_count,
            central_dir_offset=cd_offset,
            entries=entries,
            free_space_bytes=free_space,
            same_volume=same_vol,
            safe_mode_fits=safe_fits,
            space_saver_simulation=sim,
            validation_errors=errors,
            is_zip64=is_zip64,
        )

    def test_archive_integrity(
        self,
        archive_path: Path,
        entries: list[EntryRecord],
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        """Decompress and CRC32-check every entry without writing to disk."""
        total = len(entries)
        total_bytes = sum(e.file_size for e in entries if not e.is_dir)
        bytes_done = 0

        with open(archive_path, "rb") as stream:
            for idx, entry in enumerate(entries, start=1):
                if progress_cb is not None:
                    progress_cb(
                        ProgressEvent(
                            phase="verifying_archive",
                            message=f"Testing integrity ({idx}/{total}): {entry.name}",
                            current_file=entry.name,
                            completed_entries=idx - 1,
                            total_entries=total,
                            bytes_done=bytes_done,
                            bytes_total=total_bytes,
                        )
                    )
                if entry.is_dir:
                    continue
                written, _crc = _stream_entry_payload(
                    stream,
                    entry,
                    chunk_size=self.chunk_size,
                    writer=None,
                )
                bytes_done += written

        if progress_cb is not None:
            progress_cb(
                ProgressEvent(
                    phase="verifying_archive",
                    message="All archive entries passed decompression and CRC32 checks.",
                    completed_entries=total,
                    total_entries=total,
                    bytes_done=total_bytes,
                    bytes_total=total_bytes,
                )
            )

    def extract_safe(
        self,
        archive_path: str | Path,
        dest_dir: str | Path,
        *,
        selected_names: set[str] | None = None,
        progress_cb: ProgressCallback | None = None,
        should_stop: ControlFlag | None = None,
        wait_if_paused: ControlFlag | None = None,
    ) -> ExtractionResult:
        """Normal extraction: never modifies or deletes the source ZIP."""
        archive = Path(archive_path).resolve()
        dest = Path(dest_dir).resolve()
        dest.mkdir(parents=True, exist_ok=True)

        # Read full archive names so temp files cannot collide even with unselected entries.
        all_entries, _archive_size, _cd_offset, _is_zip64 = read_archive_entries(
            archive,
            selected_names=None,
            validate_paths=True,
            require_safe_layout=False,
        )
        reserved_names = collect_reserved_names(all_entries)

        if selected_names is not None:
            entries = [e for e in all_entries if e.name in selected_names]
        else:
            entries = all_entries

        validate_entry_set(entries, dest)

        total_bytes = sum(e.file_size for e in entries if not e.is_dir)
        free_now = self.free_space_provider(dest)
        if free_now < total_bytes:
            raise SpaceError(
                f"Not enough free space in safe mode: need {total_bytes} B, "
                f"have {free_now} B."
            )

        bytes_done = 0
        extracted_files = 0
        total_entries = len(entries)
        stopped = False
        owned_temps: set[Path] = set()

        with open(archive, "rb") as stream:
            for idx, entry in enumerate(entries):
                if wait_if_paused is not None:
                    while wait_if_paused():
                        if should_stop is not None and should_stop():
                            stopped = True
                            break
                        time.sleep(0.05)
                if stopped or (should_stop is not None and should_stop()):
                    stopped = True
                    break

                final_path = resolve_safe_destination(dest, entry.safe_rel_path)

                if progress_cb is not None:
                    progress_cb(
                        ProgressEvent(
                            phase="extracting",
                            message=f"Extracting {entry.name}",
                            current_file=entry.name,
                            completed_entries=idx,
                            total_entries=total_entries,
                            bytes_done=bytes_done,
                            bytes_total=total_bytes,
                            free_space_bytes=self.free_space_provider(dest),
                            reclaimed_bytes=0,
                            entry_state=EntryState.PENDING.value,
                        )
                    )

                if entry.is_dir:
                    final_path.mkdir(parents=True, exist_ok=True)
                    continue

                part_path, out_fh = create_exclusive_temp_file(
                    final_path.parent,
                    reserved_names,
                    name_factory=self.temp_name_factory,
                )
                owned_temps.add(part_path.resolve(strict=False))

                try:
                    with out_fh:
                        written, _crc = _stream_entry_payload(
                            stream,
                            entry,
                            chunk_size=self.chunk_size,
                            writer=out_fh.write,
                        )
                        out_fh.flush()
                        os.fsync(out_fh.fileno())
                    atomic_rename_no_overwrite(part_path, final_path)
                    owned_temps.discard(part_path.resolve(strict=False))
                    fsync_directory(final_path.parent)
                except Exception:
                    _unlink_if_owned(part_path, owned_temps)
                    raise

                bytes_done += written
                extracted_files += 1

        if progress_cb is not None:
            progress_cb(
                ProgressEvent(
                    phase="stopped" if stopped else "complete",
                    message=(
                        "Extraction stopped between files. Source ZIP is untouched."
                        if stopped
                        else "Safe extraction completed. Source ZIP is untouched."
                    ),
                    completed_entries=extracted_files if stopped else total_entries,
                    total_entries=total_entries,
                    bytes_done=bytes_done,
                    bytes_total=total_bytes,
                    free_space_bytes=self.free_space_provider(dest),
                    reclaimed_bytes=0,
                )
            )

        return ExtractionResult(
            mode=ExtractionMode.SAFE,
            extracted_files=extracted_files,
            total_entries=total_entries,
            bytes_extracted=bytes_done,
            reclaimed_bytes=0,
            archive_deleted=False,
            journal_deleted=False,
            stopped_by_user=stopped,
            resumed=False,
        )

    def extract_space_saver(
        self,
        archive_path: str | Path,
        dest_dir: str | Path,
        *,
        journal_path: str | Path | None = None,
        progress_cb: ProgressCallback | None = None,
        should_stop: ControlFlag | None = None,
        wait_if_paused: ControlFlag | None = None,
        crash_hook: CrashHook | None = None,
    ) -> ExtractionResult:
        """Destructive reverse-offset extraction with full preflight, WAL journal, and lock."""
        archive = Path(archive_path).resolve()
        dest = Path(dest_dir).resolve()
        dest.mkdir(parents=True, exist_ok=True)
        j_path = Path(journal_path).resolve() if journal_path else default_journal_path(archive)
        log_path = default_journal_log_path(j_path)

        if j_path.exists():
            raise JournalError(
                f"Existing journal found at {j_path}. Use Resume instead of starting over."
            )

        # 1. Confirm archive and destination are on the same ACTUAL volume.
        same_vol, arc_vol, dst_vol = are_same_volume(
            archive, dest, volume_resolver=self.volume_resolver
        )
        if not same_vol:
            raise VolumeError(
                f"Space-saver mode requires ZIP and destination on the same actual volume "
                f"({arc_vol} != {dst_vol})."
            )

        # 2. Read & validate entries and archive layout (ZIP64, no overlaps, no split/encrypted).
        entries_asc, archive_size, _cd_offset, _is_zip64 = read_archive_entries(
            archive,
            validate_paths=True,
            require_safe_layout=True,
        )
        if not entries_asc:
            raise ArchiveFormatError("Archive is empty — nothing to extract.")
        validate_entry_set(entries_asc, dest)

        # 3. Simulate entire space-saver run with safety margin before touching anything.
        free_now = self.free_space_provider(dest)
        sim = simulate_space_saver(
            entries_asc=entries_asc,
            archive_size=archive_size,
            initial_free_bytes=free_now,
            safety_margin_bytes=self.safety_margin_bytes,
        )
        if not sim.fits:
            raise SpaceError(
                f"Insufficient space for space-saver extraction (keeping "
                f"{self.safety_margin_bytes} B margin). Failed at "
                f"{sim.failing_entry!r}, short by {sim.shortfall_bytes} B."
            )

        # 4. Test every entry (decompress + CRC32 without writing).
        self.test_archive_integrity(archive, entries_asc, progress_cb=progress_cb)

        # 5. Lock archive exclusively before writing base journal manifest and mutating ZIP.
        with LockedArchiveHandle(archive) as locked_stream:
            locked_stream.seek(0, os.SEEK_END)
            actual_size = locked_stream.tell()
            if actual_size != archive_size:
                raise IntegrityError(
                    "Archive size changed before locking; aborting safely."
                )

            prefix_len, prefix_sha = compute_prefix_fingerprint(
                locked_stream,
                initial_size=actual_size,
                first_entry_offset=entries_asc[0].header_offset,
            )

            entries_desc = sorted(
                entries_asc, key=lambda rec: rec.header_offset, reverse=True
            )
            for entry in entries_desc:
                final_path = resolve_safe_destination(dest, entry.safe_rel_path)
                entry.final_path = str(final_path)
                entry.part_path = ""
                entry.state = EntryState.PENDING

            journal = create_journal(
                archive_path=archive,
                archive_volume_id=arc_vol,
                dest_dir=dest,
                dest_volume_id=dst_vol,
                initial_archive_size=actual_size,
                prefix_fingerprint_len=prefix_len,
                prefix_fingerprint_sha256=prefix_sha,
                safety_margin_bytes=self.safety_margin_bytes,
                entries_desc=entries_desc,
            )
            # Base manifest is written ONCE (O(N)); subsequent transitions append to log.
            save_journal_atomic(j_path, journal)

            with JournalLogWriter(log_path) as log_writer:
                result = self._execute_journaled_run(
                    locked_stream=locked_stream,
                    archive=archive,
                    dest=dest,
                    journal=journal,
                    journal_path=j_path,
                    log_writer=log_writer,
                    resumed=False,
                    progress_cb=progress_cb,
                    should_stop=should_stop,
                    wait_if_paused=wait_if_paused,
                    crash_hook=crash_hook,
                )

        if not result.stopped_by_user:
            result = self._delete_completed_artifacts(
                archive=archive,
                dest=dest,
                journal=journal,
                journal_path=j_path,
                log_path=log_path,
                result=result,
                progress_cb=progress_cb,
            )
        return result

    def resume_space_saver(
        self,
        journal_path: str | Path,
        *,
        archive_path: str | Path | None = None,
        dest_dir: str | Path | None = None,
        progress_cb: ProgressCallback | None = None,
        should_stop: ControlFlag | None = None,
        wait_if_paused: ControlFlag | None = None,
        crash_hook: CrashHook | None = None,
    ) -> ExtractionResult:
        """Resume an interrupted space-saver run by replaying the journal + state log."""
        j_path = Path(journal_path).resolve()
        log_path = default_journal_log_path(j_path)
        journal, valid_log_offset = load_journal_with_offset(j_path)

        archive = Path(archive_path).resolve() if archive_path else Path(journal.archive_path)
        dest = Path(dest_dir).resolve() if dest_dir else Path(journal.dest_dir)

        if not archive.exists():
            raise JournalError(
                f"Archive recorded in journal no longer exists: {archive}"
            )
        if not dest.exists():
            raise JournalError(
                f"Destination folder recorded in journal no longer exists: {dest}"
            )

        same_vol, arc_vol, dst_vol = are_same_volume(
            archive, dest, volume_resolver=self.volume_resolver
        )
        if not same_vol:
            raise VolumeError(
                "Archive and destination are no longer on the same actual volume."
            )

        with LockedArchiveHandle(archive) as locked_stream:
            verify_resume_identity(
                journal=journal,
                archive_path=archive,
                dest_dir=dest,
                archive_volume_id=arc_vol,
                dest_volume_id=dst_vol,
                stream=locked_stream,
            )

            with JournalLogWriter(log_path, truncate_to=valid_log_offset) as log_writer:
                result = self._execute_journaled_run(
                    locked_stream=locked_stream,
                    archive=archive,
                    dest=dest,
                    journal=journal,
                    journal_path=j_path,
                    log_writer=log_writer,
                    resumed=True,
                    progress_cb=progress_cb,
                    should_stop=should_stop,
                    wait_if_paused=wait_if_paused,
                    crash_hook=crash_hook,
                )

        if not result.stopped_by_user:
            result = self._delete_completed_artifacts(
                archive=archive,
                dest=dest,
                journal=journal,
                journal_path=j_path,
                log_path=log_path,
                result=result,
                progress_cb=progress_cb,
            )
        return result

    def _execute_journaled_run(
        self,
        *,
        locked_stream: BinaryIO,
        archive: Path,
        dest: Path,
        journal: JournalData,
        journal_path: Path,
        log_writer: JournalLogWriter,
        resumed: bool,
        progress_cb: ProgressCallback | None,
        should_stop: ControlFlag | None,
        wait_if_paused: ControlFlag | None,
        crash_hook: CrashHook | None,
    ) -> ExtractionResult:
        """Process all entries in descending header_offset order using append-only log."""
        total_entries = len(journal.entries)
        total_bytes = journal.total_extracted_bytes
        bytes_done = sum(
            e.file_size
            for e in journal.entries
            if not e.is_dir and e.state in (EntryState.COMMITTED, EntryState.TRUNCATED)
        )
        extracted_files = sum(
            1
            for e in journal.entries
            if not e.is_dir and e.state in (EntryState.COMMITTED, EntryState.TRUNCATED)
        )
        completed_count = sum(
            1 for e in journal.entries if e.state == EntryState.TRUNCATED
        )
        reserved_names = collect_reserved_names(journal.entries)

        # Only temp files explicitly recorded in the journal (on resume) or created
        # exclusively by this session may ever be deleted by TightSpace.
        owned_temps: set[Path] = set()
        for rec in journal.entries:
            recorded = _resolve_recorded_part_path(dest, rec.part_path)
            if recorded is not None:
                owned_temps.add(recorded)

        stopped = False

        for entry in journal.entries:
            if entry.state == EntryState.TRUNCATED:
                continue

            # Pause and emergency stop take effect strictly BETWEEN files.
            if wait_if_paused is not None:
                while wait_if_paused():
                    if should_stop is not None and should_stop():
                        stopped = True
                        break
                    time.sleep(0.05)
            if stopped or (should_stop is not None and should_stop()):
                stopped = True
                break

            final_path = resolve_safe_destination(dest, entry.safe_rel_path)
            part_path = _resolve_recorded_part_path(dest, entry.part_path)

            # Re-check real free space before extracting any pending entry.
            if entry.state == EntryState.PENDING and not entry.is_dir:
                live_free = self.free_space_provider(dest)
                required = entry.file_size + journal.safety_margin_bytes
                if live_free < required:
                    raise SpaceError(
                        f"Stopping safely before {entry.name!r}: free space "
                        f"{live_free} B is below required {required} B "
                        f"(including {journal.safety_margin_bytes} B margin)."
                    )

            locked_stream.seek(0, os.SEEK_END)
            current_archive_len = locked_stream.tell()

            if progress_cb is not None:
                progress_cb(
                    ProgressEvent(
                        phase="resuming" if resumed else "extracting",
                        message=f"Processing ({entry.state.value}): {entry.name}",
                        current_file=entry.name,
                        completed_entries=completed_count,
                        total_entries=total_entries,
                        bytes_done=bytes_done,
                        bytes_total=total_bytes,
                        free_space_bytes=self.free_space_provider(dest),
                        reclaimed_bytes=journal.total_reclaimed_bytes,
                        archive_size_bytes=current_archive_len,
                        entry_state=entry.state.value,
                    )
                )

            # Step A: Directory entries.
            if entry.is_dir:
                if entry.state == EntryState.PENDING:
                    if final_path.exists() and not final_path.is_dir():
                        raise PathValidationError(
                            f"Directory target already exists as a file: {final_path}"
                        )
                    final_path.mkdir(parents=True, exist_ok=True)
                    entry.state = EntryState.VERIFIED
                    log_writer.record_state(entry.index, entry.state)
                    if crash_hook:
                        crash_hook("after_verified", entry)
                if entry.state == EntryState.VERIFIED:
                    entry.state = EntryState.COMMITTED
                    log_writer.record_state(entry.index, entry.state)
                    if crash_hook:
                        crash_hook("after_committed", entry)
            else:
                # Step B: Regular file entries with crash-safe recovery.
                if entry.state == EntryState.PENDING:
                    if final_path.exists():
                        raise PathValidationError(
                            f"Refusing to overwrite existing file: {final_path}"
                        )

                    # Clean up any leftover temp file explicitly recorded by the journal
                    # from a prior interrupted attempt.
                    if part_path is not None and part_path in owned_temps:
                        if _unlink_if_owned(part_path, owned_temps):
                            entry.part_path = ""
                            log_writer.record_part_cleared(entry.index)
                        part_path = None

                    if current_archive_len < entry.data_offset + entry.compressed_size:
                        raise IntegrityError(
                            f"Archive is already too short to read pending entry {entry.name!r}."
                        )

                    part_path, out_fh = create_exclusive_temp_file(
                        final_path.parent,
                        reserved_names,
                        name_factory=self.temp_name_factory,
                    )
                    resolved_part = part_path.resolve(strict=False)
                    owned_temps.add(resolved_part)
                    entry.part_path = str(resolved_part)
                    # Record temp filename durably BEFORE writing any bytes to it.
                    log_writer.record_part_created(entry.index, entry.part_path)

                    try:
                        with out_fh:
                            _stream_entry_payload(
                                locked_stream,
                                entry,
                                chunk_size=self.chunk_size,
                                writer=out_fh.write,
                            )
                            if crash_hook:
                                crash_hook("during_part_write", entry)
                            out_fh.flush()
                            os.fsync(out_fh.fileno())
                    except Exception:
                        if _unlink_if_owned(part_path, owned_temps):
                            entry.part_path = ""
                            log_writer.record_part_cleared(entry.index)
                        raise

                    if crash_hook:
                        crash_hook("after_part_fsync", entry)

                    # Re-verify temp file on disk before marking verified.
                    if not verify_file_crc_and_size(
                        part_path, entry.file_size, entry.crc32, self.chunk_size
                    ):
                        if _unlink_if_owned(part_path, owned_temps):
                            entry.part_path = ""
                            log_writer.record_part_cleared(entry.index)
                        raise IntegrityError(
                            f"Post-write verification failed for {part_path.name!r}."
                        )

                    entry.state = EntryState.VERIFIED
                    log_writer.record_state(
                        entry.index, entry.state, part_path=entry.part_path
                    )
                    if crash_hook:
                        crash_hook("after_verified", entry)

                if entry.state == EntryState.VERIFIED:
                    part_path = _resolve_recorded_part_path(dest, entry.part_path)

                    # Resume rule: if final file already exists, check size & CRC32.
                    # If it matches, mark committed WITHOUT overwriting it.
                    if final_path.exists():
                        if verify_file_crc_and_size(
                            final_path, entry.file_size, entry.crc32, self.chunk_size
                        ):
                            if part_path is not None:
                                _unlink_if_owned(part_path, owned_temps)
                            entry.part_path = ""
                            entry.state = EntryState.COMMITTED
                            log_writer.record_state(
                                entry.index, entry.state, part_path=""
                            )
                            bytes_done += entry.file_size
                            extracted_files += 1
                        else:
                            raise IntegrityError(
                                f"Verified entry {entry.name!r} has a conflicting final "
                                "file with mismatched size or CRC32."
                            )
                    elif (
                        part_path is not None
                        and part_path.exists()
                        and verify_file_crc_and_size(
                            part_path, entry.file_size, entry.crc32, self.chunk_size
                        )
                    ):
                        atomic_rename_no_overwrite(part_path, final_path)
                        owned_temps.discard(part_path.resolve(strict=False))
                        fsync_directory(final_path.parent)
                        if crash_hook:
                            crash_hook("after_rename", entry)
                        entry.part_path = ""
                        entry.state = EntryState.COMMITTED
                        log_writer.record_state(entry.index, entry.state, part_path="")
                        bytes_done += entry.file_size
                        extracted_files += 1
                    else:
                        # Recorded temp file missing or damaged; remove ONLY if owned.
                        if part_path is not None and _unlink_if_owned(part_path, owned_temps):
                            entry.part_path = ""
                            log_writer.record_part_cleared(entry.index)

                        if current_archive_len < entry.data_offset + entry.compressed_size:
                            raise IntegrityError(
                                f"Cannot recover {entry.name!r}: temp file missing and "
                                "ZIP has already been truncated past it."
                            )

                        part_path, out_fh = create_exclusive_temp_file(
                            final_path.parent,
                            reserved_names,
                            name_factory=self.temp_name_factory,
                        )
                        resolved_part = part_path.resolve(strict=False)
                        owned_temps.add(resolved_part)
                        entry.part_path = str(resolved_part)
                        log_writer.record_part_created(entry.index, entry.part_path)

                        try:
                            with out_fh:
                                _stream_entry_payload(
                                    locked_stream,
                                    entry,
                                    chunk_size=self.chunk_size,
                                    writer=out_fh.write,
                                )
                                out_fh.flush()
                                os.fsync(out_fh.fileno())
                        except Exception:
                            if _unlink_if_owned(part_path, owned_temps):
                                entry.part_path = ""
                                log_writer.record_part_cleared(entry.index)
                            raise

                        atomic_rename_no_overwrite(part_path, final_path)
                        owned_temps.discard(part_path.resolve(strict=False))
                        fsync_directory(final_path.parent)
                        if crash_hook:
                            crash_hook("after_rename", entry)
                        entry.part_path = ""
                        entry.state = EntryState.COMMITTED
                        log_writer.record_state(entry.index, entry.state, part_path="")
                        bytes_done += entry.file_size
                        extracted_files += 1

                    if crash_hook:
                        crash_hook("after_committed", entry)

            # Step C: Truncate the ZIP down to entry.header_offset ONLY if longer.
            if entry.state == EntryState.COMMITTED:
                locked_stream.seek(0, os.SEEK_END)
                current_len = locked_stream.tell()
                reclaimed = 0
                if current_len > entry.header_offset:
                    locked_stream.truncate(entry.header_offset)
                    locked_stream.flush()
                    os.fsync(locked_stream.fileno())
                    reclaimed = current_len - entry.header_offset
                    journal.total_reclaimed_bytes += reclaimed
                    if crash_hook:
                        crash_hook("after_truncate_before_journal", entry)

                entry.state = EntryState.TRUNCATED
                log_writer.record_state(
                    entry.index,
                    entry.state,
                    total_reclaimed=journal.total_reclaimed_bytes,
                )
                completed_count += 1

                # Re-read real free space after every cut.
                live_free = self.free_space_provider(dest)
                if progress_cb is not None:
                    progress_cb(
                        ProgressEvent(
                            phase="truncated",
                            message=(
                                f"Committed and truncated {entry.name} "
                                f"(reclaimed {reclaimed:,} B)"
                            ),
                            current_file=entry.name,
                            completed_entries=completed_count,
                            total_entries=total_entries,
                            bytes_done=bytes_done,
                            bytes_total=total_bytes,
                            free_space_bytes=live_free,
                            reclaimed_bytes=journal.total_reclaimed_bytes,
                            archive_size_bytes=min(current_len, entry.header_offset),
                            entry_state=EntryState.TRUNCATED.value,
                        )
                    )

        if stopped:
            if progress_cb is not None:
                progress_cb(
                    ProgressEvent(
                        phase="stopped",
                        message=(
                            "Emergency stop applied between files. "
                            "Use Resume to finish from the saved journal."
                        ),
                        completed_entries=completed_count,
                        total_entries=total_entries,
                        bytes_done=bytes_done,
                        bytes_total=total_bytes,
                        free_space_bytes=self.free_space_provider(dest),
                        reclaimed_bytes=journal.total_reclaimed_bytes,
                    )
                )
            return ExtractionResult(
                mode=ExtractionMode.SPACE_SAVER,
                extracted_files=extracted_files,
                total_entries=total_entries,
                bytes_extracted=bytes_done,
                reclaimed_bytes=journal.total_reclaimed_bytes,
                archive_deleted=False,
                journal_deleted=False,
                journal_path=str(journal_path),
                stopped_by_user=True,
                resumed=resumed,
            )

        # Verify every single entry reached TRUNCATED before deleting ZIP and journal.
        incomplete = [e.name for e in journal.entries if e.state != EntryState.TRUNCATED]
        if incomplete:
            raise JournalError(
                f"Refusing to delete archive; entries still incomplete: {incomplete}"
            )

        journal.completed = True
        log_writer.record_completed(journal.total_reclaimed_bytes)

        # Flush archive state before releasing lock; deletion happens immediately after
        # exiting LockedArchiveHandle so Windows allows unlinking cleanly.
        locked_stream.flush()
        os.fsync(locked_stream.fileno())
        return ExtractionResult(
            mode=ExtractionMode.SPACE_SAVER,
            extracted_files=extracted_files,
            total_entries=total_entries,
            bytes_extracted=bytes_done,
            reclaimed_bytes=journal.total_reclaimed_bytes,
            archive_deleted=False,
            journal_deleted=False,
            journal_path=str(journal_path),
            stopped_by_user=False,
            resumed=resumed,
        )

    def _delete_completed_artifacts(
        self,
        *,
        archive: Path,
        dest: Path,
        journal: JournalData,
        journal_path: Path,
        log_path: Path,
        result: ExtractionResult,
        progress_cb: ProgressCallback | None,
    ) -> ExtractionResult:
        """Delete empty ZIP, journal log, and base manifest after releasing lock."""
        if not journal.completed or any(
            e.state != EntryState.TRUNCATED for e in journal.entries
        ):
            return result

        archive_deleted = False
        log_deleted = True
        manifest_deleted = False

        if archive.exists():
            archive.unlink()
            archive_deleted = True
        if log_path.exists():
            log_path.unlink()
            log_deleted = True
        if journal_path.exists():
            journal_path.unlink()
            manifest_deleted = True
        fsync_directory(archive.parent)

        journal_deleted = manifest_deleted and log_deleted

        if progress_cb is not None:
            progress_cb(
                ProgressEvent(
                    phase="complete",
                    message=(
                        "Space-saver extraction finished. Empty ZIP and journal deleted."
                    ),
                    completed_entries=result.total_entries,
                    total_entries=result.total_entries,
                    bytes_done=result.bytes_extracted,
                    bytes_total=journal.total_extracted_bytes,
                    free_space_bytes=self.free_space_provider(dest),
                    reclaimed_bytes=journal.total_reclaimed_bytes,
                    archive_size_bytes=0,
                )
            )

        return ExtractionResult(
            mode=result.mode,
            extracted_files=result.extracted_files,
            total_entries=result.total_entries,
            bytes_extracted=result.bytes_extracted,
            reclaimed_bytes=result.reclaimed_bytes,
            archive_deleted=archive_deleted,
            journal_deleted=journal_deleted,
            journal_path=str(journal_path),
            stopped_by_user=False,
            resumed=result.resumed,
        )
