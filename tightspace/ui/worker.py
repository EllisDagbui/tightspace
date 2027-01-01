"""QThread worker running TightSpaceEngine off the main GUI thread."""

from __future__ import annotations

import threading
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from ..engine import TightSpaceEngine
from ..models import (
    ArchiveInspection,
    ExtractionMode,
    ExtractionResult,
    ProgressEvent,
)


class InspectWorker(QThread):
    """Runs archive inspection, validation, and space-saver simulation in background."""

    finished_inspection = pyqtSignal(object)  # ArchiveInspection
    failed = pyqtSignal(str)

    def __init__(
        self,
        engine: TightSpaceEngine,
        archive_path: str,
        dest_dir: str | None,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._archive_path = archive_path
        self._dest_dir = dest_dir

    def run(self) -> None:
        try:
            inspection: ArchiveInspection = self._engine.inspect_archive(
                self._archive_path, self._dest_dir or None
            )
            self.finished_inspection.emit(inspection)
        except Exception as exc:
            self.failed.emit(str(exc))


class ExtractionWorker(QThread):
    """Executes safe extraction, space-saver extraction, or journal resume."""

    progress = pyqtSignal(object)  # ProgressEvent
    completed = pyqtSignal(object)  # ExtractionResult
    failed = pyqtSignal(str)

    def __init__(
        self,
        *,
        engine: TightSpaceEngine,
        action: str,  # "safe" | "space_saver" | "resume"
        archive_path: str,
        dest_dir: str,
        selected_names: set[str] | None = None,
        journal_path: str | None = None,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._action = action
        self._archive_path = archive_path
        self._dest_dir = dest_dir
        self._selected_names = selected_names
        self._journal_path = journal_path
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()

    def request_stop(self) -> None:
        """Stop cleanly between files."""
        self._stop_event.set()
        self._pause_event.clear()

    def set_paused(self, paused: bool) -> None:
        """Pause or resume cleanly between files."""
        if paused:
            self._pause_event.set()
        else:
            self._pause_event.clear()

    def run(self) -> None:
        def emit_progress(event: ProgressEvent) -> None:
            self.progress.emit(event)

        try:
            if self._action == ExtractionMode.SAFE.value:
                result: ExtractionResult = self._engine.extract_safe(
                    Path(self._archive_path),
                    Path(self._dest_dir),
                    selected_names=self._selected_names,
                    progress_cb=emit_progress,
                    should_stop=self._stop_event.is_set,
                    wait_if_paused=self._pause_event.is_set,
                )
            elif self._action == ExtractionMode.SPACE_SAVER.value:
                result = self._engine.extract_space_saver(
                    Path(self._archive_path),
                    Path(self._dest_dir),
                    progress_cb=emit_progress,
                    should_stop=self._stop_event.is_set,
                    wait_if_paused=self._pause_event.is_set,
                )
            elif self._action == "resume":
                if not self._journal_path:
                    raise ValueError("No journal file selected for resume.")
                result = self._engine.resume_space_saver(
                    Path(self._journal_path),
                    archive_path=Path(self._archive_path) if self._archive_path else None,
                    dest_dir=Path(self._dest_dir) if self._dest_dir else None,
                    progress_cb=emit_progress,
                    should_stop=self._stop_event.is_set,
                    wait_if_paused=self._pause_event.is_set,
                )
            else:
                raise ValueError(f"Unknown worker action: {self._action}")

            self.completed.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))
