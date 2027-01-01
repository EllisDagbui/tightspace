"""Entry point for the TightSpace Windows desktop application."""

from __future__ import annotations

import sys

from PyQt6.QtWidgets import QApplication

from tightspace.ui.main_window import MainWindow
from tightspace.ui.theme import APP_STYLESHEET


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("TightSpace")
    app.setOrganizationName("TightSpace")
    app.setStyleSheet(APP_STYLESHEET)

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
