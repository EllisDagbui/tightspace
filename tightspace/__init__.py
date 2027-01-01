"""TightSpace — Space-saver Windows ZIP extractor."""

from .constants import (
    CHUNK_SIZE,
    DEFAULT_SAFETY_MARGIN_BYTES,
    JOURNAL_LOG_SUFFIX,
    JOURNAL_SUFFIX,
    SUPPORTED_METHODS,
)
from .engine import TightSpaceEngine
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

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "CHUNK_SIZE",
    "DEFAULT_SAFETY_MARGIN_BYTES",
    "JOURNAL_LOG_SUFFIX",
    "JOURNAL_SUFFIX",
    "SUPPORTED_METHODS",
    "TightSpaceEngine",
    "ArchiveInspection",
    "EntryRecord",
    "EntryState",
    "ExtractionMode",
    "ExtractionResult",
    "JournalData",
    "ProgressEvent",
    "SimulationResult",
    "SimulationStep",
]
