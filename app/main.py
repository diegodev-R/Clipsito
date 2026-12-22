"""Punto de entrada de clipsitord."""
from __future__ import annotations

import sys

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

from .settings import Settings
from .ui import theme
from .ui.window import MainWindow


def _dark_palette() -> QPalette:
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(theme.BG))
    palette.setColor(QPalette.WindowText, QColor(theme.TEXT))
    palette.setColor(QPalette.Base, QColor(theme.PANEL))
    palette.setColor(QPalette.AlternateBase, QColor(theme.PANEL_2))
    palette.setColor(QPalette.Text, QColor(theme.TEXT))
    palette.setColor(QPalette.Button, QColor(theme.PANEL_2))
    palette.setColor(QPalette.ButtonText, QColor(theme.TEXT))
    palette.setColor(QPalette.Highlight, QColor(theme.ACCENT))
    palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.ToolTipBase, QColor(theme.PANEL_2))
    palette.setColor(QPalette.ToolTipText, QColor(theme.TEXT))
    palette.setColor(QPalette.PlaceholderText, QColor(theme.DIM))
    return palette


def main() -> None:
    app = QApplication(sys.argv)
    app.setApplicationName("clipsitord")
    app.setApplicationDisplayName("clipsitord")
    app.setOrganizationName("clipsitord")
    app.setStyle("Fusion")
    app.setPalette(_dark_palette())

    theme.install_fonts()
    app.setStyleSheet(theme.qss())
    font = QFont(theme.BODY_FONT, 10)
    app.setFont(font)

    settings = Settings.load()
    window = MainWindow(settings)
    window.show()
    sys.exit(app.exec())
