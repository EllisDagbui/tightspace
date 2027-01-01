"""Consistent light desktop theme and palette for TightSpace PyQt6 UI.

Explicitly sets Fusion style and a full light QPalette so Windows 11 Dark Mode
cannot turn QLabel, QRadioButton, QCheckBox, or QMessageBox text white-on-white.
"""

from __future__ import annotations

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication


def build_light_palette() -> QPalette:
    """Create an explicit light QPalette immune to OS dark-mode text inversion."""
    palette = QPalette()

    bg_window = QColor("#f1f5f9")
    bg_surface = QColor("#ffffff")
    bg_alt = QColor("#f8fafc")
    text_primary = QColor("#0f172a")
    text_muted = QColor("#64748b")
    text_disabled = QColor("#94a3b8")
    accent = QColor("#2563eb")
    accent_text = QColor("#ffffff")
    border = QColor("#cbd5e1")

    palette.setColor(QPalette.ColorRole.Window, bg_window)
    palette.setColor(QPalette.ColorRole.WindowText, text_primary)
    palette.setColor(QPalette.ColorRole.Base, bg_surface)
    palette.setColor(QPalette.ColorRole.AlternateBase, bg_alt)
    palette.setColor(QPalette.ColorRole.ToolTipBase, bg_surface)
    palette.setColor(QPalette.ColorRole.ToolTipText, text_primary)
    palette.setColor(QPalette.ColorRole.Text, text_primary)
    palette.setColor(QPalette.ColorRole.Button, bg_surface)
    palette.setColor(QPalette.ColorRole.ButtonText, text_primary)
    palette.setColor(QPalette.ColorRole.BrightText, accent_text)
    palette.setColor(QPalette.ColorRole.Link, accent)
    palette.setColor(QPalette.ColorRole.Highlight, accent)
    palette.setColor(QPalette.ColorRole.HighlightedText, accent_text)
    palette.setColor(QPalette.ColorRole.Mid, border)
    palette.setColor(QPalette.ColorRole.PlaceholderText, text_muted)

    # Disabled state remains readable without disappearing into the surface.
    palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, text_disabled
    )
    palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, text_disabled
    )
    palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, text_disabled
    )
    palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, bg_alt
    )
    palette.setColor(
        QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, bg_alt
    )

    return palette


APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #f1f5f9;
    color: #0f172a;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 13px;
}

QWidget {
    color: #0f172a;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 13px;
}

QLabel {
    color: #0f172a;
    background-color: transparent;
}

QLabel#appTitle {
    font-size: 22px;
    font-weight: 700;
    color: #0f172a;
}

QLabel#appSubtitle {
    font-size: 13px;
    color: #475569;
}

QFrame#sectionCard {
    background-color: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
}

QLabel#sectionTitle {
    font-size: 13px;
    font-weight: 700;
    color: #1e293b;
}

QLabel#fieldLabel {
    font-size: 12px;
    font-weight: 600;
    color: #334155;
}

QLabel#mutedLabel {
    font-size: 12px;
    color: #64748b;
}

QLabel#metricLabel {
    font-size: 11px;
    font-weight: 600;
    color: #64748b;
}

QLabel#metricValue {
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 16px;
    font-weight: 700;
    color: #0f172a;
}

QLabel#metricValueGood {
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 16px;
    font-weight: 700;
    color: #15803d;
}

QLabel#percentLabel {
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 12px;
    font-weight: 600;
    color: #334155;
}

QFrame#divider {
    background-color: #e2e8f0;
    border: none;
    max-height: 1px;
    min-height: 1px;
}

QRadioButton, QCheckBox {
    color: #0f172a;
    background-color: transparent;
    spacing: 8px;
    padding: 3px 0px;
}

QRadioButton:disabled, QCheckBox:disabled {
    color: #94a3b8;
}

QLineEdit, QListWidget {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    padding: 5px 8px;
    color: #0f172a;
    min-height: 18px;
}

QLineEdit:focus, QListWidget:focus {
    border: 1px solid #2563eb;
}

QLineEdit:disabled {
    background-color: #f8fafc;
    color: #64748b;
}

QPlainTextEdit#logView {
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 12px;
    background-color: #0f172a;
    color: #e2e8f0;
    border: 1px solid #1e293b;
    border-radius: 6px;
    padding: 8px;
}

QPushButton {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    padding: 5px 12px;
    min-height: 18px;
    font-weight: 600;
    color: #0f172a;
}

QPushButton:hover {
    background-color: #f8fafc;
    border-color: #94a3b8;
}

QPushButton:pressed {
    background-color: #e2e8f0;
}

QPushButton:disabled {
    color: #94a3b8;
    background-color: #f8fafc;
    border-color: #e2e8f0;
}

QPushButton#primaryBtn {
    background-color: #2563eb;
    border: 1px solid #2563eb;
    color: #ffffff;
}

QPushButton#primaryBtn:hover {
    background-color: #1d4ed8;
    border-color: #1d4ed8;
}

QPushButton#primaryBtn:pressed {
    background-color: #1e40af;
}

QPushButton#primaryBtn:disabled {
    background-color: #e2e8f0;
    border-color: #cbd5e1;
    color: #64748b;
}

QPushButton#dangerBtn {
    background-color: #dc2626;
    border: 1px solid #dc2626;
    color: #ffffff;
}

QPushButton#dangerBtn:hover {
    background-color: #b91c1c;
    border-color: #b91c1c;
}

QPushButton#dangerBtn:pressed {
    background-color: #991b1b;
}

QPushButton#dangerBtn:disabled {
    background-color: #f8fafc;
    border-color: #e2e8f0;
    color: #94a3b8;
}

QProgressBar {
    border: none;
    border-radius: 5px;
    background-color: #e2e8f0;
    min-height: 12px;
    max-height: 12px;
}

QProgressBar::chunk {
    background-color: #2563eb;
    border-radius: 5px;
}

QLabel#fitGood {
    color: #15803d;
    font-weight: 700;
}

QLabel#fitWarn {
    color: #b45309;
    font-weight: 700;
}

QLabel#fitBad {
    color: #dc2626;
    font-weight: 700;
}

QLabel#fitNeutral {
    color: #475569;
    font-weight: 500;
}

QLabel#warningBox {
    background-color: #fef2f2;
    border: 1px solid #fecaca;
    border-radius: 6px;
    padding: 12px;
    color: #991b1b;
}

QMessageBox {
    background-color: #f8fafc;
}

QMessageBox QLabel {
    color: #0f172a;
}
"""


def apply_app_theme(app: QApplication) -> None:
    """Apply Fusion style, explicit light palette, and TightSpace stylesheet."""
    app.setStyle("Fusion")
    app.setPalette(build_light_palette())
    app.setStyleSheet(APP_STYLESHEET)
