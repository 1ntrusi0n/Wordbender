"""Integration coverage for the Wordbender workspace and recipe controls."""

import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QThread, QTimer, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

import filter_gui
import wordbender_gui as gui
from app_info import AUTHOR, REPOSITORY_URL, VERSION


class WordbenderWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        for name in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf"):
            path = Path("C:/Windows/Fonts") / name
            if path.exists():
                QFontDatabase.addApplicationFont(str(path))
        gui.configure_application(cls.app)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.preferences = QSettings(str(self.directory / "preferences.ini"), QSettings.Format.IniFormat)
        self.errors = []
        hook = patch("sys.excepthook", side_effect=lambda kind, value, tb: self.errors.append(value))
        hook.start()
        self.addCleanup(hook.stop)
        self.window = gui.MainWindow(settings=self.preferences)
        self.window.output_folder.setText(str(self.directory / "output"))
        self.window.resize(1140, 860)
        self.window.show()

    def wait(self, condition, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return
            time.sleep(0.005)
        self.fail(f"Window did not reach the expected state: {self.window.status_label.text()}")

    def preview(self, valid=True):
        if valid:
            self.wait(lambda: self.window._plan is not None and self.window._preview_thread is None)
            return self.window._plan
        self.wait(lambda: self.window.count_label.text() == "Check your settings"
                  and self.window._preview_thread is None)
        self.assertFalse(self.window.generate_button.isEnabled())

    def tearDown(self):
        self.window.close()
        self.wait(lambda: self.window._preview_thread is None
                  and self.window._generation_thread is None
                  and not self.window.filter_panel.is_running())
        self.window.close()
        self.assertFalse(any(worker.isRunning() for worker in self.window.findChildren(QThread)))
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(self.errors, [])

    def test_multiple_keywords_and_suffix_controls_save_exact_preview_recipe(self):
        w = self.window
        w.nav_buttons[1].click()
        w.word.setText("m\n\n m \nm")
        w.append_numbers.setChecked(True)
        w.number_start.setValue(2)
        w.number_end.setValue(3)
        w.append_years.setChecked(True)
        w.year_start.setValue(2025)
        w.year_end.setValue(2025)
        w.append_symbols.setChecked(True)
        w.symbols.setText("!?")
        plan = self.preview()
        suffixes = ("", "!", "?", "2", "2!", "2?", "3", "3!", "3?", "2025", "2025!", "2025?")
        expected = tuple(seed + suffix for seed in ("m", " m ") for suffix in suffixes)
        self.assertEqual(plan.samples, expected[:8])
        self.assertEqual(plan.total, len(expected))
        w.generate_button.click()
        self.wait(lambda: w._generation_thread is None)
        self.assertEqual(w._last_output.read_bytes(), ("\n".join(expected) + "\n").encode("utf-8"))
        self.assertEqual(w._last_output.stat().st_size, plan.size_bytes)

    def test_raw_keywords_preserve_nbsp_and_validate_embedded_controls(self):
        w = self.window
        w.nav_buttons[1].click()
        w.word.setText("x\u00a0y\r\nz")
        self.assertEqual(w._settings().words, ("x\u00a0y", "z"))
        self.preview(valid=False)
        self.assertIn("control characters", w.status_label.text().lower())
        for character in ("\v", "\f", "\x85", "\u2028"):
            with self.subTest(character=repr(character)):
                w.word.setText("x" + character + "y")
                self.assertEqual(w._settings().words, ("x" + character + "y",))
                self.preview(valid=False)

    def test_common_limits_apply_to_both_modes_and_disable_zero_results(self):
        w = self.window
        for mode in (0, 1):
            with self.subTest(mode=mode):
                w.tabs.setCurrentIndex(mode)
                w.word.setText("x")
                w.use_min_length.setChecked(True)
                w.min_length.setValue(10)
                plan = self.preview()
                self.assertEqual(plan.total, 0)
                self.assertFalse(w.generate_button.isEnabled())
                self.assertIn("No entries match", w.status_label.text())
                w.use_min_length.setChecked(False)
                self.assertGreater(self.preview().total, 0)
        w.use_max_results.setChecked(True)
        w.max_results.setText("3000000000")
        self.assertEqual(self.preview().settings.max_results, 3_000_000_000)
        w.max_results.setText("0")
        self.preview(valid=False)
        self.assertIn("Maximum entries", w.status_label.text())
        w.max_results.setText("9223372036854775808")
        self.preview(valid=False)

    def test_huge_available_universe_has_compact_note_and_exact_tooltip(self):
        w = self.window
        w.use_max_results.setChecked(True)
        w.max_results.setText("10")
        w.length.setValue(128)
        plan = self.preview()
        self.assertTrue(plan.capped)
        self.assertEqual(plan.total, 10)
        self.assertGreater(len(str(plan.available_count)), 100)
        self.assertLess(len(w.preview_note.text()), 150)
        self.assertIn(f"{plan.available_count:,}", w.preview_note.toolTip())
        self.assertIn(f"{plan.size_bytes:,} bytes", w.size_label.text())

    def test_cleanup_navigation_lock_and_persistent_cancel_on_narrow_window(self):
        w = self.window
        self.preview()
        w.resize(700, 600)
        w.nav_buttons[2].click()
        source = self.directory / "input.txt"
        source.write_bytes(b"keep\n$2a$08$remove\n")
        panel = w.filter_panel
        panel.source_file.setText(str(source))
        started = threading.Event()
        search = filter_gui.search_wordlist

        def held_search(path, rule, cancel, progress):
            started.set()
            cancel.wait(timeout=5)
            return search(path, rule, cancel, progress)

        with patch.object(filter_gui, "search_wordlist", side_effect=held_search):
            panel.search_button.click()
            self.wait(started.is_set)
            self.assertFalse(w.nav_buttons[0].isEnabled())
            self.assertFalse(w.nav_buttons[1].isEnabled())
            self.assertFalse(w.nav_buttons[3].isEnabled())
            self.assertFalse(w.tabs.isTabEnabled(3))
            self.assertTrue(panel.cancel_button.isEnabled())
            self.assertFalse(w.content_scroll.isAncestorOf(panel.footer))
            w.content_scroll.verticalScrollBar().setValue(999999)
            self.app.processEvents()
            self.assertFalse(panel.cancel_button.visibleRegion().isEmpty())
            panel.cancel_button.click()
            self.wait(lambda: not panel.is_running())
        self.assertEqual(source.read_bytes(), b"keep\n$2a$08$remove\n")
        w.nav_buttons[0].click()
        self.preview()
        self.assertTrue(w.generation_footer.isVisible())
        self.assertFalse(panel.footer.isVisible())

    def test_spin_editors_are_wide_enough_to_display_values(self):
        w = self.window
        self.preview()
        self.assertFalse(w.tabs.tabBar().isVisible())
        for index, names in ((0, ("length",)), (1, ("before_length", "after_length", "number_start", "year_start"))):
            w.tabs.setCurrentIndex(index)
            self.wait(lambda: all(getattr(w, name).lineEdit().height() > 10 for name in names))
            for name in names:
                spin = getattr(w, name)
                self.assertGreater(spin.lineEdit().width(), 40, name)
                self.assertGreater(spin.lineEdit().height(), 10, name)
        self.assertEqual(w.before_length.text(), "None (0)")

    def test_keyboard_navigation_leaves_keywords_and_opens_tools_and_about(self):
        w = self.window
        w.activateWindow()
        w.nav_buttons[0].setFocus()
        self.app.processEvents()
        QTest.keyClick(w.nav_buttons[0], Qt.Key.Key_Right)
        self.assertEqual(w.tabs.currentIndex(), 1)
        w.word.setText("example")
        w.word.setFocus()
        self.app.processEvents()
        QTest.keyClick(w.word, Qt.Key.Key_Tab)
        self.assertFalse(w.word.hasFocus())
        self.assertEqual(w.word.text(), "example")
        opened = []

        def dismiss_about():
            dialog = self.app.activeModalWidget()
            if dialog is not None:
                opened.append(dialog.windowTitle())
                dialog.accept()

        w.about_button.setFocus()
        QTimer.singleShot(30, dismiss_about)
        QTest.keyClick(w.about_button, Qt.Key.Key_Space)
        self.assertEqual(len(opened), 1)

    def test_only_output_and_geometry_are_persisted(self):
        w = self.window
        w.tabs.setCurrentIndex(1)
        w.word.setText("private seed")
        w.append_symbols.setChecked(True)
        self.preview()
        expected_folder = w.output_folder.text()
        w.close()
        self.preferences.sync()
        self.assertEqual(set(self.preferences.allKeys()), {"windowGeometry", "outputFolder"})
        second = gui.MainWindow(settings=self.preferences)
        try:
            self.assertEqual(second.output_folder.text(), expected_folder)
            self.assertEqual(second.word.text(), "")
            self.assertFalse(second.append_symbols.isChecked())
        finally:
            second.close()
            second.deleteLater()

    def test_about_has_identity_repository_and_visible_icon(self):
        captured = {}

        def inspect():
            dialog = self.app.activeModalWidget()
            captured["labels"] = [label.text() for label in dialog.findChildren(QLabel)]
            captured["icons"] = [label for label in dialog.findChildren(QLabel) if not label.pixmap().isNull()]
            dialog.accept()

        QTimer.singleShot(30, inspect)
        self.window.about_button.click()
        text = "\n".join(captured["labels"])
        self.assertIn("Created by " + AUTHOR, text)
        self.assertIn(VERSION, text)
        self.assertIn(REPOSITORY_URL, text)
        self.assertTrue(captured["icons"])


if __name__ == "__main__":
    unittest.main()
