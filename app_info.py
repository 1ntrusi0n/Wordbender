"""Application identity and paths shared by source and packaged launches."""

from pathlib import Path
import sys

from PySide6.QtCore import QSize, QStandardPaths
from PySide6.QtGui import QIcon


APP_NAME = "Wordbender"
VERSION = "0.3.0"
AUTHOR = "1ntrusi0n"
REPOSITORY_URL = "https://github.com/1ntrusi0n/Wordbender"
WINDOWS_APP_ID = "1ntrusi0n.Wordbender"


def resource_path(*parts: str) -> Path:
    """Locate a read-only resource beside this module, including in a bundle."""
    return Path(__file__).resolve().parent.joinpath(*parts)


def application_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 48, 64):
        icon.addFile(str(resource_path("icons", f"icon{size}x{size}.png")), QSize(size, size))
    return icon


def default_output_directory() -> Path:
    """Return a durable user location; generation creates it only when needed."""
    documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return (Path(documents) if documents else Path.home() / "Documents") / APP_NAME / "output"


def configure_windows_identity() -> None:
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    try:
        set_app_id = ctypes.WinDLL("shell32", use_last_error=True).SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [wintypes.LPCWSTR]
        set_app_id.restype = ctypes.c_long
        set_app_id(WINDOWS_APP_ID)
    except (AttributeError, OSError):
        # Cosmetic integration must not prevent use on an unsupported Windows shell.
        pass
