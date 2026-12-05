"""Exercise selection, real merge workers, and their MainWindow lifecycle."""

import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QThread
from PySide6.QtWidgets import QApplication, QFileDialog

import combine_gui
import wordbender_gui as gui


class CombineGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        gui.configure_application(cls.app)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        preferences = QSettings(str(self.directory / "settings.ini"), QSettings.Format.IniFormat)
        self.errors = []
        hook = patch("sys.excepthook", side_effect=lambda kind, value, tb: self.errors.append(value))
        hook.start()
        self.addCleanup(hook.stop)
        self.window = gui.MainWindow(settings=preferences)
        self.window.output_folder.setText(str(self.directory))
        self.window.resize(1140, 860)
        self.window.show()
        self.panel = self.window.combine_panel
        self.window.nav_buttons[3].click()
        self.first = self.directory / "first.txt"
        self.second = self.directory / "second.txt"
        self.first.write_bytes(b"zebra\nApple\napple\n")
        self.second.write_bytes(b"apple\nBanana\n")
        self.output = self.directory / "combined.txt"

    def wait(self, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        self.fail(f"Timed out: {self.panel.status_label.text()}")

    def tearDown(self):
        self.window.close()
        self.wait(lambda: self.window._preview_thread is None and self.window._generation_thread is None
                  and not self.window.filter_panel.is_running() and not self.panel.is_running())
        self.window.close()
        self.assertFalse(any(worker.isRunning() for worker in self.window.findChildren(QThread)))
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(self.errors, [])

    def add_sources(self):
        self.panel.add_files([self.first, self.second])

    def test_tab_order_defaults_and_minimum_selection(self):
        self.assertEqual([self.window.tabs.tabText(i) for i in range(4)],
                         ["Combinations", "Substitutions", "Clean wordlist", "Combine Wordlists"])
        self.assertTrue(self.panel.unique_check.isChecked())
        self.assertTrue(self.panel.sorted_check.isChecked())
        self.assertFalse(self.panel.start_button.isEnabled())
        self.panel.add_files([self.first])
        self.assertFalse(self.panel.start_button.isEnabled())
        self.panel.add_files([self.second])
        self.assertTrue(self.panel.start_button.isEnabled())
        for widget in (self.window.output_card, self.window.preview_card, self.window.generation_footer,
                       self.window.limits_card, self.window.filter_panel.footer):
            self.assertFalse(widget.isVisible())
        self.assertTrue(self.panel.footer.isVisible())

    def test_selection_does_not_scan_and_ignores_duplicate_paths_and_hardlinks(self):
        alias = self.directory / "alias.txt"
        os.link(self.first, alias)
        with patch.object(Path, "open", side_effect=AssertionError("Selecting must not scan files")):
            self.panel.add_files([self.first, self.first.parent / "." / self.first.name, alias])
            self.assertEqual(self.panel.source_files.count(), 1)
            self.panel.add_files([self.second])
            self.assertEqual(self.panel.source_files.count(), 2)

    def test_add_dialog_remove_selected_and_clear(self):
        with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(self.first), str(self.second)], "")):
            self.panel.add_button.click()
        self.assertEqual(self.panel.source_files.count(), 2)
        self.panel.source_files.item(0).setSelected(True)
        self.panel.remove_button.click()
        self.assertEqual(self.panel.source_files.count(), 1)
        self.assertFalse(self.panel.start_button.isEnabled())
        self.panel.clear_button.click()
        self.assertEqual(self.panel.source_files.count(), 0)
        self.assertFalse(self.panel.clear_button.isEnabled())

    def test_default_real_merge_and_unchecked_options(self):
        self.add_sources()
        self.panel._begin(self.output)
        self.wait(lambda: not self.panel.is_running())
        self.assertEqual(self.output.read_bytes(), b"Apple\napple\nBanana\nzebra\n")
        self.assertTrue(self.panel.open_folder_button.isEnabled())
        self.assertEqual(self.panel.progress_bar.value(), 1000)
        self.panel.unique_check.setChecked(False)
        self.panel.sorted_check.setChecked(False)
        second_output = self.directory / "unsorted.txt"
        self.panel._begin(second_output)
        self.wait(lambda: not self.panel.is_running())
        self.assertEqual(second_output.read_bytes(), b"zebra\nApple\napple\napple\nBanana\n")

    def test_save_as_cancel_suggestion_and_selected_path(self):
        self.add_sources()
        with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")) as dialog:
            self.panel.start_button.click()
        self.assertEqual(Path(dialog.call_args.args[2]), self.directory / "combined_wordlist.txt")
        self.assertFalse(self.panel.is_running())
        self.assertFalse(self.output.exists())
        self.output.write_bytes(b"previous output\n")
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.output), "")):
            self.panel.start_button.click()
            self.wait(lambda: not self.panel.is_running())
        self.assertEqual(self.output.read_bytes(), b"Apple\napple\nBanana\nzebra\n")

    def held_merge(self):
        started = threading.Event()
        original = combine_gui.combine_wordlists

        def waiting(paths, destination, **options):
            started.set()
            options["cancel"].wait(timeout=5)
            return original(paths, destination, **options)

        return waiting, started

    def test_running_merge_locks_navigation_and_cancellation_restores_it(self):
        self.add_sources()
        waiting, started = self.held_merge()
        with patch.object(combine_gui, "combine_wordlists", side_effect=waiting):
            self.panel._begin(self.output)
            self.wait(started.is_set)
            for index in (0, 1, 2):
                self.assertFalse(self.window.nav_buttons[index].isEnabled())
                self.assertFalse(self.window.tabs.isTabEnabled(index))
            for control in (self.panel.add_button, self.panel.unique_check, self.panel.sorted_check,
                            self.panel.source_files, self.panel.start_button):
                self.assertFalse(control.isEnabled())
            self.assertTrue(self.panel.cancel_button.isEnabled())
            self.panel.cancel_button.click()
            self.wait(lambda: not self.panel.is_running())
        self.assertFalse(self.output.exists())
        self.assertTrue(all(button.isEnabled() for button in self.window.nav_buttons))
        self.assertTrue(self.panel.start_button.isEnabled())
        self.window.nav_buttons[0].click()
        self.wait(lambda: self.window._plan is not None and self.window._preview_thread is None)
        self.assertTrue(self.window.generation_footer.isVisible())
        self.assertFalse(self.panel.footer.isVisible())

    def test_closing_cancels_and_waits_for_worker(self):
        self.add_sources()
        waiting, started = self.held_merge()
        with patch.object(combine_gui, "combine_wordlists", side_effect=waiting):
            self.panel._begin(self.output)
            self.wait(started.is_set)
            self.window.close()
            self.wait(lambda: not self.panel.is_running() and not self.window.isVisible())
        self.assertFalse(self.output.exists())

    def test_failure_restores_controls_and_preserves_output(self):
        self.add_sources()
        self.output.write_bytes(b"keep\n")
        self.panel._begin(self.output)
        self.wait(lambda: not self.panel.is_running())
        self.assertIn("already exists", self.panel.status_label.text())
        self.assertEqual(self.output.read_bytes(), b"keep\n")
        self.assertTrue(self.panel.start_button.isEnabled())
        self.assertFalse(self.panel.cancel_button.isEnabled())

    def test_navigation_wraps_and_footer_stays_accessible(self):
        self.add_sources()
        for width, height in ((1140, 860), (700, 600), (560, 500)):
            with self.subTest(width=width):
                self.window.resize(width, height)
                self.app.processEvents()
                buttons = self.window.nav_buttons
                self.assertEqual(buttons[2].y(), buttons[3].y())
                if width < 800:
                    self.assertGreater(buttons[2].y(), buttons[0].y())
                else:
                    self.assertEqual(buttons[2].y(), buttons[0].y())
                self.assertFalse(self.window.content_scroll.isAncestorOf(self.panel.footer))
                self.window.content_scroll.verticalScrollBar().setValue(999999)
                self.app.processEvents()
                for button in (self.panel.start_button, self.panel.cancel_button):
                    self.assertFalse(button.visibleRegion().isEmpty())
                for button in buttons:
                    self.assertFalse(button.visibleRegion().isEmpty())


if __name__ == "__main__":
    unittest.main()
