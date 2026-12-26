from __future__ import annotations

import multiprocessing
import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import QApplication

from pdf_overlay.main_window import MainWindow
from pdf_overlay.resources import resource_path


def apply_crisp_light_palette(app: QApplication) -> None:
    """
    Force an explicit high-contrast Light palette regardless of Windows 10/11 Dark Mode.
    Prevents Qt 6.5+ Fusion style from inheriting white text onto light surfaces.
    """
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    except Exception:
        pass

    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#f3f4f6"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#111827"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#f9fafb"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#0f172a"))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#111827"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#111827"))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#dc2626"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#2563eb"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#6b7280"))
    pal.setColor(QPalette.ColorRole.Link, QColor("#2563eb"))

    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor("#9ca3af"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#9ca3af"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#9ca3af"))

    app.setPalette(pal)


def _set_windows_app_id() -> None:
    """Assign an explicit Windows AppUserModelID so Taskbar always shows PDFOverlay's own icon."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("t2narch.PDFOverlay.App")
    except Exception:
        pass


def load_app_icon() -> QIcon:
    """Build a crisp multi-resolution QIcon from app_icon.png (PNG is built into QtGui, avoiding qico.dll misses)."""
    from PySide6.QtGui import QPixmap

    png_path = resource_path(os.path.join("assets", "app_icon.png"))
    if os.path.exists(png_path):
        base = QPixmap(png_path)
        if not base.isNull():
            icon = QIcon()
            for sz in (16, 24, 32, 48, 64, 128, 256):
                icon.addPixmap(
                    base.scaled(
                        sz,
                        sz,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            return icon

    ico_path = resource_path(os.path.join("assets", "app_icon.ico"))
    if os.path.exists(ico_path):
        return QIcon(ico_path)
    return QIcon()


def main() -> int:
    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("PDF Architectural Drawing Overlay Tool")
    app.setStyle("Fusion")
    apply_crisp_light_palette(app)
    app.setFont(QFont("Segoe UI", 9))

    icon = load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    win = MainWindow()
    if not icon.isNull():
        win.setWindowIcon(icon)
    win.show()

    # Open any .pdfovl project(s) or .pdf files passed via CLI / "Open With"
    cli_projects = [a for a in sys.argv[1:] if os.path.isfile(a) and a.lower().endswith(".pdfovl")]
    cli_pdfs = [a for a in sys.argv[1:] if os.path.isfile(a) and a.lower().endswith(".pdf")]
    for proj_path in cli_projects:
        win.open_project_file(proj_path)
    if cli_pdfs:
        win.load_pdf_files(cli_pdfs)

    return app.exec()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
