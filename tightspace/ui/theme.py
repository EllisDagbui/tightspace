"""Clean Windows-friendly stylesheet for TightSpace PyQt6 interface."""

APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #f8fafc;
    color: #0f172a;
    font-family: "Segoe UI", "Public Sans", Arial, sans-serif;
    font-size: 13px;
}

QGroupBox {
    background-color: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    margin-top: 10px;
    padding: 14px 12px 12px 12px;
    font-weight: 600;
    color: #0f172a;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 4px;
    color: #334155;
}

QLineEdit, QPlainTextEdit, QListWidget {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    padding: 6px 8px;
    color: #0f172a;
}

QLineEdit:focus, QPlainTextEdit:focus, QListWidget:focus {
    border: 1px solid #2563eb;
}

QPlainTextEdit#logView {
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 12px;
    background-color: #0f172a;
    color: #e2e8f0;
    border: 1px solid #1e293b;
}

QPushButton {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    padding: 7px 14px;
    font-weight: 600;
    color: #0f172a;
}

QPushButton:hover {
    background-color: #f1f5f9;
}

QPushButton:disabled {
    color: #94a3b8;
    background-color: #f8fafc;
    border-color: #e2e8f0;
}

QPushButton#primaryBtn {
    background-color: #2563eb;
    border-color: #2563eb;
    color: #ffffff;
}

QPushButton#primaryBtn:hover {
    background-color: #1d4ed8;
}

QPushButton#primaryBtn:disabled {
    background-color: #93c5fd;
    border-color: #93c5fd;
}

QPushButton#dangerBtn {
    background-color: #dc2626;
    border-color: #dc2626;
    color: #ffffff;
}

QPushButton#dangerBtn:hover {
    background-color: #b91c1c;
}

QPushButton#dangerBtn:disabled {
    background-color: #fca5a5;
    border-color: #fca5a5;
}

QProgressBar {
    border: 1px solid #cbd5e1;
    border-radius: 4px;
    background-color: #e2e8f0;
    text-align: center;
    height: 22px;
    font-weight: 600;
    color: #0f172a;
}

QProgressBar::chunk {
    background-color: #2563eb;
    border-radius: 3px;
}

QLabel#metricValue {
    font-family: "Cascadia Mono", "Consolas", "Courier New", monospace;
    font-size: 14px;
    font-weight: 600;
    color: #0f172a;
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

QLabel#warningBox {
    background-color: #fef2f2;
    border: 1px solid #fecaca;
    border-radius: 4px;
    padding: 10px;
    color: #991b1b;
}
"""
