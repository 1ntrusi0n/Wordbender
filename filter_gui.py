"""Qt controls for bounded-memory wordlist searches and cleanup."""

from __future__ import annotations

import threading
import time
from job_progress import format_progress
from pathlib import Path

from PySide6.QtCore import QThread, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (
    QBoxLayout, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox,
    QStackedWidget, QVBoxLayout, QWidget,
)

from wordlist_filter import (
    FilterRule, filter_matching, filter_wordlist, search_wordlist, validate_rule,
)


def byte_size(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if value < 1024 or unit == "PiB":
            return f"{int(value):,} bytes" if unit == "bytes" else f"{value:,.1f} {unit}"
        value /= 1024
    return str(size)


class FilterThread(QThread):
    # Object signals preserve byte and line counts above 2 GiB / 2^31.
    progress = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, path: Path, prefix: str | FilterRule, parent=None, *, search=False):
        super().__init__(parent)
        self.path = path
        self.rule = prefix if isinstance(prefix, FilterRule) else FilterRule(prefix=prefix)
        self.prefix = self.rule.prefix
        self.search = search
        self.cancel_event = threading.Event()

    def run(self):
        try:
            if self.search:
                result = search_wordlist(self.path, self.rule, self.cancel_event, self.progress.emit)
            elif self.rule.mode == "prefix":
                result = filter_wordlist(self.path, self.prefix, self.cancel_event, self.progress.emit)
            else:
                result = filter_matching(self.path, self.rule, self.cancel_event, self.progress.emit)
            self.completed.emit(result)
        except Exception as error:
            self.failed.emit(str(error) or type(error).__name__)


class FilterPanel(QWidget):
    running_changed = Signal(bool)
    idle = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None
        self._started = 0.0
        self._last_output = None
        self._searching = False
        self._build_ui()
        self.source_file.textChanged.connect(self._inputs_changed)
        self.filter_prefix.textChanged.connect(self._inputs_changed)
        self.rule_mode.currentIndexChanged.connect(self._inputs_changed)
        self.exact_length.valueChanged.connect(self._inputs_changed)
        for checkbox in self.hash_checks.values():
            checkbox.toggled.connect(self._inputs_changed)
        self._inputs_changed()

    @staticmethod
    def _label(text: str, name: str = "") -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        if name:
            label.setObjectName(name)
        return label

    def _build_ui(self):
        self.setObjectName("filterPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 18)
        outer.setSpacing(14)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(10)
        layout.addWidget(self._label("Clean your wordlist", "pageTitle"))
        layout.addWidget(self._label("Find unwanted entries, review a sample, and save a cleaner file.", "muted"))

        file_label = self._label("Wordlist &file", "section")
        layout.addWidget(file_label)
        row = QHBoxLayout()
        self.source_file = QLineEdit()
        self.source_file.setPlaceholderText("Choose an existing wordlist…")
        self.source_file.setAccessibleName("Wordlist file to search or clean")
        self.source_file.setClearButtonEnabled(True)
        file_label.setBuddy(self.source_file)
        self.browse_button = QPushButton("&Browse…")
        self.browse_button.clicked.connect(self._browse)
        row.addWidget(self.source_file, 1)
        row.addWidget(self.browse_button)
        layout.addLayout(row)

        columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns = columns
        columns.setSpacing(20)
        options = QVBoxLayout()
        options.setSpacing(10)
        rule_label = self._label("Match &rule", "section")
        options.addWidget(rule_label)
        self.rule_mode = QComboBox()
        self.rule_mode.addItem("Starts with a prefix", "prefix")
        self.rule_mode.addItem("Exact character count", "length")
        self.rule_mode.addItem("Likely hash formats", "hash")
        self.rule_mode.setMinimumHeight(36)
        rule_label.setBuddy(self.rule_mode)
        options.addWidget(self.rule_mode)
        self.rule_options = QStackedWidget()

        prefix_page = QWidget()
        prefix_layout = QVBoxLayout(prefix_page)
        prefix_layout.setContentsMargins(0, 0, 0, 0)
        prefix_label = self._label("Lines starting &with", "section")
        prefix_layout.addWidget(prefix_label)
        self.filter_prefix = QLineEdit("$2a$08$")
        self.filter_prefix.setMaxLength(8192)  # Up to 4096 Unicode code points.
        self.filter_prefix.setAccessibleName("Literal prefix to match")
        self.filter_prefix.setClearButtonEnabled(True)
        self.filter_prefix.setPlaceholderText("For example: $2a$08$")
        prefix_label.setBuddy(self.filter_prefix)
        prefix_layout.addWidget(self.filter_prefix)
        prefix_layout.addWidget(self._label(
            "Matches the exact start of a line. Case and spaces matter; "
            "$ and other symbols are literal characters.", "muted",
        ))
        prefix_layout.addStretch()
        self.rule_options.addWidget(prefix_page)

        length_page = QWidget()
        length_layout = QVBoxLayout(length_page)
        length_layout.setContentsMargins(0, 0, 0, 0)
        length_label = self._label("Exactly this many &characters", "section")
        length_layout.addWidget(length_label)
        self.exact_length = QSpinBox()
        self.exact_length.setProperty("stepButtons", True)
        self.exact_length.setRange(0, 1_000_000)
        self.exact_length.setValue(32)
        self.exact_length.setMinimumHeight(38)
        self.exact_length.setAccessibleName("Exact line length in characters")
        length_label.setBuddy(self.exact_length)
        length_layout.addWidget(self.exact_length)
        length_layout.addWidget(self._label(
            "Counts Unicode code points, including spaces, but excludes the line ending. "
            "Use 0 to match empty lines. Length alone also matches ordinary words.", "muted",
        ))
        length_layout.addStretch()
        self.rule_options.addWidget(length_page)

        hash_page = QWidget()
        hash_layout = QVBoxLayout(hash_page)
        hash_layout.setContentsMargins(0, 0, 0, 0)
        hash_layout.setSpacing(8)
        self.hash_checks = {}
        for key, title in (
            ("hex32", "32 hex characters — MD5 / NTLM"),
            ("hex40", "40 hex characters — SHA-1"),
            ("hex64", "64 hex characters — SHA-256"),
            ("hex128", "128 hex characters — SHA-512"),
            ("bcrypt", "bcrypt — $2a$, $2b$, $2x$, $2y$"),
        ):
            checkbox = QCheckBox(title)
            checkbox.setChecked(True)
            self.hash_checks[key] = checkbox
            hash_layout.addWidget(checkbox)
        hash_layout.addWidget(self._label(
            "Checks the entire line's format. Hex means 0–9 and A–F (either case). "
            "These are candidates: format cannot prove a value is a hash or identify its algorithm.",
            "muted",
        ))
        hash_layout.addStretch()
        self.rule_options.addWidget(hash_page)
        options.addWidget(self.rule_options, 1)
        columns.addLayout(options, 1)

        preview = QVBoxLayout()
        preview.setSpacing(10)
        preview.addWidget(self._label("First 20 matches", "section"))
        self.match_preview = QPlainTextEdit()
        self.match_preview.setReadOnly(True)
        self.match_preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.match_preview.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.match_preview.setMinimumWidth(0)
        self.match_preview.setMinimumHeight(160)
        self.match_preview.setAccessibleName("Sample matching lines with original line numbers")
        self.match_preview.setPlaceholderText("Click Search matches to see examples here.")
        preview.addWidget(self.match_preview, 1)
        preview.addWidget(self._label(
            "Search counts all matches. Samples show original line numbers "
            "and up to 256 characters per line.", "muted",
        ))
        columns.addLayout(preview, 1)
        layout.addLayout(columns, 1)
        layout.addWidget(self._label(
            "Search keeps the file unchanged. Removal needs free space up to the file's size "
            "and replaces it after success.",
            "muted",
        ))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.footer = QFrame()
        self.footer.setObjectName("footer")
        footer = QVBoxLayout(self.footer)
        footer.setContentsMargins(14, 12, 14, 12)
        footer.setSpacing(10)
        self.summary_label = self._label("Matches: 0 lines   ·   Other: 0 lines", "section")
        footer.addWidget(self.summary_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setAccessibleName("Wordlist search or cleanup progress")
        footer.addWidget(self.progress_bar)
        self.status_label = self._label("")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        footer.addWidget(self.status_label)

        self.actions = QGridLayout()
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(8)
        self.open_folder_button = QPushButton("Open location")
        self.open_folder_button.setObjectName("quiet")
        self.open_folder_button.setEnabled(False)
        self.open_folder_button.clicked.connect(self._open_folder)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        self.search_button = QPushButton("&Search matches")
        self.search_button.clicked.connect(self._search)
        self.start_button = QPushButton("&Remove matches")
        self.start_button.setToolTip("Remove every matching line and replace the selected file after success.")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self._start)
        footer.addLayout(self.actions)
        outer.addWidget(self.footer)
        self._arrange_actions()

    def _arrange_actions(self):
        buttons = (self.open_folder_button, self.cancel_button, self.search_button, self.start_button)
        for button in buttons:
            self.actions.removeWidget(button)
        for column in range(4):
            self.actions.setColumnStretch(column, 0)
        narrow = self.width() < 760
        for index, button in enumerate(buttons):
            self.actions.addWidget(button, index // 2 if narrow else 0, index % 2 if narrow else index)
        self.actions.setColumnStretch(0, 1)
        if narrow:
            self.actions.setColumnStretch(1, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "actions"):
            self.columns.setDirection(
                QBoxLayout.Direction.TopToBottom if self.width() < 740 else QBoxLayout.Direction.LeftToRight
            )
            self._arrange_actions()

    def is_running(self) -> bool:
        return self._worker is not None

    def _rule(self) -> FilterRule:
        return FilterRule(
            mode=self.rule_mode.currentData(), prefix=self.filter_prefix.text(),
            length=self.exact_length.value(),
            hash_types=tuple(key for key, check in self.hash_checks.items() if check.isChecked()),
        )

    def _input_error(self) -> str:
        if not self.source_file.text().strip():
            return "Choose a wordlist. Selecting a file does not scan or change it."
        try:
            validate_rule(self._rule())
        except (ValueError, UnicodeError) as error:
            return str(error)
        return ""

    def _inputs_changed(self, *_):
        if self.is_running():
            return
        self.rule_options.setCurrentIndex(self.rule_mode.currentIndex())
        error = self._input_error()
        self.start_button.setEnabled(not error)
        self.search_button.setEnabled(not error)
        self.progress_bar.setValue(0)
        self.match_preview.clear()
        self.summary_label.setText("Matches: 0 lines   ·   Other: 0 lines")
        self.status_label.setText(error or "Ready. Search to review matches, or remove them and save.")

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a wordlist to clean", self.source_file.text(),
            "Wordlists (*.txt *.lst *.dic *.dict);;All files (*)",
        )
        if path:
            self.source_file.setText(path)

    def _search(self):
        self._begin(search=True)

    def _start(self):
        self._begin(search=False)

    def _begin(self, *, search):
        if self.is_running():
            return
        error = self._input_error()
        if error:
            self.status_label.setText(error)
            return
        # Do not resolve symlinks here: the backend checks the chosen path itself.
        path = Path(self.source_file.text().strip()).expanduser()
        worker = FilterThread(path, self._rule(), self, search=search)
        self._searching = search
        self._worker = worker
        self._started = time.monotonic()
        self._enable_inputs(False)
        self.start_button.setEnabled(False)
        self.search_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress_bar.setValue(0)
        self.match_preview.clear()
        self.summary_label.setText("Matches: 0 lines   ·   Other: 0 lines")
        self.status_label.setText(
            "Searching; the wordlist will stay unchanged…" if search
            else "Checking the file and available disk space…"
        )
        worker.progress.connect(self._progress)
        worker.completed.connect(self._completed)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._finished)
        self.running_changed.emit(True)
        worker.start()

    def _enable_inputs(self, enabled):
        for widget in (
            self.source_file, self.filter_prefix, self.browse_button,
            self.rule_mode, self.exact_length, *self.hash_checks.values(),
        ):
            widget.setEnabled(enabled)

    @Slot(object)
    def _progress(self, progress):
        self.progress_bar.setValue(progress.processed_bytes * 1000 // max(progress.total_bytes, 1))
        self.summary_label.setText(
            f"Matches: {progress.removed_lines:,} lines   ·   Other: {progress.kept_lines:,} lines"
        )
        if self._worker is not None and self._worker.cancel_event.is_set():
            return
        if progress.processed_bytes == progress.total_bytes:
            self.status_label.setText(
                "Finishing search and closing the file…" if self._searching
                else "Finishing the save and closing the file…"
            )
        else:
            detail = format_progress(progress.processed_bytes, progress.total_bytes,
                                     time.monotonic() - self._started, "bytes")
            self.status_label.setText(
                f"Processed {byte_size(progress.processed_bytes)} of {byte_size(progress.total_bytes)}"
                f"   ·   {detail}"
            )

    @Slot(object)
    def _completed(self, result):
        if self._searching:
            def display(text):
                # Keep samples on one line and make control characters visible.
                return "".join(
                    f"\\x{ord(ch):02x}" if ord(ch) < 32 or ord(ch) == 127
                    else f"\\u{ord(ch):04x}" if ch in "\u2028\u2029" else ch
                    for ch in text
                )

            self.match_preview.setPlainText("\n".join(
                f"{sample.line_number:,}: {display(sample.text)}{'…' if sample.truncated else ''}"
                for sample in result.samples
            ))
            self.summary_label.setText(
                f"Matches: {result.matched_lines:,} lines   ·   Other: {result.kept_lines:,} lines"
            )
        if result.cancelled:
            self.status_label.setText(
                "Search canceled. Counts and samples are partial; the file is unchanged and closed."
                if self._searching else
                "Canceled. The original wordlist is unchanged and the file is closed."
            )
            return
        self._last_output = result.path
        self.open_folder_button.setEnabled(True)
        self.progress_bar.setValue(1000)
        if self._searching:
            self.status_label.setText(
                "Search complete. File unchanged and closed. Remove matching lines to save a cleaned file."
            )
            return
        self.summary_label.setText(
            f"Removed: {result.removed_lines:,} lines   ·   Kept: {result.kept_lines:,} lines"
        )
        if result.removed_lines:
            self.status_label.setText(f"Saved and closed: {result.path}")
        else:
            self.status_label.setText(f"No matching lines. File unchanged and closed: {result.path}")

    @Slot(str)
    def _failed(self, message):
        self.status_label.setText(f"Could not finish. {message}")

    @Slot()
    def _finished(self):
        worker = self._worker
        self._worker = None
        worker.deleteLater()
        self._enable_inputs(True)
        self.cancel_button.setEnabled(False)
        valid = not self._input_error()
        self.start_button.setEnabled(valid)
        self.search_button.setEnabled(valid)
        self.running_changed.emit(False)
        self.idle.emit()

    def cancel(self):
        if self._worker is not None:
            self._worker.cancel_event.set()
            self.cancel_button.setEnabled(False)
            self.status_label.setText(
                "Canceling search…" if self._searching
                else "Canceling cleanup; keeping the original wordlist…"
            )

    def _open_folder(self):
        if self._last_output is not None:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_output.parent))):
                self.status_label.setText(f"Open this folder in your file manager: {self._last_output.parent}")
