from __future__ import annotations

import sys
import ctypes
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from src.domain.models import AppConfig
from src.ui.main_window_lite import MainWindow
from src.utils.logger import configure_logging


WINDOWS_APP_ID = "AudioProcessing.Tool.Desktop"


def _configure_windows_identity() -> None:
    if not sys.platform.startswith("win"):
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
    except Exception:
        # When the Win32 API is unavailable, keep startup resilient.
        return


def _load_app_icon(resource_root: Path) -> QIcon | None:
    candidates = (
        resource_root / "assets" / "app_logo.ico",
        resource_root / "assets" / "app_logo.png",
        resource_root / "assets" / "app_logo.svg",
    )
    for candidate in candidates:
        if not candidate.exists():
            continue
        icon = QIcon(str(candidate))
        if not icon.isNull():
            return icon
    return None


def create_application(resource_root: Path, work_root: Path | None = None) -> tuple[QApplication, MainWindow]:
    _configure_windows_identity()
    app = QApplication(sys.argv)
    app.setApplicationName("音频处理")
    app.setApplicationDisplayName("音频处理")
    app.setOrganizationName("AudioProcessing")
    icon = _load_app_icon(resource_root)
    if icon is not None:
        app.setWindowIcon(icon)
    config = AppConfig.build(resource_root, work_root)
    logger = configure_logging(config.logs_dir)
    window = MainWindow(config, logger)
    if icon is not None:
        window.setWindowIcon(icon)
    return app, window
