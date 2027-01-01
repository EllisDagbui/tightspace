"""Data models for TightSpace engine, journal, simulation, and UI events."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ExtractionMode(str, Enum):
    SAFE = "safe"
    SPACE_SAVER = "space_saver"


class EntryState(str, Enum):
    PENDING = "pending"
    VERIFIED = "verified"
    COMMITTED = "committed"
    TRUNCATED = "truncated"


@dataclass(slots=True)
class EntryRecord:
    """Single ZIP archive entry stored in plan and journal."""

    index: int
    name: str
    safe_rel_path: str
    is_dir: bool
    header_offset: int
    data_offset: int
    entry_end: int
    compressed_size: int
    file_size: int
    crc32: int
    method: int
    flags: int
    external_attr: int
    local_header_sha256: str = ""
    state: EntryState = EntryState.PENDING
    part_path: str = ""
    final_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["state"] = self.state.value
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EntryRecord:
        return cls(
            index=int(data["index"]),
            name=str(data["name"]),
            safe_rel_path=str(data["safe_rel_path"]),
            is_dir=bool(data["is_dir"]),
            header_offset=int(data["header_offset"]),
            data_offset=int(data["data_offset"]),
            entry_end=int(data["entry_end"]),
            compressed_size=int(data["compressed_size"]),
            file_size=int(data["file_size"]),
            crc32=int(data["crc32"]),
            method=int(data["method"]),
            flags=int(data["flags"]),
            external_attr=int(data["external_attr"]),
            local_header_sha256=str(data.get("local_header_sha256", "")),
            state=EntryState(str(data.get("state", EntryState.PENDING.value))),
            part_path=str(data.get("part_path", "")),
            final_path=str(data.get("final_path", "")),
        )


@dataclass(slots=True)
class SimulationStep:
    """Predicted free-space state for one entry in space-saver mode."""

    entry_name: str
    header_offset: int
    file_size: int
    free_before: int
    free_during_write: int
    reclaimed_bytes: int
    free_after: int
    fits: bool
    shortfall_bytes: int = 0


@dataclass(slots=True)
class SimulationResult:
    """Complete dry-run simulation of a space-saver extraction."""

    fits: bool
    initial_free_bytes: int
    safety_margin_bytes: int
    archive_size_bytes: int
    extracted_size_bytes: int
    min_free_during_run_bytes: int
    total_reclaimed_bytes: int
    failing_entry: str | None = None
    shortfall_bytes: int = 0
    steps: list[SimulationStep] = field(default_factory=list)


@dataclass(slots=True)
class ArchiveInspection:
    """Summary returned when inspecting a ZIP before extraction."""

    archive_path: str
    archive_size: int
    extracted_size: int
    entry_count: int
    file_count: int
    dir_count: int
    central_dir_offset: int
    entries: list[EntryRecord]
    free_space_bytes: int | None = None
    same_volume: bool | None = None
    safe_mode_fits: bool | None = None
    space_saver_simulation: SimulationResult | None = None
    validation_errors: list[str] = field(default_factory=list)
    is_zip64: bool = False


@dataclass(slots=True)
class JournalData:
    """On-disk journal schema used to crash-recover space-saver runs."""

    version: int
    archive_path: str
    archive_name: str
    archive_volume_id: str
    dest_dir: str
    dest_volume_id: str
    initial_archive_size: int
    prefix_fingerprint_len: int
    prefix_fingerprint_sha256: str
    total_extracted_bytes: int
    total_reclaimed_bytes: int
    created_at: str
    updated_at: str
    safety_margin_bytes: int
    completed: bool
    entries: list[EntryRecord]

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "archive_path": self.archive_path,
            "archive_name": self.archive_name,
            "archive_volume_id": self.archive_volume_id,
            "dest_dir": self.dest_dir,
            "dest_volume_id": self.dest_volume_id,
            "initial_archive_size": self.initial_archive_size,
            "prefix_fingerprint_len": self.prefix_fingerprint_len,
            "prefix_fingerprint_sha256": self.prefix_fingerprint_sha256,
            "total_extracted_bytes": self.total_extracted_bytes,
            "total_reclaimed_bytes": self.total_reclaimed_bytes,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "safety_margin_bytes": self.safety_margin_bytes,
            "completed": self.completed,
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JournalData:
        return cls(
            version=int(data["version"]),
            archive_path=str(data["archive_path"]),
            archive_name=str(data["archive_name"]),
            archive_volume_id=str(data["archive_volume_id"]),
            dest_dir=str(data["dest_dir"]),
            dest_volume_id=str(data["dest_volume_id"]),
            initial_archive_size=int(data["initial_archive_size"]),
            prefix_fingerprint_len=int(data["prefix_fingerprint_len"]),
            prefix_fingerprint_sha256=str(data["prefix_fingerprint_sha256"]),
            total_extracted_bytes=int(data["total_extracted_bytes"]),
            total_reclaimed_bytes=int(data["total_reclaimed_bytes"]),
            created_at=str(data["created_at"]),
            updated_at=str(data["updated_at"]),
            safety_margin_bytes=int(data["safety_margin_bytes"]),
            completed=bool(data.get("completed", False)),
            entries=[EntryRecord.from_dict(item) for item in data["entries"]],
        )


@dataclass(slots=True)
class ProgressEvent:
    """Structured progress update pushed to CLI or UI worker threads."""

    phase: str
    message: str
    current_file: str = ""
    completed_entries: int = 0
    total_entries: int = 0
    bytes_done: int = 0
    bytes_total: int = 0
    free_space_bytes: int | None = None
    reclaimed_bytes: int = 0
    archive_size_bytes: int | None = None
    entry_state: str | None = None


@dataclass(slots=True)
class ExtractionResult:
    """Outcome of a safe, space-saver, or resume extraction run."""

    mode: ExtractionMode
    extracted_files: int
    total_entries: int
    bytes_extracted: int
    reclaimed_bytes: int
    archive_deleted: bool
    journal_deleted: bool
    journal_path: str | None = None
    stopped_by_user: bool = False
    resumed: bool = False
