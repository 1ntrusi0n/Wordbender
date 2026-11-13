"""Exercise read-only searches and the additional wordlist cleanup rules."""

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
import wordlist_filter


class WordlistSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        gui.configure_application(cls.app)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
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
        self.window.show()
        self.window.tabs.setCurrentIndex(2)
        self.panel = self.window.filter_panel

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
        return path

    def choose_mode(self, mode):
        index = self.panel.rule_mode.findData(mode)
        self.assertGreaterEqual(index, 0)
        self.panel.rule_mode.setCurrentIndex(index)

    def search(self):
        self.assertTrue(self.panel.search_button.isEnabled())
        self.panel.search_button.click()
        self.wait_until(lambda: not self.panel.is_running(), "search to finish")

    def remove(self):
        self.assertTrue(self.panel.start_button.isEnabled())
        self.panel.start_button.click()
        self.wait_until(lambda: not self.panel.is_running(), "removal to finish")

    def held_backend(self, operation, progress_update=None):
        name = "search_wordlist" if operation == "search" else "filter_matching"
        original = getattr(filter_gui, name)
        started = threading.Event()
        release = threading.Event()
        self.release_events.append(release)

        def controlled(path, rule, cancel, progress):
            if progress_update is not None:
                progress(progress_update)
            started.set()
            release.wait(timeout=4)
            return original(path, rule, cancel, progress)

        return name, controlled, started, release

    def test_prefix_search_counts_every_match_but_previews_only_first_twenty(self):
        lines = [b"keep\r\n"]
        lines.extend(f"$2a$08$item{number:02d}\n".encode("ascii") for number in range(24))
        lines.append(b"last")
        original = b"".join(lines)
        path = self.prepare_file(original)
        modified_time = path.stat().st_mtime_ns
        # A read-only search needs neither a temporary output nor free-space checks.
        with patch.object(wordlist_filter.tempfile, "mkstemp", side_effect=AssertionError("Search wrote a temp file")), \
                patch.object(wordlist_filter.shutil, "disk_usage", side_effect=AssertionError("Search checked output space")):
            self.search()

        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(path.stat().st_mtime_ns, modified_time)
        self.assertEqual(set(self.directory.iterdir()), {path})
        self.assertTrue(self.panel.match_preview.isReadOnly())
        preview = self.panel.match_preview.toPlainText()
        self.assertIn("$2a$08$item00", preview)
        self.assertIn("$2a$08$item19", preview)
        self.assertNotIn("$2a$08$item20", preview)
        self.assertNotIn("$2a$08$item23", preview)
        self.assertEqual(len(preview.splitlines()), 20)
        self.assertRegex(preview.splitlines()[0], r"\b2\b")
        self.assertIn("24", self.panel.summary_label.text())
        self.assertEqual(self.panel.progress_bar.value(), self.panel.progress_bar.maximum())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.assertFalse(self.panel.cancel_button.isEnabled())
        moved = path.with_name("closed-after-search.txt")
        path.rename(moved)
        moved.rename(path)

    def test_length_rule_searches_unicode_characters_then_removes_exact_matches(self):
        matched = ["a" * 32, "\u00e9" * 32, "\U0001f600" * 32]
        retained = ["a" * 31, "a" * 33, "short"]
        original = ("\r\n".join(matched + retained)).encode("utf-8")
        path = self.prepare_file(original)
        self.choose_mode("length")
        self.panel.filter_prefix.clear()
        self.panel.exact_length.setValue(32)
        with patch.object(filter_gui, "search_wordlist", wraps=filter_gui.search_wordlist) as search:
            self.search()
        rule = search.call_args.args[1]
        self.assertEqual(rule.mode, "length")
        self.assertEqual(rule.length, 32)
        self.assertEqual(path.read_bytes(), original)
        preview = self.panel.match_preview.toPlainText()
        for entry in matched:
            self.assertIn(entry, preview)
        self.assertIn("3", self.panel.summary_label.text())
        with patch.object(filter_gui, "filter_matching", wraps=filter_gui.filter_matching) as remove:
            self.remove()
        self.assertEqual(remove.call_args.args[1], rule)
        self.assertEqual(path.read_bytes(), "\r\n".join(retained).encode("utf-8"))
        self.assertEqual(set(self.directory.iterdir()), {path})

    def test_hash_rule_removes_only_selected_hash_shapes_without_requiring_search(self):
        matched = ["0123456789abcdef" * 2, "ABCDEF0123456789" * 2]
        retained = ["G" * 32, "a" * 31, "b" * 64, "ordinary word"]
        path = self.prepare_file(("\n".join(matched + retained) + "\n").encode("ascii"))
        self.choose_mode("hash")
        self.assertEqual(set(self.panel.hash_checks), {"hex32", "hex40", "hex64", "hex128", "bcrypt"})
        self.assertTrue(all(check.isChecked() for check in self.panel.hash_checks.values()))
        self.panel.filter_prefix.clear()
        for kind, checkbox in self.panel.hash_checks.items():
            checkbox.setChecked(kind == "hex32")
        with patch.object(filter_gui, "search_wordlist") as search, \
                patch.object(filter_gui, "filter_matching", wraps=filter_gui.filter_matching) as remove:
            self.remove()
        search.assert_not_called()
        rule = remove.call_args.args[1]
        self.assertEqual(rule.mode, "hash")
        self.assertEqual(tuple(rule.hash_types), ("hex32",))
        self.assertEqual(path.read_bytes(), ("\n".join(retained) + "\n").encode("ascii"))

    def test_validation_applies_only_to_the_active_rule(self):
        self.assertFalse(self.panel.search_button.isEnabled())
        self.assertFalse(self.panel.start_button.isEnabled())
        self.prepare_file()
        self.choose_mode("hash")
        for checkbox in self.panel.hash_checks.values():
            checkbox.setChecked(False)
        self.assertFalse(self.panel.search_button.isEnabled())
        self.assertFalse(self.panel.start_button.isEnabled())
        self.panel.hash_checks["bcrypt"].setChecked(True)
        self.assertTrue(self.panel.search_button.isEnabled())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.choose_mode("prefix")
        self.panel.filter_prefix.clear()
        self.assertFalse(self.panel.search_button.isEnabled())
        self.assertFalse(self.panel.start_button.isEnabled())
        self.choose_mode("length")
        self.panel.exact_length.setValue(0)
        self.assertTrue(self.panel.search_button.isEnabled())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.panel.source_file.clear()
        self.assertFalse(self.panel.search_button.isEnabled())
        self.assertFalse(self.panel.start_button.isEnabled())

    def test_edits_clear_stale_matches_without_starting_another_scan(self):
        path = self.prepare_file()
        original = path.read_bytes()
        self.search()
        self.assertIn("$2a$08$discard", self.panel.match_preview.toPlainText())
        with patch.object(filter_gui, "search_wordlist") as search, \
                patch.object(filter_gui, "filter_matching") as remove:
            self.panel.filter_prefix.setText("different")
            self.assertEqual(self.panel.match_preview.toPlainText(), "")
            self.choose_mode("length")
            self.panel.exact_length.setValue(31)
            self.choose_mode("hash")
            self.panel.hash_checks["hex32"].setChecked(False)
            self.app.processEvents()
            search.assert_not_called()
            remove.assert_not_called()
        self.assertEqual(path.read_bytes(), original)

    def assert_cancel_preserves_source(self, operation):
        path = self.prepare_file(b"keep\n" + b"a" * 32 + b"\nlast\n")
        original = path.read_bytes()
        self.choose_mode("length")
        self.panel.exact_length.setValue(32)
        name, controlled, started, release = self.held_backend(operation)
        with patch.object(filter_gui, name, side_effect=controlled):
            button = self.panel.search_button if operation == "search" else self.panel.start_button
            button.click()
            self.wait_until(started.is_set, "the worker to start")
            self.assertFalse(self.panel.rule_mode.isEnabled())
            self.assertFalse(self.panel.exact_length.isEnabled())
            self.assertFalse(self.panel.search_button.isEnabled())
            self.assertFalse(self.panel.start_button.isEnabled())
            self.assertFalse(self.window.tabs.isTabEnabled(0))
            self.assertFalse(self.window.tabs.isTabEnabled(1))
            self.assertTrue(self.panel.cancel_button.isEnabled())
            self.panel.cancel_button.click()
            self.assertTrue(self.panel._worker.cancel_event.is_set())
            self.assertFalse(self.panel.cancel_button.isEnabled())
            release.set()
            self.wait_until(lambda: not self.panel.is_running(), "the canceled worker to finish")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(set(self.directory.iterdir()), {path})
        self.assertTrue(self.panel.rule_mode.isEnabled())
        self.assertTrue(self.panel.exact_length.isEnabled())
        self.assertTrue(self.panel.search_button.isEnabled())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.assertTrue(self.window.tabs.isTabEnabled(0))
        self.assertTrue(self.window.tabs.isTabEnabled(1))
        self.assertIn("cancel", self.panel.status_label.text().lower())

    def test_cancel_search_preserves_source_and_restores_controls(self):
        self.assert_cancel_preserves_source("search")

    def test_cancel_length_removal_preserves_source_and_restores_controls(self):
        self.assert_cancel_preserves_source("remove")

    def assert_close_preserves_source(self, operation):
        path = self.prepare_file(b"keep\n" + b"a" * 32 + b"\nlast\n")
        original = path.read_bytes()
        self.choose_mode("length")
        name, controlled, started, release = self.held_backend(operation)
        with patch.object(filter_gui, name, side_effect=controlled):
            button = self.panel.search_button if operation == "search" else self.panel.start_button
            button.click()
            self.wait_until(started.is_set, "the worker to start")
            self.assertFalse(self.window.close())
            self.assertTrue(self.window._closing)
            self.assertTrue(self.window.isVisible())
            self.assertTrue(self.panel._worker.cancel_event.is_set())
            release.set()
            self.wait_until(
                lambda: not self.panel.is_running() and not self.window.isVisible(),
                "the worker to finish before closing the window",
            )
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(set(self.directory.iterdir()), {path})

    def test_close_waits_for_search_worker(self):
        self.assert_close_preserves_source("search")

    def test_close_waits_for_length_removal_worker(self):
        self.assert_close_preserves_source("remove")

    def test_search_progress_keeps_large_match_counts_and_byte_counts(self):
        self.prepare_file()
        update = wordlist_filter.FilterProgress(
            processed_bytes=2**35, total_bytes=2**37,
            kept_lines=4_000_000_000, removed_lines=3_000_000_000,
        )
        name, controlled, started, release = self.held_backend("search", update)
        with patch.object(filter_gui, name, side_effect=controlled):
            self.panel.search_button.click()
            self.wait_until(started.is_set, "the search worker to start")
            self.wait_until(
                lambda: self.panel.progress_bar.value() * 4 == self.panel.progress_bar.maximum(),
                "the large progress update",
            )
            summary = self.panel.summary_label.text()
            self.assertIn("3,000,000,000", summary)
            self.assertIn("4,000,000,000", summary)
            self.panel.cancel_button.click()
            release.set()
            self.wait_until(lambda: not self.panel.is_running(), "the search to stop")

    def test_search_failure_keeps_source_and_restores_both_actions(self):
        path = self.prepare_file()
        original = path.read_bytes()
        with patch.object(filter_gui, "search_wordlist", side_effect=OSError("Cannot read source")):
            self.search()
        self.assertIn("Cannot read source", self.panel.status_label.text())
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(self.panel.search_button.isEnabled())
        self.assertTrue(self.panel.start_button.isEnabled())
        self.assertTrue(self.panel.rule_mode.isEnabled())
        self.assertFalse(self.panel.cancel_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
