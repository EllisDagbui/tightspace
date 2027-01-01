"""Main window for the TightSpace PyQt6 Windows desktop application."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..constants import DEFAULT_SAFETY_MARGIN_BYTES, JOURNAL_SUFFIX
from ..engine import TightSpaceEngine
from ..journal import default_journal_path, load_journal
from ..models import (
    ArchiveInspection,
    ExtractionMode,
    ExtractionResult,
    ProgressEvent,
)
from .dialogs import SelectEntriesDialog, SpaceSaverConfirmDialog, format_bytes
from .worker import ExtractionWorker, InspectWorker


class MainWindow(QMainWindow):
    """Primary desktop interface for TightSpace."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("TightSpace — Space-Saver ZIP Extractor")
        self.setMinimumSize(820, 680)

        self._engine = TightSpaceEngine(
            safety_margin_bytes=DEFAULT_SAFETY_MARGIN_BYTES
        )
        self._inspection: ArchiveInspection | None = None
        self._selected_names: set[str] | None = None
        self._inspect_worker: InspectWorker | None = None
        self._extract_worker: ExtractionWorker | None = None
        self._paused = False

        self._build_ui()
        self._update_controls()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Header
        header_title = QLabel("TightSpace")
        header_title.setStyleSheet("font-size: 20px; font-weight: 700; color: #0f172a;")
        header_sub = QLabel(
            "Extract ZIP archives safely on tight disks using reverse-offset truncation and atomic journaling."
        )
        header_sub.setStyleSheet("color: #475569;")
        root.addWidget(header_title)
        root.addWidget(header_sub)

        # Paths group
        paths_box = QGroupBox("Archive & Destination")
        paths_grid = QGridLayout(paths_box)
        paths_grid.setHorizontalSpacing(10)
        paths_grid.setVerticalSpacing(8)

        paths_grid.addWidget(QLabel("ZIP Archive:"), 0, 0)
        self._zip_edit = QLineEdit()
        self._zip_edit.setPlaceholderText("Select a .zip archive...")
        self._zip_edit.editingFinished.connect(self._trigger_inspect)
        paths_grid.addWidget(self._zip_edit, 0, 1)
        zip_btn = QPushButton("Browse ZIP...")
        zip_btn.clicked.connect(self._pick_zip)
        paths_grid.addWidget(zip_btn, 0, 2)

        paths_grid.addWidget(QLabel("Destination:"), 1, 0)
        self._dest_edit = QLineEdit()
        self._dest_edit.setPlaceholderText("Select an output folder...")
        self._dest_edit.editingFinished.connect(self._trigger_inspect)
        paths_grid.addWidget(self._dest_edit, 1, 1)
        dest_btn = QPushButton("Browse Folder...")
        dest_btn.clicked.connect(self._pick_dest)
        paths_grid.addWidget(dest_btn, 1, 2)

        root.addWidget(paths_box)

        # Mode selector group
        mode_box = QGroupBox("Extraction Mode")
        mode_layout = QVBoxLayout(mode_box)

        self._mode_group = QButtonGroup(self)
        self._safe_radio = QRadioButton(
            "Safe Mode (default) — Never modifies the ZIP. Allows another drive and file selection."
        )
        self._safe_radio.setChecked(True)
        self._saver_radio = QRadioButton(
            "Space-Saver Mode — Destroys the ZIP while extracting (same actual volume required; keeps 500 MB margin)."
        )
        self._mode_group.addButton(self._safe_radio)
        self._mode_group.addButton(self._saver_radio)
        self._safe_radio.toggled.connect(self._on_mode_changed)
        mode_layout.addWidget(self._safe_radio)
        mode_layout.addWidget(self._saver_radio)

        select_row = QHBoxLayout()
        self._select_files_btn = QPushButton("Select Specific Files...")
        self._select_files_btn.clicked.connect(self._open_file_selector)
        self._selection_label = QLabel("All entries selected")
        self._selection_label.setStyleSheet("color: #475569;")
        select_row.addWidget(self._select_files_btn)
        select_row.addWidget(self._selection_label)
        select_row.addStretch()
        mode_layout.addLayout(select_row)

        root.addWidget(mode_box)

        # Summary group
        summary_box = QGroupBox("Space & Safety Summary")
        s_grid = QGridLayout(summary_box)
        s_grid.setHorizontalSpacing(20)
        s_grid.setVerticalSpacing(6)

        self._zip_size_lbl = QLabel("—")
        self._zip_size_lbl.setObjectName("metricValue")
        self._ext_size_lbl = QLabel("—")
        self._ext_size_lbl.setObjectName("metricValue")
        self._free_lbl = QLabel("—")
        self._free_lbl.setObjectName("metricValue")
        self._reclaimed_lbl = QLabel("0 B")
        self._reclaimed_lbl.setObjectName("metricValue")
        self._fit_lbl = QLabel("Select a ZIP and destination folder")
        self._fit_lbl.setWordWrap(True)

        s_grid.addWidget(QLabel("ZIP Size"), 0, 0)
        s_grid.addWidget(self._zip_size_lbl, 1, 0)
        s_grid.addWidget(QLabel("Extracted Size"), 0, 1)
        s_grid.addWidget(self._ext_size_lbl, 1, 1)
        s_grid.addWidget(QLabel("Live Free Space"), 0, 2)
        s_grid.addWidget(self._free_lbl, 1, 2)
        s_grid.addWidget(QLabel("Reclaimed Space"), 0, 3)
        s_grid.addWidget(self._reclaimed_lbl, 1, 3)

        s_grid.addWidget(QLabel("Will It Fit?"), 2, 0)
        s_grid.addWidget(self._fit_lbl, 2, 1, 1, 3)

        root.addWidget(summary_box)

        # Progress group
        prog_box = QGroupBox("Progress")
        p_layout = QVBoxLayout(prog_box)

        self._current_file_lbl = QLabel("Idle")
        self._current_file_lbl.setStyleSheet("color: #334155;")
        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        p_layout.addWidget(self._current_file_lbl)
        p_layout.addWidget(self._progress_bar)

        root.addWidget(prog_box)

        # Action bar
        actions = QHBoxLayout()
        self._start_btn = QPushButton("Start Extraction")
        self._start_btn.setObjectName("primaryBtn")
        self._start_btn.clicked.connect(self._start_extraction)

        self._pause_btn = QPushButton("Pause")
        self._pause_btn.clicked.connect(self._toggle_pause)

        self._stop_btn = QPushButton("Emergency Stop")
        self._stop_btn.setObjectName("dangerBtn")
        self._stop_btn.clicked.connect(self._emergency_stop)

        self._resume_btn = QPushButton("Resume from Journal...")
        self._resume_btn.clicked.connect(self._resume_from_journal)

        actions.addWidget(self._start_btn)
        actions.addWidget(self._pause_btn)
        actions.addWidget(self._stop_btn)
        actions.addStretch()
        actions.addWidget(self._resume_btn)
        root.addLayout(actions)

        # Log view
        log_box = QGroupBox("Activity Log")
        log_layout = QVBoxLayout(log_box)
        self._log_view = QPlainTextEdit()
        self._log_view.setObjectName("logView")
        self._log_view.setReadOnly(True)
        log_layout.addWidget(self._log_view)
        root.addWidget(log_box, stretch=1)

    def _log(self, message: str) -> None:
        self._log_view.appendPlainText(message)

    def _pick_zip(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select ZIP Archive", "", "ZIP Archives (*.zip);;All Files (*.*)"
        )
        if path:
            self._zip_edit.setText(path)
            self._selected_names = None
            self._selection_label.setText("All entries selected")
            if not self._dest_edit.text().strip():
                suggested = str(Path(path).with_suffix(""))
                self._dest_edit.setText(suggested)
            self._trigger_inspect()

    def _pick_dest(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Destination Folder")
        if folder:
            self._dest_edit.setText(folder)
            self._trigger_inspect()

    def _on_mode_changed(self) -> None:
        self._update_fit_label()
        self._update_controls()

    def _trigger_inspect(self) -> None:
        zip_path = self._zip_edit.text().strip()
        dest_dir = self._dest_edit.text().strip()
        if not zip_path or not Path(zip_path).is_file():
            self._inspection = None
            self._update_controls()
            return

        journal = default_journal_path(Path(zip_path))
        if journal.exists():
            self._log(
                f"Detected existing journal: {journal.name}. Use 'Resume from Journal...' to continue."
            )

        self._current_file_lbl.setText("Inspecting archive and checking volume safety...")
        self._inspect_worker = InspectWorker(self._engine, zip_path, dest_dir or None)
        self._inspect_worker.finished_inspection.connect(self._on_inspection_done)
        self._inspect_worker.failed.connect(self._on_inspection_failed)
        self._inspect_worker.start()

    def _on_inspection_done(self, inspection: ArchiveInspection) -> None:
        self._inspection = inspection
        self._zip_size_lbl.setText(format_bytes(inspection.archive_size))
        self._ext_size_lbl.setText(format_bytes(inspection.extracted_size))
        self._free_lbl.setText(
            format_bytes(inspection.free_space_bytes)
            if inspection.free_space_bytes is not None
            else "—"
        )
        self._reclaimed_lbl.setText("0 B")
        self._current_file_lbl.setText(
            f"Ready ({inspection.file_count} files, {inspection.dir_count} folders"
            f"{', ZIP64' if inspection.is_zip64 else ''})"
        )

        if inspection.validation_errors:
            for err in inspection.validation_errors:
                self._log(f"[SAFETY BLOCK] {err}")

        self._update_fit_label()
        self._update_controls()

    def _on_inspection_failed(self, err: str) -> None:
        self._inspection = None
        self._current_file_lbl.setText("Inspection failed")
        self._fit_lbl.setText(err)
        self._fit_lbl.setObjectName("fitBad")
        self._fit_lbl.style().polish(self._fit_lbl)
        self._log(f"[ERROR] Inspection failed: {err}")
        self._update_controls()

    def _update_fit_label(self) -> None:
        ins = self._inspection
        if ins is None:
            self._fit_lbl.setText("Select a ZIP and destination folder")
            self._fit_lbl.setObjectName("")
        elif ins.validation_errors:
            self._fit_lbl.setText(f"Blocked: {ins.validation_errors[0]}")
            self._fit_lbl.setObjectName("fitBad")
        elif self._safe_radio.isChecked():
            if ins.safe_mode_fits:
                self._fit_lbl.setText("Yes — fits safely with 500 MB margin (ZIP untouched).")
                self._fit_lbl.setObjectName("fitGood")
            else:
                self._fit_lbl.setText(
                    "No in Safe Mode — try another drive, select fewer files, or switch to Space-Saver Mode."
                )
                self._fit_lbl.setObjectName("fitWarn")
        else:
            if ins.same_volume is False:
                self._fit_lbl.setText(
                    "Blocked — ZIP and destination are NOT on the same actual volume."
                )
                self._fit_lbl.setObjectName("fitBad")
            elif ins.space_saver_simulation and ins.space_saver_simulation.fits:
                sim = ins.space_saver_simulation
                self._fit_lbl.setText(
                    f"Yes — fits via reverse truncation (lowest free point: "
                    f"{format_bytes(sim.min_free_during_run_bytes)}, keeps 500 MB margin)."
                )
                self._fit_lbl.setObjectName("fitGood")
            elif ins.space_saver_simulation:
                sim = ins.space_saver_simulation
                self._fit_lbl.setText(
                    f"No — short by {format_bytes(sim.shortfall_bytes)} at "
                    f"{sim.failing_entry} (keeping 500 MB margin)."
                )
                self._fit_lbl.setObjectName("fitBad")
            else:
                self._fit_lbl.setText("Select a destination folder to simulate fit.")
                self._fit_lbl.setObjectName("")

        self._fit_lbl.style().unpolish(self._fit_lbl)
        self._fit_lbl.style().polish(self._fit_lbl)

    def _open_file_selector(self) -> None:
        if not self._inspection or not self._inspection.entries:
            return
        dlg = SelectEntriesDialog(self._inspection.entries, self._selected_names, self)
        if dlg.exec() == SelectEntriesDialog.DialogCode.Accepted:
            chosen = dlg.selected_names()
            if len(chosen) == len(self._inspection.entries):
                self._selected_names = None
                self._selection_label.setText("All entries selected")
            else:
                self._selected_names = chosen
                self._selection_label.setText(f"{len(chosen)} entries selected")

    def _start_extraction(self) -> None:
        zip_path = self._zip_edit.text().strip()
        dest_dir = self._dest_edit.text().strip()
        if not zip_path or not dest_dir:
            QMessageBox.warning(
                self, "Missing Path", "Please choose both a ZIP archive and destination folder."
            )
            return

        if self._safe_radio.isChecked():
            action = ExtractionMode.SAFE.value
            selected = self._selected_names
            if selected is not None and not selected:
                QMessageBox.warning(self, "No Files Selected", "Select at least one entry.")
                return
        else:
            action = ExtractionMode.SPACE_SAVER.value
            selected = None
            ins = self._inspection
            if ins is None:
                QMessageBox.warning(self, "Not Inspected", "Wait for archive inspection to finish.")
                return
            if ins.validation_errors:
                QMessageBox.critical(self, "Unsafe Archive", "\n".join(ins.validation_errors))
                return
            if ins.same_volume is False:
                QMessageBox.critical(
                    self,
                    "Different Volumes",
                    "Space-saver mode requires the ZIP and destination to be on the exact same storage volume.",
                )
                return
            if ins.space_saver_simulation and not ins.space_saver_simulation.fits:
                QMessageBox.critical(
                    self,
                    "Insufficient Space",
                    f"Simulation failed at {ins.space_saver_simulation.failing_entry} "
                    f"(short by {format_bytes(ins.space_saver_simulation.shortfall_bytes)}).",
                )
                return

            dlg = SpaceSaverConfirmDialog(
                Path(zip_path).name,
                ins.archive_size,
                ins.extracted_size,
                parent=self,
            )
            if dlg.exec() != SpaceSaverConfirmDialog.DialogCode.Accepted:
                return

        self._launch_worker(
            action=action,
            archive_path=zip_path,
            dest_dir=dest_dir,
            selected_names=selected,
            journal_path=None,
        )

    def _resume_from_journal(self) -> None:
        default_dir = str(Path(self._zip_edit.text()).parent) if self._zip_edit.text() else ""
        j_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select TightSpace Journal",
            default_dir,
            f"TightSpace Journals (*{JOURNAL_SUFFIX});;JSON Files (*.json)",
        )
        if not j_path:
            return
        try:
            journal = load_journal(Path(j_path))
        except Exception as exc:
            QMessageBox.critical(self, "Invalid Journal", str(exc))
            return

        self._zip_edit.setText(journal.archive_path)
        self._dest_edit.setText(journal.dest_dir)
        self._log(
            f"Resuming journal {Path(j_path).name} ({len(journal.entries)} entries)..."
        )
        self._launch_worker(
            action="resume",
            archive_path=journal.archive_path,
            dest_dir=journal.dest_dir,
            selected_names=None,
            journal_path=j_path,
        )

    def _launch_worker(
        self,
        *,
        action: str,
        archive_path: str,
        dest_dir: str,
        selected_names: set[str] | None,
        journal_path: str | None,
    ) -> None:
        self._paused = False
        self._pause_btn.setText("Pause")
        self._progress_bar.setValue(0)

        self._extract_worker = ExtractionWorker(
            engine=self._engine,
            action=action,
            archive_path=archive_path,
            dest_dir=dest_dir,
            selected_names=selected_names,
            journal_path=journal_path,
        )
        self._extract_worker.progress.connect(self._on_progress)
        self._extract_worker.completed.connect(self._on_completed)
        self._extract_worker.failed.connect(self._on_failed)
        self._extract_worker.start()
        self._update_controls()

    def _toggle_pause(self) -> None:
        if not self._extract_worker or not self._extract_worker.isRunning():
            return
        self._paused = not self._paused
        self._extract_worker.set_paused(self._paused)
        self._pause_btn.setText("Continue" if self._paused else "Pause")
        self._log(
            "Pause requested — will take effect after the current file finishes."
            if self._paused
            else "Continuing extraction."
        )

    def _emergency_stop(self) -> None:
        if not self._extract_worker or not self._extract_worker.isRunning():
            return
        self._extract_worker.request_stop()
        self._log("Emergency stop requested — will halt safely between files.")

    def _on_progress(self, event: ProgressEvent) -> None:
        if event.bytes_total > 0:
            pct = int(min(100, (event.bytes_done / event.bytes_total) * 100))
            self._progress_bar.setValue(pct)
        elif event.total_entries > 0:
            pct = int(min(100, (event.completed_entries / event.total_entries) * 100))
            self._progress_bar.setValue(pct)

        if event.free_space_bytes is not None:
            self._free_lbl.setText(format_bytes(event.free_space_bytes))
        self._reclaimed_lbl.setText(format_bytes(event.reclaimed_bytes))
        if event.archive_size_bytes is not None:
            self._zip_size_lbl.setText(format_bytes(event.archive_size_bytes))

        self._current_file_lbl.setText(event.message)
        self._log(event.message)

    def _on_completed(self, result: ExtractionResult) -> None:
        self._extract_worker = None
        self._paused = False
        self._pause_btn.setText("Pause")
        if not result.stopped_by_user:
            self._progress_bar.setValue(100)
        summary = (
            f"Stopped between files ({result.extracted_files} extracted, "
            f"{format_bytes(result.reclaimed_bytes)} reclaimed)."
            if result.stopped_by_user
            else f"Done — {result.extracted_files} files extracted "
            f"({format_bytes(result.bytes_extracted)}), "
            f"{format_bytes(result.reclaimed_bytes)} reclaimed."
        )
        self._current_file_lbl.setText(summary)
        self._log(summary)
        self._update_controls()
        QMessageBox.information(self, "TightSpace", summary)

    def _on_failed(self, err: str) -> None:
        self._extract_worker = None
        self._paused = False
        self._pause_btn.setText("Pause")
        self._current_file_lbl.setText("Stopped due to error")
        self._log(f"[ERROR] {err}")
        self._update_controls()
        QMessageBox.critical(self, "Extraction Error", err)

    def _update_controls(self) -> None:
        running = self._extract_worker is not None and self._extract_worker.isRunning()
        has_paths = bool(self._zip_edit.text().strip() and self._dest_edit.text().strip())

        self._start_btn.setEnabled(not running and has_paths)
        self._resume_btn.setEnabled(not running)
        self._pause_btn.setEnabled(running)
        self._stop_btn.setEnabled(running)
        self._safe_radio.setEnabled(not running)
        self._saver_radio.setEnabled(not running)
        self._select_files_btn.setEnabled(
            not running and self._safe_radio.isChecked() and self._inspection is not None
        )
