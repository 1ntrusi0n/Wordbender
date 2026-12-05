"""Wordbender's Qt6 desktop interface. Run with python wordbender_gui.py."""

from __future__ import annotations

import shutil
import sys
import threading
import time
from datetime import date
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, QThread, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QFont, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QBoxLayout, QButtonGroup, QCheckBox, QDialog, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from generate_Words import LARGE_FILE_BYTES
from wordbender_core import GenerationPlan, GenerationSettings, build_plan, save_plan
from filter_gui import FilterPanel
from combine_gui import CombinePanel
from job_progress import format_progress
from update_gui import UpdateController
from app_info import (
    APP_NAME, AUTHOR, REPOSITORY_URL, VERSION, application_icon,
    configure_windows_identity, default_output_directory,
)
from theme import apply_theme


CHARACTER_GROUP_LABELS = (
    ("1", "Uppercase  A–Z"), ("2", "Lowercase  a–z"),
    ("3", "Numbers  0–9"), ("4", "Symbols  !@#$…"),
    ("5", "International characters"),
)


def readable_size(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if value < 1024 or unit == "PiB":
            return f"{int(value):,} bytes" if unit == "bytes" else f"{value:,.1f} {unit}"
        value /= 1024
    return str(size)


def available_space(directory: Path) -> int:
    """Allow a new output folder while checking the drive it will live on."""
    existing = directory
    while not existing.exists():
        parent = existing.parent
        if parent == existing:
            raise ValueError("Choose an available output drive or folder.")
        existing = parent
    if not existing.is_dir():
        raise ValueError("The output location must be a folder, not a file.")
    return shutil.disk_usage(existing).free


class PreviewThread(QThread):
    ready = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, revision: int, settings: GenerationSettings, directory: Path, parent=None):
        super().__init__(parent)
        self.revision = revision
        self.settings = settings
        self.directory = directory

    def run(self):
        try:
            plan = build_plan(self.settings, max_bytes=available_space(self.directory))
            self.ready.emit(self.revision, plan)
        except Exception as error:
            self.failed.emit(self.revision, str(error))


class GenerationThread(QThread):
    # Python objects preserve counts above Qt's signed 32-bit integer limit.
    progress = Signal(object, object)
    completed = Signal(object)
    failed = Signal(str, object)

    def __init__(self, plan: GenerationPlan, directory: Path, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.directory = directory
        self.cancel_event = threading.Event()

    def run(self):
        try:
            if not self.cancel_event.is_set():
                self.directory.mkdir(parents=True, exist_ok=True)
            result = save_plan(self.plan, self.directory, self.cancel_event, self.progress.emit)
            self.completed.emit(result)
        except Exception as error:
            self.failed.emit(str(error), getattr(error, "partial_path", None))


class KeywordsInput(QPlainTextEdit):
    """A multiline editor retaining the familiar text()/setText() helpers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTabChangesFocus(True)

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text)


class WorkspaceTabs(QTabWidget):
    """Keep existing page/state semantics without the native tab chrome."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(self._size_current_page)

    def _size_current_page(self, *_):
        for index in range(self.count()):
            policy = QSizePolicy.Policy.Preferred if index == self.currentIndex() else QSizePolicy.Policy.Ignored
            self.widget(index).setSizePolicy(QSizePolicy.Policy.Expanding, policy)
        self.updateGeometry()

    def minimumSizeHint(self):
        page = self.currentWidget()
        return QSize(0, page.minimumSizeHint().height() if page is not None else 0)

    def sizeHint(self):
        page = self.currentWidget()
        return page.sizeHint() if page is not None else QSize(480, 400)

    def hasHeightForWidth(self):
        page = self.currentWidget()
        return page is not None and page.hasHeightForWidth()

    def heightForWidth(self, width):
        page = self.currentWidget()
        return page.heightForWidth(width) if page is not None else -1


class MainWindow(QMainWindow):
    def __init__(self, settings=None):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(application_icon())
        self.preferences = settings if settings is not None else QSettings("Wordbender", "Wordbender")
        self.setMinimumSize(560, 420)
        self.resize(1140, 860)
        self._plan = None
        self._revision = 0
        self._preview_thread = None
        self._generation_thread = None
        self._closing = False
        self._last_output = None
        self._generation_started = 0.0
        self.updater = UpdateController(self)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(220)
        self._preview_timer.timeout.connect(self._start_preview)
        self._build_ui()
        self.updater.changed.connect(self._sync_update_controls)
        self.updater.idle.connect(self._tool_idle)
        self._connect_inputs()
        self._settings_changed()
        geometry = self.preferences.value("windowGeometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        self._fit_screen()

    @staticmethod
    def _label(text: str, name: str = "") -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        if name:
            label.setObjectName(name)
        return label

    @staticmethod
    def _text_input(placeholder: str) -> QLineEdit:
        field = QLineEdit()
        field.setPlaceholderText(placeholder)
        # Qt counts UTF-16 units; a Unicode code point may need two units.
        # The backend enforces the actual 128-code-point limit.
        field.setMaxLength(256)
        field.setToolTip("Up to 128 Unicode characters. Spaces are preserved.")
        field.setClearButtonEnabled(True)
        return field

    @staticmethod
    def _length_control(minimum: int, value: int, name: str):
        spin = QSpinBox()
        spin.setProperty("stepButtons", False)
        spin.setRange(minimum, 128)
        spin.setValue(value)
        spin.setSuffix(" chars")
        if minimum == 0:
            spin.setSpecialValueText("None (0)")
        # Qt's styled NoButtons editor collapses to 1 px. Keep standard
        # button geometry and hide those subcontrols in QSS; the large +/-
        # buttons below remain the visible pointer targets.
        spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        spin.lineEdit().setTextMargins(10, 0, 0, 0)
        spin.setMinimumHeight(38)
        spin.setKeyboardTracking(False)
        spin.setAccessibleName(name)
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(spin, 1)
        for text, action_name, action in (("−", "Decrease", spin.stepDown),
                                           ("+", "Increase", spin.stepUp)):
            button = QPushButton(text)
            button.setFixedWidth(36)
            button.setStyleSheet("padding: 7px 0;")
            label = f"{action_name} {name.lower()}"
            button.setAccessibleName(label)
            button.setToolTip(label)
            button.clicked.connect(action)
            row.addWidget(button)
        return spin, container

    @staticmethod
    def _card():
        card = QFrame()
        card.setObjectName("card")
        box = QVBoxLayout(card)
        box.setContentsMargins(22, 20, 22, 20)
        box.setSpacing(14)
        return card, box

    def _build_ui(self):
        central = QWidget()
        central.setObjectName("workspace")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        header_row = QHBoxLayout(header)
        header_row.setContentsMargins(24, 14, 24, 14)
        header_row.setSpacing(14)
        brand_icon = QLabel()
        brand_icon.setPixmap(application_icon().pixmap(42, 42))
        brand_icon.setFixedSize(42, 42)
        header_row.addWidget(brand_icon)
        brand = QVBoxLayout()
        brand.setSpacing(0)
        brand.addWidget(self._label(APP_NAME, "brand"))
        brand.addWidget(self._label("YOUR WORDLIST WORKSPACE", "eyebrow"))
        header_row.addLayout(brand)
        header_row.addStretch()
        header_row.addWidget(self._label(f"v{VERSION}", "version"))
        self.update_button = QPushButton("Update")
        self.update_button.setObjectName("headerButton")
        self.update_button.setVisible(False)
        self.update_button.clicked.connect(self.updater.install)
        header_row.addWidget(self.update_button)
        self.about_button = QPushButton("About")
        self.about_button.setObjectName("headerButton")
        self.about_button.clicked.connect(self._about)
        header_row.addWidget(self.about_button)
        outer.addWidget(header)

        workspace = QVBoxLayout()
        workspace.setContentsMargins(24, 16, 24, 18)
        workspace.setSpacing(14)
        outer.addLayout(workspace, 1)
        self.nav_layout = QGridLayout()
        self.nav_layout.setSpacing(8)
        self.navigation = QButtonGroup(self)
        self.navigation.setExclusive(True)
        self.nav_buttons = []
        for index, text in enumerate(("Combinations", "Word substitutions", "Clean wordlist", "Combine Wordlists")):
            button = QPushButton(text)
            button.setObjectName("nav")
            button.setCheckable(True)
            button.setAccessibleName(f"Open {text.lower()}")
            self.navigation.addButton(button, index)
            self.nav_buttons.append(button)
        self._arrange_navigation()
        workspace.addLayout(self.nav_layout)
        self.content_scroll = QScrollArea()
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content_body = QWidget()
        content = QVBoxLayout(self.content_body)
        content.setContentsMargins(0, 0, 3, 0)
        content.setSpacing(16)
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns.setSpacing(18)
        self.tabs = WorkspaceTabs()
        self.tabs.tabBar().hide()
        self.tabs.setAccessibleName("Wordlist tool")
        self.columns.addWidget(self.tabs, 3)
        self._build_combinations()
        self._build_substitutions()
        self.filter_panel = FilterPanel(self)
        self.tabs.addTab(self.filter_panel, "Clean wordlist")
        self.combine_panel = CombinePanel(self, output_directory=self._directory)
        self.tabs.addTab(self.combine_panel, "Combine Wordlists")
        self.tabs._size_current_page()
        for panel in (self.filter_panel, self.combine_panel):
            panel.running_changed.connect(self._tool_running_changed)
            panel.idle.connect(self._tool_idle)
        self._build_preview()
        self.columns.addWidget(self.preview_card, 2, Qt.AlignmentFlag.AlignTop)
        content.addLayout(self.columns, 1)
        self._build_limits(content)
        self._build_output(content)
        self.content_scroll.setWidget(self.content_body)
        workspace.addWidget(self.content_scroll, 1)
        self._build_footer(workspace)
        # Job controls stay visible outside the scrollable settings area.
        for panel in (self.filter_panel, self.combine_panel):
            workspace.addWidget(panel.footer)
            panel.footer.setVisible(False)
        self.navigation.idClicked.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self._sync_navigation)
        self._sync_navigation()

    def _build_combinations(self):
        page, layout = self._card()
        layout.addWidget(self._label("Build from characters", "pageTitle"))
        layout.addWidget(self._label("Choose your alphabet, then add any fixed text.", "muted"))
        layout.addWidget(self._label("Character sets", "section"))
        groups = QGridLayout()
        groups.setHorizontalSpacing(18)
        groups.setVerticalSpacing(7)
        self.group_checks = {}
        for index, (key, label) in enumerate(CHARACTER_GROUP_LABELS):
            checkbox = QCheckBox(label)
            checkbox.setChecked(key == "2")
            self.group_checks[key] = checkbox
            groups.addWidget(checkbox, index // 2, index % 2, 1, 2 if key == "5" else 1)
        layout.addLayout(groups)
        self.international_note = self._label(
            "International includes Unicode letters, marks, numbers and symbols. Even short lists can be very large.",
            "muted",
        )
        layout.addWidget(self.international_note)
        self.length, length_control = self._length_control(1, 3, "Length")
        length_label = self._label("Generated &length", "section")
        length_label.setBuddy(self.length)
        layout.addWidget(length_label)
        layout.addWidget(length_control)
        self.prefix = self._text_input("Optional text before, e.g. dog")
        self.suffix = self._text_input("Optional text after, e.g. !")
        for text, widget in (("Fixed &prefix", self.prefix), ("Fixed &suffix", self.suffix)):
            label = self._label(text, "section")
            label.setBuddy(widget)
            layout.addWidget(label)
            layout.addWidget(widget)
        layout.addWidget(self._label("Fixed text stays unchanged. Blank fields add nothing.", "muted"))
        layout.addStretch()
        self.tabs.addTab(page, "Combinations")

    def _build_substitutions(self):
        page, layout = self._card()
        layout.addWidget(self._label("Start with your words", "pageTitle"))
        layout.addWidget(self._label("One keyword per line. Build variations of each word in order.", "muted"))
        label = self._label("&Keywords", "section")
        self.word = KeywordsInput()
        self.word.setAccessibleName("Keywords, one per line; up to 128 characters per keyword and 1000 unique keywords")
        self.word.setPlaceholderText("Password\nSummer\nCoffee")
        self.word.setMinimumHeight(96)
        self.word.setMaximumHeight(140)
        self.word.setToolTip("Up to 1,000 unique keywords and 128 Unicode characters per keyword. Empty lines and repeated keywords are ignored; spaces are preserved.")
        label.setBuddy(self.word)
        layout.addWidget(label)
        layout.addWidget(self.word)
        layout.addWidget(self._label("Substitutions include a → @, e → 3 and s → $.", "muted"))
        self.include_case = QCheckBox("Include uppercase / lowercase variants")
        self.include_accents = QCheckBox("Include accented letter variants")
        self.include_accents.setToolTip("Accents use single precomposed letters.")
        layout.addWidget(self.include_case)
        layout.addWidget(self.include_accents)
        self.word_order_note = self._label("", "muted")
        layout.addWidget(self.word_order_note)
        layout.addWidget(self._label("Extra characters", "section"))
        layout.addWidget(self._label("Optional. Leave either side at 0 to add nothing.", "muted"))
        self.before_length, before_control = self._length_control(0, 0, "Characters before")
        self.after_length, after_control = self._length_control(0, 0, "Characters after")
        lengths = QGridLayout()
        lengths.setHorizontalSpacing(16)
        for column, (text, spin, control) in enumerate((
            ("&Before word", self.before_length, before_control),
            ("&After word", self.after_length, after_control),
        )):
            label = self._label(text)
            label.setBuddy(spin)
            lengths.addWidget(label, 0, column)
            lengths.addWidget(control, 1, column)
            lengths.setColumnStretch(column, 1)
        layout.addLayout(lengths)
        self.padding_options = QWidget()
        padding = QVBoxLayout(self.padding_options)
        padding.setContentsMargins(0, 0, 0, 0)
        padding.addWidget(self._label("Characters to use on both sides", "section"))
        groups = QGridLayout()
        self.padding_group_checks = {}
        for index, (key, text) in enumerate(CHARACTER_GROUP_LABELS):
            checkbox = QCheckBox(text)
            checkbox.setChecked(key != "5")
            self.padding_group_checks[key] = checkbox
            groups.addWidget(checkbox, index // 2, index % 2, 1, 2 if key == "5" else 1)
        padding.addLayout(groups)
        self.padding_international_note = self._label(
            "International lengths count Unicode code points; output can grow quickly.", "muted"
        )
        padding.addWidget(self.padding_international_note)
        layout.addWidget(self.padding_options)
        layout.addWidget(self._label("Append suffixes", "section"))
        layout.addWidget(self._label("Add a number or year, optionally followed by a symbol. The plain word is included too.", "muted"))
        self.append_numbers = QCheckBox("Numbers")
        self.number_start = self._range_spin(0, 2**31 - 1, 0, "First number")
        self.number_end = self._range_spin(0, 2**31 - 1, 99, "Last number")
        self.append_years = QCheckBox("Years")
        current_year = date.today().year
        self.year_start = self._range_spin(1, 9999, current_year - 6, "First year")
        self.year_end = self._range_spin(1, 9999, current_year, "Last year")
        self.append_symbols = QCheckBox("Symbols")
        self.symbols = QLineEdit("!@#$?")
        self.symbols.setAccessibleName("Suffix symbols, one choice per character")
        self.symbols.setMaxLength(256)
        for check, first, last in (
            (self.append_numbers, self.number_start, self.number_end),
            (self.append_years, self.year_start, self.year_end),
        ):
            row = QHBoxLayout()
            check.setMinimumWidth(90)
            row.addWidget(check)
            row.addWidget(first, 1)
            row.addWidget(self._label("to", "muted"))
            row.addWidget(last, 1)
            layout.addLayout(row)
        row = QHBoxLayout()
        self.append_symbols.setMinimumWidth(90)
        row.addWidget(self.append_symbols)
        row.addWidget(self.symbols, 1)
        layout.addLayout(row)
        self.tabs.addTab(page, "Substitutions")

    @staticmethod
    def _range_spin(minimum, maximum, value, name):
        spin = QSpinBox()
        spin.setProperty("stepButtons", True)
        spin.setRange(minimum, maximum)
        spin.setValue(value)
        spin.setKeyboardTracking(False)
        spin.setAccessibleName(name)
        spin.setMinimumWidth(70)
        return spin

    def _build_preview(self):
        self.preview_card, layout = self._card()
        self.preview_card.setMinimumWidth(0)
        self.preview_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        title = QHBoxLayout()
        title.addWidget(self._label("Live preview", "section"))
        title.addStretch()
        title.addWidget(self._label("UTF-8", "badge"))
        layout.addLayout(title)
        self.count_label = self._label("Calculating…", "count")
        self.size_label = self._label("", "muted")
        layout.addWidget(self.count_label)
        layout.addWidget(self.size_label)
        self.samples = QPlainTextEdit()
        self.samples.setReadOnly(True)
        self.samples.setAccessibleName("First generated results")
        self.samples.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.samples.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.samples.setPlaceholderText("Your results will appear here.")
        self.samples.setMinimumHeight(180)
        layout.addWidget(self.samples)
        self.preview_note = self._label("Showing the first 8 results.", "muted")
        layout.addWidget(self.preview_note)

    def _build_limits(self, parent_layout):
        self.limits_card, layout = self._card()
        heading = QHBoxLayout()
        heading.addWidget(self._label("Output limits", "section"))
        heading.addStretch()
        heading.addWidget(self._label("OPTIONAL", "muted"))
        layout.addLayout(heading)
        self.limit_rows = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.limit_rows.setSpacing(18)
        self.use_min_length = QCheckBox("Minimum final length")
        self.min_length = self._range_spin(1, 1_000_000, 1, "Minimum final length")
        self.use_max_length = QCheckBox("Maximum final length")
        self.max_length = self._range_spin(1, 1_000_000, 64, "Maximum final length")
        self.use_max_results = QCheckBox("Maximum entries")
        self.max_results = QLineEdit("1000000")
        self.max_results.setMaxLength(19)
        self.max_results.setAccessibleName("Maximum generated entries")
        self.max_results.setToolTip("A positive whole number, up to 9,223,372,036,854,775,807. Only the first matching entries are saved.")
        for check, field in (
            (self.use_min_length, self.min_length),
            (self.use_max_length, self.max_length),
            (self.use_max_results, self.max_results),
        ):
            group = QVBoxLayout()
            group.setSpacing(6)
            group.addWidget(check)
            group.addWidget(field)
            self.limit_rows.addLayout(group, 1)
        layout.addLayout(self.limit_rows)
        layout.addWidget(self._label("Final length includes fixed text, extra characters, and suffixes. Limits apply to both generation modes.", "muted"))
        parent_layout.addWidget(self.limits_card)

    def _build_output(self, parent_layout):
        self.output_card, layout = self._card()
        label = self._label("Output &folder", "section")
        layout.addWidget(label)
        row = QHBoxLayout()
        remembered = self.preferences.value("outputFolder", str(default_output_directory()))
        self.output_folder = QLineEdit(str(remembered))
        self.output_folder.setAccessibleName("Output folder")
        label.setBuddy(self.output_folder)
        self.browse_button = QPushButton("Browse…")
        self.browse_button.clicked.connect(self._browse)
        row.addWidget(self.output_folder, 1)
        row.addWidget(self.browse_button)
        layout.addLayout(row)
        layout.addWidget(self._label("One result per line. Existing output files are kept.", "muted"))
        parent_layout.addWidget(self.output_card)

    def _build_footer(self, parent_layout):
        self.generation_footer = QFrame()
        self.generation_footer.setObjectName("footer")
        footer = QVBoxLayout(self.generation_footer)
        footer.setContentsMargins(16, 12, 16, 12)
        footer.setSpacing(9)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setAccessibleName("Generation progress")
        footer.addWidget(self.progress_bar)
        self.status_label = self._label("Choose your settings to get started.")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        footer.addWidget(self.status_label)
        self.action_bar = QWidget()
        actions = QHBoxLayout(self.action_bar)
        actions.setContentsMargins(0, 0, 0, 0)
        self.open_folder_button = QPushButton("Open output folder")
        self.open_folder_button.setObjectName("quiet")
        self.open_folder_button.setEnabled(False)
        self.open_folder_button.clicked.connect(self._open_folder)
        actions.addWidget(self.open_folder_button)
        actions.addStretch()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel_generation)
        actions.addWidget(self.cancel_button)
        self.generate_button = QPushButton("Generate wordlist")
        self.generate_button.setObjectName("primary")
        self.generate_button.setEnabled(False)
        self.generate_button.clicked.connect(self._generate)
        actions.addWidget(self.generate_button)
        footer.addWidget(self.action_bar)
        parent_layout.addWidget(self.generation_footer)

    def _sync_navigation(self, *_):
        generating = self._generation_thread is not None
        active_tool = next((index for index, panel in ((2, self.filter_panel), (3, self.combine_panel))
                            if panel.is_running()), None)
        for index, button in enumerate(self.nav_buttons):
            button.setChecked(index == self.tabs.currentIndex())
            button.setEnabled(not self.updater.busy and not generating and (active_tool is None or index == active_tool))
            self.tabs.setTabEnabled(index, active_tool is None or index == active_tool)
        self._sync_update_controls()

    def _jobs_running(self):
        return (self._generation_thread is not None or self.filter_panel.is_running()
                or self.combine_panel.is_running())

    def _sync_update_controls(self):
        self.update_button.setVisible(self.updater.release is not None and self.updater.enabled)
        self.update_button.setEnabled(not self._jobs_running() and self.updater.worker is None and not self._closing)
        self.update_button.setToolTip(self.updater.status)
        self.filter_panel.footer.setEnabled(not self.updater.busy)
        self.combine_panel.footer.setEnabled(not self.updater.busy)
        if self.updater.busy:
            self.tabs.setEnabled(False)
            self.generate_button.setEnabled(False)
            for button in self.nav_buttons:
                button.setEnabled(False)
        elif not self._jobs_running() and not self._closing:
            self.tabs.setEnabled(True)
            self.generate_button.setEnabled(self._plan is not None and self._plan.total > 0)
            for button in self.nav_buttons:
                button.setEnabled(True)

    def _arrange_navigation(self):
        for button in self.nav_buttons:
            self.nav_layout.removeWidget(button)
        for column in range(5):
            self.nav_layout.setColumnStretch(column, 0)
        narrow = self.width() < 800
        for index, button in enumerate(self.nav_buttons):
            self.nav_layout.addWidget(button, index // 2 if narrow else 0, index % 2 if narrow else index)
        self.nav_layout.setColumnStretch(0 if narrow else 4, 1)
        if narrow:
            self.nav_layout.setColumnStretch(1, 1)

    def _fit_screen(self):
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        margin = 24
        width = min(self.width(), max(400, available.width() - margin))
        height = min(self.height(), max(360, available.height() - margin))
        self.setMinimumSize(min(560, width), min(420, height))
        self.resize(width, height)
        frame = self.frameGeometry()
        if not available.contains(frame):
            self.move(available.x() + max(0, (available.width() - frame.width()) // 2),
                      available.y() + max(0, (available.height() - frame.height()) // 2))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "nav_layout"):
            self._arrange_navigation()
        if hasattr(self, "columns"):
            narrow = self.width() < 980
            self.columns.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
            self.limit_rows.setDirection(QBoxLayout.Direction.TopToBottom if self.width() < 800 else QBoxLayout.Direction.LeftToRight)
            self.tabs.updateGeometry()

    def _about(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"About {APP_NAME}")
        dialog.setWindowIcon(application_icon())
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)
        title = self._label(f"{APP_NAME} {VERSION}", "pageTitle")
        banner = QHBoxLayout()
        icon = QLabel()
        icon.setPixmap(application_icon().pixmap(64, 64))
        icon.setFixedSize(64, 64)
        banner.addWidget(icon)
        banner.addWidget(title, 1)
        layout.addLayout(banner)
        layout.addWidget(self._label(f"Created by {AUTHOR}", "section"))
        layout.addWidget(self._label("Build, explore, clean, and combine wordlists in a focused desktop workspace.", "muted"))
        repository = QLabel(f'<a href="{REPOSITORY_URL}">{REPOSITORY_URL}</a>')
        repository.setOpenExternalLinks(True)
        repository.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        layout.addWidget(repository)
        updates = QCheckBox("Check for updates automatically")
        updates.setObjectName("autoUpdates")
        updates.setChecked(self.updater.enabled)
        updates.toggled.connect(self.updater.set_enabled)
        layout.addWidget(updates)
        update_status = self._label(self.updater.status, "muted")
        update_status.setMaximumWidth(460)
        refresh_status = lambda: update_status.setText(self.updater.status)
        self.updater.changed.connect(refresh_status)
        layout.addWidget(update_status)
        credit = QLabel('Logo by <a href="https://icons8.com/">Icons8</a>')
        credit.setObjectName("logoCredit")
        credit.setOpenExternalLinks(True)
        credit.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        layout.addWidget(credit)
        close = QPushButton("Close")
        close.setObjectName("primary")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()
        self.updater.changed.disconnect(refresh_status)
        dialog.deleteLater()

    def _connect_inputs(self):
        self.tabs.currentChanged.connect(self._settings_changed)
        for checkbox in (*self.group_checks.values(), *self.padding_group_checks.values(),
                         self.include_case, self.include_accents, self.append_numbers,
                         self.append_years, self.append_symbols, self.use_min_length,
                         self.use_max_length, self.use_max_results):
            checkbox.toggled.connect(self._settings_changed)
        for spin in (self.length, self.before_length, self.after_length, self.number_start,
                     self.number_end, self.year_start, self.year_end, self.min_length, self.max_length):
            spin.valueChanged.connect(self._settings_changed)
        for field in (self.prefix, self.suffix, self.word, self.output_folder, self.symbols, self.max_results):
            field.textChanged.connect(self._settings_changed)

    def _settings(self) -> GenerationSettings:
        maximum = None
        if self.use_max_results.isChecked():
            text = self.max_results.text().strip()
            if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 2**63 - 1:
                raise ValueError("Maximum entries must be a whole number from 1 to 9,223,372,036,854,775,807.")
            maximum = int(text)
        # Qt normalizes actual paragraph breaks to U+2029 in raw text. Unlike
        # toPlainText()/splitlines(), this preserves NBSP and rejects embedded
        # controls through the core's printable-keyword validation.
        text = self.word.document().toRawText()
        words = tuple(text.split("\u2029")) if text else ()
        return GenerationSettings(
            mode="combinations" if self.tabs.currentIndex() == 0 else "substitutions",
            groups=tuple(key for key, check in self.group_checks.items() if check.isChecked()),
            length=self.length.value(), prefix=self.prefix.text(), suffix=self.suffix.text(),
            word=words[0] if len(words) == 1 else "", words=words,
            include_case=self.include_case.isChecked(),
            include_accents=self.include_accents.isChecked(),
            before_length=self.before_length.value(), after_length=self.after_length.value(),
            padding_groups=tuple(key for key, check in self.padding_group_checks.items() if check.isChecked()),
            append_numbers=self.append_numbers.isChecked(),
            number_start=self.number_start.value(), number_end=self.number_end.value(),
            append_years=self.append_years.isChecked(),
            year_start=self.year_start.value(), year_end=self.year_end.value(),
            append_symbols=self.append_symbols.isChecked(), symbols=self.symbols.text(),
            min_length=self.min_length.value() if self.use_min_length.isChecked() else None,
            max_length=self.max_length.value() if self.use_max_length.isChecked() else None,
            max_results=maximum,
        )

    def _directory(self) -> Path:
        text = self.output_folder.text().strip()
        if not text:
            raise ValueError("Choose an output folder.")
        return Path(text).expanduser().resolve()

    def _settings_changed(self, *_):
        self._revision += 1
        self._plan = None
        self.generate_button.setEnabled(False)
        is_filter = self.tabs.currentIndex() == 2
        is_combine = self.tabs.currentIndex() == 3
        is_generator = self.tabs.currentIndex() in (0, 1)
        for widget in (self.preview_card, self.output_card, self.limits_card, self.generation_footer):
            widget.setVisible(is_generator)
        self.filter_panel.footer.setVisible(is_filter)
        self.combine_panel.footer.setVisible(is_combine)
        for check, fields in (
            (self.append_numbers, (self.number_start, self.number_end)),
            (self.append_years, (self.year_start, self.year_end)),
            (self.append_symbols, (self.symbols,)),
            (self.use_min_length, (self.min_length,)),
            (self.use_max_length, (self.max_length,)),
            (self.use_max_results, (self.max_results,)),
        ):
            for field in fields:
                field.setEnabled(check.isChecked())
        self.tabs.updateGeometry()
        if not is_generator:
            self._preview_timer.stop()
            return
        self.count_label.setText("Calculating…")
        self.size_label.clear()
        self.samples.clear()
        self.international_note.setVisible(self.group_checks["5"].isChecked())
        has_padding = self.before_length.value() > 0 or self.after_length.value() > 0
        self.padding_options.setEnabled(has_padding)
        self.padding_options.setVisible(has_padding)
        self.padding_international_note.setVisible(self.padding_group_checks["5"].isChecked())
        self.word_order_note.setText(
            "Every word variation gets the selected extra characters."
            if has_padding else
            "The original word comes first; positions vary independently."
        )
        self.preview_note.setText("Updating preview…")
        self.status_label.setText("Checking settings and available disk space…")
        self.progress_bar.setValue(0)
        self._preview_timer.start()

    @Slot()
    def _start_preview(self):
        if self._closing or self._generation_thread is not None or self.tabs.currentIndex() not in (0, 1):
            return
        # One preview at a time; edits are coalesced and stale results ignored.
        if self._preview_thread is not None:
            return
        try:
            directory = self._directory()
            settings = self._settings()
        except (ValueError, OSError) as error:
            self._preview_failed(self._revision, str(error))
            return
        worker = PreviewThread(self._revision, settings, directory, self)
        self._preview_thread = worker
        worker.ready.connect(self._preview_ready)
        worker.failed.connect(self._preview_failed)
        worker.finished.connect(self._preview_finished)
        worker.start()

    @Slot(int, object)
    def _preview_ready(self, revision, plan):
        if revision != self._revision or self._closing:
            return
        self._plan = plan
        self.count_label.setText(f"{plan.total:,} results")
        self.size_label.setText(
            f"{readable_size(plan.size_bytes)} · {plan.size_bytes:,} bytes"
            if plan.size_bytes >= 1024 else f"{plan.size_bytes:,} bytes exact file size"
        )
        self.size_label.setToolTip(f"Exactly {plan.size_bytes:,} UTF-8 bytes, including line breaks.")
        self.samples.setPlainText("\n".join(plan.samples))
        self.preview_note.setText(f"Showing the first {len(plan.samples)} of {plan.total:,} results.")
        self.preview_note.setToolTip("")
        if plan.capped:
            digits = str(plan.available_count)
            available = f"{digits[0]}.{digits[1:3]} × 10^{len(digits) - 1}" if len(digits) > 18 else f"{plan.available_count:,}"
            self.preview_note.setText(
                f"Showing the first {len(plan.samples)} results. Limited to {plan.total:,} of {available} matching entries."
            )
            self.preview_note.setToolTip(f"Exactly {plan.available_count:,} matching entries before the maximum-entry limit.")
        self.status_label.setText(
            "Large output. You’ll be asked to confirm before saving."
            if plan.size_bytes >= LARGE_FILE_BYTES else "Ready to generate."
        )
        if not plan.total:
            self.status_label.setText("No entries match your final-length limits. Adjust the limits to generate a wordlist.")
        self.generate_button.setEnabled(self._generation_thread is None and plan.total > 0 and not self.updater.busy)

    @Slot(int, str)
    def _preview_failed(self, revision, message):
        if revision != self._revision or self._closing:
            return
        self._plan = None
        self.count_label.setText("Check your settings")
        self.size_label.clear()
        self.samples.clear()
        self.preview_note.setText("Adjust the settings to see a preview.")
        self.status_label.setText(message)
        self.generate_button.setEnabled(False)

    @Slot()
    def _preview_finished(self):
        worker = self._preview_thread
        self._preview_thread = None
        stale = worker.revision != self._revision
        worker.deleteLater()
        if self._closing:
            self._finish_close()
        elif stale and self.tabs.currentIndex() in (0, 1):
            self._preview_timer.start()

    def _browse(self):
        directory = QFileDialog.getExistingDirectory(self, "Choose output folder", self.output_folder.text())
        if directory:
            self.output_folder.setText(directory)

    def _generate(self):
        if (self._plan is None or not self._plan.total or self._generation_thread is not None
                or self.filter_panel.is_running() or self.combine_panel.is_running() or self.updater.busy):
            return
        plan = self._plan
        if plan.size_bytes >= LARGE_FILE_BYTES:
            answer = QMessageBox.question(
                self, "Generate a large wordlist?",
                f"This will save {plan.total:,} results and use {readable_size(plan.size_bytes)}.\n\n"
                "Generation may take a long time. You can cancel and keep the partial file.\n\nContinue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            directory = self._directory()
        except (ValueError, OSError) as error:
            self.status_label.setText(str(error))
            return
        self._preview_timer.stop()
        self.tabs.setEnabled(False)
        self.output_card.setEnabled(False)
        self.limits_card.setEnabled(False)
        self.generate_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress_bar.setValue(0)
        self.status_label.setText("Starting generation…")
        worker = GenerationThread(plan, directory, self)
        self._generation_started = time.monotonic()
        self._generation_thread = worker
        self._sync_navigation()
        worker.progress.connect(self._generation_progress)
        worker.completed.connect(self._generation_completed)
        worker.failed.connect(self._generation_failed)
        worker.finished.connect(self._generation_finished)
        worker.start()

    @Slot(object, object)
    def _generation_progress(self, written, total):
        self.progress_bar.setValue(written * 1000 // max(total, 1))
        if not self._generation_thread.cancel_event.is_set():
            detail = format_progress(written, total, time.monotonic() - self._generation_started)
            self.status_label.setText(f"Saving {written:,} of {total:,} results · {detail}")

    @Slot(object)
    def _generation_completed(self, result):
        if result.path is not None:
            self._last_output = result.path
            self.open_folder_button.setEnabled(True)
        if result.cancelled:
            message = f"Cancelled after {result.written:,} results."
            if result.path is not None:
                message += f" Partial file: {result.path}"
            self.status_label.setText(message)
        else:
            self.progress_bar.setValue(1000)
            self.status_label.setText(f"Saved {result.written:,} results to {result.path}")

    @Slot(str, object)
    def _generation_failed(self, message, partial_path):
        if partial_path is not None:
            self._last_output = partial_path
            self.open_folder_button.setEnabled(True)
            message += f"\nPartial file kept: {partial_path}"
        self.status_label.setText(f"Could not finish: {message}")

    @Slot()
    def _generation_finished(self):
        worker = self._generation_thread
        self._generation_thread = None
        worker.deleteLater()
        self.tabs.setEnabled(True)
        self.output_card.setEnabled(True)
        self.limits_card.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.generate_button.setEnabled(self._plan is not None and self._plan.total > 0)
        self._sync_navigation()
        if self._closing:
            self._finish_close()

    def _cancel_generation(self):
        if self._generation_thread is not None:
            self._generation_thread.cancel_event.set()
            self.cancel_button.setEnabled(False)
            self.status_label.setText("Stopping and keeping the partial file…")

    def _open_folder(self):
        if self._last_output is not None:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_output.parent))):
                self.status_label.setText(f"Open this folder in your file manager: {self._last_output.parent}")

    def _finish_close(self):
        if (self._preview_thread is None and self._generation_thread is None
                and not self.filter_panel.is_running() and not self.combine_panel.is_running()
                and self.updater.worker is None):
            QTimer.singleShot(0, self.close)

    @Slot(bool)
    def _tool_running_changed(self, running):
        self._sync_navigation()

    @Slot()
    def _tool_idle(self):
        if self._closing:
            self._finish_close()

    def closeEvent(self, event: QCloseEvent):
        self._closing = True
        self._preview_timer.stop()
        if (self._preview_thread is not None or self._generation_thread is not None
                or self.filter_panel.is_running() or self.combine_panel.is_running() or self.updater.worker is not None):
            self._cancel_generation()
            self.filter_panel.cancel()
            self.combine_panel.cancel()
            self.updater.cancel()
            self.centralWidget().setEnabled(False)
            event.ignore()
        else:
            if not self.updater.commit_install():
                self._closing = False
                self.centralWidget().setEnabled(True)
                self._sync_navigation()
                event.ignore()
                return
            self.preferences.setValue("windowGeometry", self.saveGeometry())
            if self.output_folder.text().strip():
                self.preferences.setValue("outputFolder", self.output_folder.text().strip())
            event.accept()


def configure_application(app: QApplication):
    configure_windows_identity()
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setOrganizationName(APP_NAME)
    app.setWindowIcon(application_icon())
    apply_theme(app)


def main() -> int:
    app = QApplication(sys.argv)
    configure_application(app)
    if "--smoke-test" in sys.argv:
        index = sys.argv.index("--smoke-test")
        if index + 1 >= len(sys.argv) or sys.argv[index + 1].startswith("--"):
            print("--smoke-test requires a report path.", file=sys.stderr)
            return 2
        from packaged_smoke import run_smoke_test
        return run_smoke_test(Path(sys.argv[index + 1]), app)
    window = MainWindow()
    window.show()
    if "--update-result" in sys.argv:
        index = sys.argv.index("--update-result")
        if index + 1 < len(sys.argv):
            from wordbender_update import StagedUpdate, update_result
            try:
                result = update_result(sys.argv[index + 1])
                message = (f"Updated to Wordbender {result['version']}." if result["state"] == "complete"
                           else "The update could not be installed.")
                if result.get("error"):
                    message += "\n" + result["error"]
                QTimer.singleShot(0, lambda text=message: QMessageBox.information(window, "Wordbender update", text))
                if not result.get("backup_dir"):
                    staging = Path(sys.argv[index + 1]).absolute().parent
                    def clean_update():
                        try:
                            StagedUpdate(staging, staging / "Wordbender", result["version"]).cleanup()
                        except (OSError, ValueError):
                            pass
                    QTimer.singleShot(5000, clean_update)
            except (OSError, ValueError, KeyError):
                pass
    QTimer.singleShot(500, window.updater.check)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
