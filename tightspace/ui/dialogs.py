"""Confirmation and entry-selection dialogs for TightSpace PyQt6 UI."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from ..models import EntryRecord


def format_bytes(num_bytes: int) -> str:
    """Format a byte count cleanly with IEC units."""
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value):,} B"
            return f"{value:,.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes:,} B"


class SpaceSaverConfirmDialog(QDialog):
    """Warns about irreversible ZIP destruction and requires typing DELETE."""

    def __init__(
        self,
        archive_name: str,
        archive_size: int,
        extracted_size: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Confirm Space-Saver Extraction")
        self.setModal(True)
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        title = QLabel("Space-saver mode permanently destroys the source ZIP.")
        title.setStyleSheet("font-size: 15px; font-weight: 700; color: #991b1b;")
        layout.addWidget(title)

        warning = QLabel(
            f"Archive: {archive_name} ({format_bytes(archive_size)})\n"
            f"Extracted size: {format_bytes(extracted_size)}\n\n"
            "As each file is verified and committed from the end of the archive, "
            "TightSpace truncates the ZIP in place to reclaim disk space.\n\n"
            "Warning: Hardware faults, sudden power loss with broken write caching, "
            "or filesystem corruption during truncation can make recovery impossible. "
            "Only continue if you understand the risk or have a backup."
        )
        warning.setObjectName("warningBox")
        warning.setWordWrap(True)
        layout.addWidget(warning)

        prompt = QLabel("Type DELETE (all uppercase) to continue:")
        prompt.setObjectName("fieldLabel")
        layout.addWidget(prompt)

        self._input = QLineEdit()
        self._input.setPlaceholderText("Type DELETE")
        self._input.textChanged.connect(self._on_text_changed)
        layout.addWidget(self._input)

        buttons = QDialogButtonBox()
        self._confirm_btn = QPushButton("Destroy ZIP and Extract")
        self._confirm_btn.setObjectName("dangerBtn")
        self._confirm_btn.setEnabled(False)
        cancel_btn = QPushButton("Cancel")
        buttons.addButton(cancel_btn, QDialogButtonBox.ButtonRole.RejectRole)
        buttons.addButton(self._confirm_btn, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_text_changed(self, text: str) -> None:
        self._confirm_btn.setEnabled(text.strip() == "DELETE")


class SelectEntriesDialog(QDialog):
    """Allows selecting specific files for Safe Mode extraction."""

    def __init__(
        self,
        entries: list[EntryRecord],
        preselected: set[str] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Select Entries (Safe Mode)")
        self.setMinimumSize(520, 420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        hint = QLabel("Check the files and folders to extract in Safe Mode:")
        hint.setObjectName("fieldLabel")
        layout.addWidget(hint)

        bar = QHBoxLayout()
        select_all_btn = QPushButton("Select All")
        clear_all_btn = QPushButton("Select None")
        select_all_btn.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        clear_all_btn.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        bar.addWidget(select_all_btn)
        bar.addWidget(clear_all_btn)
        bar.addStretch()
        layout.addLayout(bar)

        self._list = QListWidget()
        for entry in entries:
            label = (
                f"[DIR]  {entry.name}"
                if entry.is_dir
                else f"{entry.name}  ({format_bytes(entry.file_size)})"
            )
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, entry.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            checked = preselected is None or entry.name in preselected
            item.setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            self._list.addItem(item)
        layout.addWidget(self._list)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _set_all(self, state: Qt.CheckState) -> None:
        for i in range(self._list.count()):
            self._list.item(i).setCheckState(state)

    def selected_names(self) -> set[str]:
        chosen: set[str] = set()
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                chosen.add(str(item.data(Qt.ItemDataRole.UserRole)))
        return chosen
