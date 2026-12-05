"""Exercise the large-file filtering tab and its real Qt worker lifecycle."""

import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QThread
    from PySide6.QtWidgets import QApplication, QMessageBox
except ImportError as error:
    raise unittest.SkipTest("Install requirements.txt to run the Qt GUI tests.") from error

import filter_gui
import wordbender_gui as gui
from wordlist_filter import FilterProgress


class FilterTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        gui.configure_application(cls.app)

    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.directory = Path(temporary_directory.name)
        self.release_events = []
        self.signal_errors = []
        hook = patch(
            "sys.excepthook",
            side_effect=lambda kind, value, traceback: self.signal_errors.append(value),
        )
        hook.start()
        self.addCleanup(hook.stop)
        dialogs = patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel)
        self.dialog = dialogs.start()
        self.addCleanup(dialogs.stop)
        settings_directory = tempfile.TemporaryDirectory()
        self.addCleanup(settings_directory.cleanup)
        preferences = QSettings(str(Path(settings_directory.name) / "preferences.ini"), QSettings.Format.IniFormat)
        self.window = gui.MainWindow(settings=preferences)
        self.window.output_folder.setText(str(self.directory))
        for key, checkbox in self.window.group_checks.items():
            checkbox.setChecked(key == "3")
        self.window.length.setValue(1)
        self.window.show()
        self.panel = self.window.filter_panel
        self.window.tabs.setCurrentIndex(2)

    def tearDown(self):
        for event in self.release_events:
            event.set()
        self.window.close()
        self.wait_until(
            lambda: self.window._preview_thread is None
            and self.window._generation_thread is None
            and not self.panel.is_running(),
            "all workers to stop during cleanup",
            timeout=6,
        )
        self.window.close()
        self.assertFalse(any(worker.isRunning() for worker in self.window.findChildren(QThread)))
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(self.signal_errors, [], "A Qt signal handler raised an exception")
        self.dialog.assert_not_called()

    def wait_until(self, condition, description, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if condition():
                return
            time.sleep(0.005)
        self.fail(f"Timed out waiting for {description}; status: {self.panel.status_label.text()}")

    def prepare_file(self, contents=b"keep\n$2a$08$discard\nlast\n"):
        path = self.directory / "dictionary.txt"
        path.write_bytes(contents)
        self.panel.source_file.setText(str(path))
        self.panel.filter_prefix.setText("$2a$08$")
        self.assertTrue(self.panel.start_button.isEnabled())
        return path

    def held_filter(self, progress_update=None):
        """Keep the actual worker alive while the UI receives cancel or close."""
        original_filter = filter_gui.filter_wordlist
        started = threading.Event()
        release = threading.Event()
        self.release_events.append(release)

        def controlled_filter(path, prefix, cancel, progress):
            if progress_update is not None:
                progress(progress_update)
            started.set()
            release.wait(timeout=4)
            return original_filter(path, prefix, cancel, progress)

        return controlled_filter, started, release

    def test_third_tab_filters_literal_prefix_and_saves_the_same_file(self):
        original = b"Dog\r\n$2a$08$hash\r\nprefix$2a$08$inside\n$2a$09$keep\n $2a$08$keep\n$2a$08$end"
        expected = b"Dog\r\nprefix$2a$08$inside\n$2a$09$keep\n $2a$08$keep\n"
        path = self.prepare_file(original)
        self.assertEqual(self.window.tabs.count(), 4)
        self.assertFalse(self.window.samples.isVisible())
        self.assertFalse(self.window.output_card.isVisible())
        self.assertFalse(self.window.generate_button.isVisible())
        self.panel.start_button.click()
        self.wait_until(lambda: not self.panel.is_running(), "filtering to finish")

        self.assertEqual(path.read_bytes(), expected)
        self.assertEqual(set(self.directory.iterdir()), {path})
        self.assertEqual(self.panel.progress_bar.value(), self.panel.progress_bar.maximum())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.assertFalse(self.panel.cancel_button.isEnabled())
        summary = self.panel.status_label.text() + " " + self.panel.summary_label.text()
        self.assertIn("2", summary)
        self.assertIn("4", summary)
        # A successful replacement must also have closed all file handles on Windows.
        moved = path.with_name("renamed.txt")
        path.rename(moved)
        moved.rename(path)

    def test_validation_requires_a_file_and_nonempty_literal_prefix(self):
        self.assertEqual(self.panel.filter_prefix.text(), "$2a$08$")
        self.assertFalse(self.panel.start_button.isEnabled())
        self.prepare_file()
        self.panel.filter_prefix.clear()
        self.assertFalse(self.panel.start_button.isEnabled())
        self.panel.filter_prefix.setText(" ")
        self.assertTrue(self.panel.start_button.isEnabled(), "A space is a valid literal prefix")
        self.panel.source_file.clear()
        self.assertFalse(self.panel.start_button.isEnabled())

    def test_selecting_a_source_never_opens_or_scans_its_contents(self):
        path = self.directory / "not-to-be-read.txt"
        path.write_bytes(b"$2a$08$must remain untouched\n")
        self.wait_until(lambda: self.window._preview_thread is None, "initial preview worker to stop")
        with patch.object(Path, "open", side_effect=AssertionError("Source selection must not scan")), \
                patch("builtins.open", side_effect=AssertionError("Source selection must not scan")), \
                patch.object(filter_gui, "filter_wordlist") as backend:
            self.panel.source_file.setText(str(path))
            self.panel.filter_prefix.setText("$2a$08$")
            self.app.processEvents()
            self.assertTrue(self.panel.start_button.isEnabled())
            self.assertFalse(self.panel.is_running())
            backend.assert_not_called()
        self.assertEqual(path.read_bytes(), b"$2a$08$must remain untouched\n")

    def test_returning_to_generator_restores_controls_and_valid_preview(self):
        self.window.tabs.setCurrentIndex(0)
        self.wait_until(
            lambda: self.window._preview_thread is None and self.window.generate_button.isEnabled(),
            "combination preview to return",
        )
        self.assertTrue(self.window.output_card.isVisible())
        self.assertTrue(self.window.samples.isVisible())
        self.assertTrue(self.window.generate_button.isVisible())
        self.assertEqual(self.window._plan.settings.mode, "combinations")
        self.assertEqual(self.window.samples.toPlainText().splitlines(), list("01234567"))
        self.window.tabs.setCurrentIndex(1)
        self.window.word.setText("a")
        self.wait_until(
            lambda: self.window._preview_thread is None and self.window.generate_button.isEnabled(),
            "word substitution preview to return",
        )
        self.assertEqual(self.window._plan.samples, ("a", "@", "4"))

    def test_cancel_keeps_original_and_restores_controls(self):
        path = self.prepare_file()
        original = path.read_bytes()
        controlled_filter, started, release = self.held_filter()
        with patch.object(filter_gui, "filter_wordlist", side_effect=controlled_filter):
            self.panel.start_button.click()
            self.wait_until(started.is_set, "the filter worker to start")
            self.assertFalse(self.panel.source_file.isEnabled())
            self.assertFalse(self.panel.filter_prefix.isEnabled())
            self.assertFalse(self.panel.start_button.isEnabled())
            self.assertTrue(self.panel.cancel_button.isEnabled())
            self.assertFalse(self.window.tabs.isTabEnabled(0))
            self.assertFalse(self.window.tabs.isTabEnabled(1))
            self.panel.cancel_button.click()
            self.assertTrue(self.panel._worker.cancel_event.is_set())
            self.assertFalse(self.panel.cancel_button.isEnabled())
            release.set()
            self.wait_until(lambda: not self.panel.is_running(), "cancellation to finish")

        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(set(self.directory.iterdir()), {path})
        self.assertTrue(self.panel.source_file.isEnabled())
        self.assertTrue(self.panel.filter_prefix.isEnabled())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.assertFalse(self.panel.cancel_button.isEnabled())
        self.assertTrue(self.window.tabs.isTabEnabled(0))
        self.assertTrue(self.window.tabs.isTabEnabled(1))
        self.assertIn("cancel", self.panel.status_label.text().lower())

    def test_close_cancels_and_waits_for_worker_before_destroying_window(self):
        path = self.prepare_file()
        original = path.read_bytes()
        controlled_filter, started, release = self.held_filter()
        with patch.object(filter_gui, "filter_wordlist", side_effect=controlled_filter):
            self.panel.start_button.click()
            self.wait_until(started.is_set, "the filter worker to start")
            self.assertFalse(self.window.close())
            self.assertTrue(self.window._closing)
            self.assertTrue(self.panel._worker.cancel_event.is_set())
            self.assertTrue(self.window.isVisible())
            release.set()
            self.wait_until(
                lambda: not self.panel.is_running() and not self.window.isVisible(),
                "the worker to stop and the window to close",
            )
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(set(self.directory.iterdir()), {path})

    def test_progress_handles_byte_and_line_counts_above_32_bits(self):
        self.prepare_file()
        update = FilterProgress(
            processed_bytes=2**34, total_bytes=2**36,
            kept_lines=3_000_000_000, removed_lines=17,
        )
        controlled_filter, started, release = self.held_filter(update)
        with patch.object(filter_gui, "filter_wordlist", side_effect=controlled_filter):
            self.panel.start_button.click()
            self.wait_until(started.is_set, "the filter worker to start")
            self.wait_until(
                lambda: self.panel.progress_bar.value() * 4 == self.panel.progress_bar.maximum(),
                "a 16 GiB progress update",
            )
            summary = self.panel.status_label.text() + " " + self.panel.summary_label.text()
            self.assertIn("3,000,000,000", summary)
            self.assertIn("17", summary)
            self.panel.cancel_button.click()
            release.set()
            self.wait_until(lambda: not self.panel.is_running(), "cancellation to finish")

    def test_worker_failure_restores_controls_and_keeps_original(self):
        path = self.prepare_file()
        original = path.read_bytes()
        with patch.object(filter_gui, "filter_wordlist", side_effect=OSError("Disk write failed")):
            self.panel.start_button.click()
            self.wait_until(lambda: not self.panel.is_running(), "the failed worker to finish")
        self.assertIn("Disk write failed", self.panel.status_label.text())
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(self.panel.source_file.isEnabled())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.assertFalse(self.panel.cancel_button.isEnabled())
        self.assertTrue(self.window.tabs.isTabEnabled(0))
        self.assertTrue(self.window.tabs.isTabEnabled(1))


if __name__ == "__main__":
    unittest.main()
