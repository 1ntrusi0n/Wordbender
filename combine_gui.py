"""Qt controls for combining large wordlists in a background worker."""

from __future__ import annotations

import os
import threading
import time
from job_progress import format_progress
from pathlib import Path

from PySide6.QtCore import QThread, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from app_info import default_output_directory
from wordlist_combine import combine_wordlists


def _path_identity(path: Path):
    resolved = path.resolve()
    try:
        info = resolved.stat()
        if info.st_ino:
            return (info.st_dev, info.st_ino)
    except OSError:
        pass
    return os.path.normcase(str(resolved))


class CombineThread(QThread):
    progress = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, source_paths, destination, *, unique=True, sort=True, overwrite=False, parent=None):
        super().__init__(parent)
        self.source_paths = tuple(source_paths)
        self.destination = Path(destination)
        self.unique = unique
        self.sort = sort
        self.overwrite = overwrite
        self.cancel_event = threading.Event()

    def run(self):
        try:
            result = combine_wordlists(
                self.source_paths, self.destination, unique=self.unique, sort=self.sort,
                cancel=self.cancel_event, progress=self.progress.emit, overwrite=self.overwrite,
            )
            self.completed.emit(result)
        except Exception as error:
            self.failed.emit(str(error) or type(error).__name__)


class CombinePanel(QWidget):
    running_changed = Signal(bool)
    idle = Signal()

    def __init__(self, parent=None, output_directory=None):
        super().__init__(parent)
        self._output_directory = output_directory
        self._worker = None
        self._last_output = None
        self._build_ui()
        self._inputs_changed()

    @staticmethod
    def _label(text, name=""):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setObjectName(name)
        return label

    def _build_ui(self):
        self.setObjectName("combinePanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 18)
        layout.setSpacing(14)
        layout.addWidget(self._label("Combine your wordlists", "pageTitle"))
        layout.addWidget(self._label("Merge two or more text files into one list. Add files from any folder.", "muted"))
        layout.addWidget(self._label("Source files", "section"))
        actions = QHBoxLayout()
        self.add_button = QPushButton("&Add files…")
        self.remove_button = QPushButton("Remove selected")
        self.clear_button = QPushButton("Clear")
        for button in (self.add_button, self.remove_button, self.clear_button):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.source_files = QListWidget()
        self.source_files.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.source_files.setMinimumWidth(0)
        self.source_files.setMinimumHeight(160)
        self.source_files.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.source_files.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.source_files.setAccessibleName("Wordlist files in merge order")
        layout.addWidget(self.source_files, 1)
        self.file_count_label = self._label("0 files selected", "muted")
        layout.addWidget(self.file_count_label)
        options = QHBoxLayout()
        self.unique_check = QCheckBox("Unique")
        self.sorted_check = QCheckBox("Sorted")
        self.unique_check.setChecked(True)
        self.sorted_check.setChecked(True)
        self.unique_check.setToolTip("Keep the first occurrence of each exact entry. Case and spaces matter.")
        self.sorted_check.setToolTip("Sort alphabetically, ignoring case and preserving each entry's spelling.")
        for check in (self.unique_check, self.sorted_check):
            options.addWidget(check)
            check.toggled.connect(self._inputs_changed)
        options.addStretch()
        layout.addLayout(options)
        layout.addWidget(self._label(
            "Unique keeps Apple and apple as separate entries. Turn off Sorted to keep the file and entry order shown above.",
            "muted",
        ))

        self.footer = QFrame()
        self.footer.setObjectName("footer")
        footer = QVBoxLayout(self.footer)
        footer.setContentsMargins(14, 12, 14, 12)
        footer.setSpacing(10)
        self.summary_label = self._label("Read: 0 entries   ·   Written: 0 entries", "section")
        footer.addWidget(self.summary_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setAccessibleName("Wordlist combination progress")
        footer.addWidget(self.progress_bar)
        self.status_label = self._label("")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        footer.addWidget(self.status_label)
        actions = QHBoxLayout()
        self.open_folder_button = QPushButton("Open output folder")
        self.open_folder_button.setObjectName("quiet")
        self.cancel_button = QPushButton("Cancel")
        self.start_button = QPushButton("&Combine")
        self.start_button.setObjectName("primary")
        actions.addWidget(self.open_folder_button)
        actions.addStretch()
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.start_button)
        footer.addLayout(actions)
        layout.addWidget(self.footer)

        self.add_button.clicked.connect(self._choose_files)
        self.remove_button.clicked.connect(self._remove_selected)
        self.clear_button.clicked.connect(self._clear_files)
        self.source_files.itemSelectionChanged.connect(self._sync_controls)
        self.start_button.clicked.connect(self._start)
        self.cancel_button.clicked.connect(self.cancel)
        self.open_folder_button.clicked.connect(self._open_folder)

    def _paths(self):
        return tuple(Path(self.source_files.item(index).data(Qt.ItemDataRole.UserRole))
                     for index in range(self.source_files.count()))

    def add_files(self, paths):
        if self.is_running():
            return
        try:
            identities = {_path_identity(path) for path in self._paths()}
            for value in paths:
                if not str(value):
                    continue
                path = Path(value).expanduser().absolute()
                identity = _path_identity(path)
                if identity in identities:
                    continue
                identities.add(identity)
                item = QListWidgetItem(str(path))
                item.setData(Qt.ItemDataRole.UserRole, str(path))
                item.setToolTip(str(path))
                self.source_files.addItem(item)
        except (OSError, ValueError) as error:
            self._inputs_changed()
            self.status_label.setText(f"Could not add files: {error}")
            return
        self._inputs_changed()

    def _choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add wordlists", "", "Wordlists (*.txt *.lst *.dic *.dict);;All files (*)",
        )
        self.add_files(paths)

    def _remove_selected(self):
        if not self.is_running():
            for item in self.source_files.selectedItems():
                self.source_files.takeItem(self.source_files.row(item))
            self._inputs_changed()

    def _clear_files(self):
        if not self.is_running():
            self.source_files.clear()
            self._inputs_changed()

    def _inputs_changed(self, *_):
        if self.is_running():
            return
        self.file_count_label.setText(f"{self.source_files.count():,} files selected")
        self.summary_label.setText("Read: 0 entries   ·   Written: 0 entries")
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.status_label.setText("Ready. Combine to choose where to save." if self.source_files.count() >= 2
                                  else "Select at least two text files to combine.")
        self._sync_controls()

    def _sync_controls(self):
        available = not self.is_running()
        for widget in (self.source_files, self.add_button, self.unique_check, self.sorted_check):
            widget.setEnabled(available)
        self.remove_button.setEnabled(available and bool(self.source_files.selectedItems()))
        self.clear_button.setEnabled(available and self.source_files.count() > 0)
        self.start_button.setEnabled(available and self.source_files.count() >= 2)
        self.cancel_button.setEnabled(not available and not self._worker.cancel_event.is_set())
        self.open_folder_button.setEnabled(available and self._last_output is not None)

    def _start(self):
        if self.is_running() or self.source_files.count() < 2:
            return
        try:
            directory = Path(self._output_directory()) if self._output_directory else default_output_directory()
        except (OSError, ValueError):
            directory = default_output_directory()
        filename, _ = QFileDialog.getSaveFileName(
            self, "Save combined wordlist", str(directory / "combined_wordlist.txt"),
            "Text files (*.txt);;All files (*)",
        )
        if filename:
            destination = Path(filename)
            # Native Save As performs the replacement confirmation.
            self._begin(destination, overwrite=destination.exists())

    def _begin(self, destination, *, overwrite=False):
        if self.is_running() or self.source_files.count() < 2:
            return
        worker = CombineThread(
            self._paths(), destination, unique=self.unique_check.isChecked(),
            sort=self.sorted_check.isChecked(), overwrite=overwrite, parent=self,
        )
        self._worker = worker
        self._phase = "reading"
        self._phase_started = time.monotonic()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.summary_label.setText("Read: 0 entries   ·   Written: 0 entries")
        self.status_label.setText("Checking files and preparing to combine…")
        worker.progress.connect(self._progress)
        worker.completed.connect(self._completed)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._finished)
        self._sync_controls()
        self.running_changed.emit(True)
        worker.start()

    def is_running(self):
        return self._worker is not None

    def cancel(self):
        if self._worker is not None:
            self._worker.cancel_event.set()
            self.cancel_button.setEnabled(False)
            self.status_label.setText("Canceling and removing temporary work…")

    @Slot(object)
    def _progress(self, progress):
        if getattr(self, "_phase", None) != progress.phase:
            self._phase = progress.phase
            self._phase_started = time.monotonic()
        self.summary_label.setText(
            f"Read: {progress.read_lines:,}   ·   Written: {progress.written_lines:,}"
            f"   ·   Duplicates removed: {progress.duplicates:,}"
        )
        if progress.phase == "ordering":
            self.progress_bar.setRange(0, 0)
            status = "Ordering entries… · Estimating speed and time left…"
        else:
            self.progress_bar.setRange(0, 1000)
            if progress.phase == "writing":
                value = 700 + 299 * progress.written_lines // max(progress.total_lines, 1)
                status = "Writing combined wordlist…"
                status += " · " + format_progress(progress.written_lines, progress.total_lines,
                                                   time.monotonic() - self._phase_started)
            else:
                value = 700 * progress.processed_bytes // max(progress.total_bytes, 1)
                status = f"Reading wordlists: {progress.processed_bytes:,} of {progress.total_bytes:,} bytes…"
                status += " · " + format_progress(progress.processed_bytes, progress.total_bytes,
                                                   time.monotonic() - self._phase_started, "bytes")
            self.progress_bar.setValue(min(value, 999))
        if self._worker is not None and not self._worker.cancel_event.is_set():
            self.status_label.setText(status)

    @Slot(object)
    def _completed(self, result):
        self.progress_bar.setRange(0, 1000)
        self.summary_label.setText(
            f"Read: {result.read_lines:,}   ·   Written: {result.written_lines:,}"
            f"   ·   Duplicates removed: {result.duplicates:,}"
        )
        if result.cancelled:
            self.status_label.setText("Canceled. Existing files are unchanged; no combined output was saved.")
        else:
            self._last_output = result.path
            self.progress_bar.setValue(1000)
            self.status_label.setText(f"Saved {result.written_lines:,} entries to {result.path}")

    @Slot(str)
    def _failed(self, message):
        self.progress_bar.setRange(0, 1000)
        self.status_label.setText(f"Could not combine wordlists: {message}")

    @Slot()
    def _finished(self):
        worker = self._worker
        self._worker = None
        worker.deleteLater()
        self._sync_controls()
        self.running_changed.emit(False)
        self.idle.emit()

    def _open_folder(self):
        if self._last_output is not None:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_output.parent))):
                self.status_label.setText(f"Open this folder in your file manager: {self._last_output.parent}")
