"""Exercise the real Qt window and its background workers without a display."""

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

import wordbender_gui as gui


class MainWindowTests(unittest.TestCase):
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
        exception_hook = patch(
            "sys.excepthook",
            side_effect=lambda kind, value, traceback: self.signal_errors.append(value),
        )
        exception_hook.start()
        self.addCleanup(exception_hook.stop)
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
        self.window.length.setValue(2)
        self.window.show()

    def tearDown(self):
        # Release all test-controlled workers before letting Qt destroy children.
        for event in self.release_events:
            event.set()
        self.window.close()
        self.wait_until(
            lambda: self.window._preview_thread is None and self.window._generation_thread is None,
            "all background workers to stop during cleanup",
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
        self.fail(f"Timed out waiting for {description}; status: {self.window.status_label.text()}")

    def wait_for_preview(self):
        self.wait_until(
            lambda: self.window._plan is not None
            and self.window.generate_button.isEnabled()
            and self.window._preview_thread is None,
            "a valid preview",
        )
        return self.window._plan

    def wait_for_invalid_preview(self):
        self.wait_until(
            lambda: self.window.count_label.text() == "Check your settings"
            and self.window._preview_thread is None,
            "an invalid preview",
        )
        self.assertIsNone(self.window._plan)
        self.assertFalse(self.window.generate_button.isEnabled())
        self.assertEqual(self.window.samples.toPlainText(), "")

    def wait_for_generation(self):
        self.wait_until(lambda: self.window._generation_thread is None, "generation to finish")

    def held_save_function(self):
        """Pause a real save after one complete line until the test releases it."""
        save = gui.save_plan
        started = threading.Event()
        release = threading.Event()
        self.release_events.append(release)

        def held_save(plan, directory, cancel, progress):
            def controlled_progress(written, total):
                progress(written, total)
                if written == 1:
                    started.set()
                    release.wait(timeout=4)

            return save(plan, directory, cancel, controlled_progress)

        return held_save, started, release

    def test_masked_preview_generates_the_shown_results_in_a_new_folder(self):
        output_directory = self.directory / "new output folder"
        self.window.output_folder.setText(str(output_directory))
        self.window.prefix.setText("dog-")
        self.window.suffix.setText("é")
        plan = self.wait_for_preview()
        expected = [f"dog-{number:02d}é" for number in range(100)]
        self.assertEqual(self.window.samples.toPlainText().splitlines(), expected[:8])
        self.assertEqual(self.window.count_label.text(), "100 results")
        self.assertEqual(plan.total, 100)

        self.window.generate_button.click()
        self.assertFalse(self.window.tabs.isEnabled())
        self.assertFalse(self.window.output_card.isEnabled())
        self.assertTrue(self.window.cancel_button.isEnabled())
        self.wait_for_generation()

        output = self.window._last_output
        self.assertIsNotNone(output)
        self.assertEqual(output.parent, output_directory.resolve())
        self.assertEqual(output.read_bytes(), ("\n".join(expected) + "\n").encode("utf-8"))
        self.assertEqual(output.stat().st_size, plan.size_bytes)
        self.assertTrue(self.window.status_label.text().startswith("Saved 100 results"))
        self.assertEqual(self.window.progress_bar.value(), 1000)
        self.assertTrue(self.window.generate_button.isEnabled())
        self.assertTrue(self.window.open_folder_button.isEnabled())
        self.assertFalse(self.window.cancel_button.isEnabled())

    def test_switching_tabs_uses_word_options_and_restores_combination_settings(self):
        self.window.prefix.setText("dog")
        self.wait_for_preview()
        self.window.tabs.setCurrentIndex(1)
        self.window.word.setText("aa")
        self.window.include_case.setChecked(True)
        plan = self.wait_for_preview()
        self.assertEqual(plan.settings.mode, "substitutions")
        self.assertEqual(plan.total, 16)
        self.assertEqual(self.window.samples.toPlainText().splitlines(), ["aa", "aA", "a@", "a4", "Aa", "AA", "A@", "A4"])
        self.window.generate_button.click()
        self.wait_for_generation()
        expected = "".join(first + second + "\n" for first in "aA@4" for second in "aA@4")
        self.assertEqual(self.window._last_output.read_bytes(), expected.encode("utf-8"))

        self.window.tabs.setCurrentIndex(0)
        plan = self.wait_for_preview()
        self.assertEqual(plan.settings.mode, "combinations")
        self.assertEqual(plan.settings.prefix, "dog")
        self.assertEqual(plan.total, 100)
        self.assertEqual(self.window.samples.toPlainText().splitlines()[0], "dog00")

    def test_invalid_settings_disable_generation_and_recover_after_edits(self):
        self.wait_for_preview()
        self.window.group_checks["3"].setChecked(False)
        self.assertFalse(self.window.generate_button.isEnabled())
        self.wait_for_invalid_preview()
        self.assertIn("character group", self.window.status_label.text())

        self.window.group_checks["3"].setChecked(True)
        self.wait_for_preview()
        self.window.tabs.setCurrentIndex(1)
        self.wait_for_invalid_preview()
        self.assertIn("word", self.window.status_label.text())
        self.window.word.setText("a")
        self.assertEqual(self.wait_for_preview().total, 3)

    def test_unicode_limit_counts_code_points_without_truncating_emoji(self):
        word = "😀" * 128
        self.window.tabs.setCurrentIndex(1)
        self.window.word.setText(word)
        self.assertEqual(self.window.word.text(), word)
        plan = self.wait_for_preview()
        self.assertEqual(plan.samples, (word,))
        self.assertEqual(plan.total, 1)
        self.window.generate_button.click()
        self.wait_for_generation()
        self.assertEqual(self.window._last_output.read_bytes(), (word + "\n").encode("utf-8"))

        self.window.word.setText("x" * 129)
        self.wait_for_invalid_preview()
        self.assertIn("128", self.window.status_label.text())

    def test_word_padding_defaults_to_word_only_even_without_padding_groups(self):
        self.window.tabs.setCurrentIndex(1)
        self.window.word.setText("a")
        self.assertEqual(self.window.before_length.value(), 0)
        self.assertEqual(self.window.after_length.value(), 0)
        self.assertFalse(self.window.padding_options.isEnabled())
        self.assertTrue(self.window.padding_options.isHidden())
        for checkbox in self.window.padding_group_checks.values():
            checkbox.setChecked(False)
        plan = self.wait_for_preview()
        self.assertEqual(plan.total, 3)
        self.assertEqual(plan.samples, ("a", "@", "4"))
        self.assertEqual(self.window.samples.toPlainText(), "a\n@\n4")
        self.window.generate_button.click()
        self.wait_for_generation()
        self.assertEqual(self.window._last_output.read_bytes(), b"a\n@\n4\n")

    def test_digits_before_and_after_word_preview_and_save_every_result(self):
        self.window.tabs.setCurrentIndex(1)
        self.window.word.setText("a")
        for key, checkbox in self.window.padding_group_checks.items():
            checkbox.setChecked(key == "3")
        self.window.before_length.setValue(1)
        self.window.after_length.setValue(1)
        self.assertTrue(self.window.padding_options.isEnabled())
        self.assertFalse(self.window.padding_options.isHidden())
        plan = self.wait_for_preview()
        expected = [before + word + after for before in "0123456789" for word in "a@4" for after in "0123456789"]
        self.assertEqual(plan.total, 300)
        self.assertEqual(plan.settings.before_length, 1)
        self.assertEqual(plan.settings.after_length, 1)
        self.assertEqual(plan.settings.padding_groups, ("3",))
        self.assertEqual(self.window.samples.toPlainText().splitlines(), expected[:8])
        self.assertEqual(self.window.count_label.text(), "300 results")
        self.window.generate_button.click()
        self.wait_for_generation()
        contents = self.window._last_output.read_bytes()
        self.assertEqual(contents, ("\n".join(expected) + "\n").encode("ascii"))
        self.assertEqual(len(contents), plan.size_bytes)
        self.assertTrue(self.window.status_label.text().startswith("Saved 300 results"))

    def test_padding_length_edits_refresh_preview_and_require_active_groups(self):
        self.window.tabs.setCurrentIndex(1)
        self.window.word.setText("a")
        for key, checkbox in self.window.padding_group_checks.items():
            checkbox.setChecked(key == "3")
        self.wait_for_preview()
        for before, after, expected in (
            (1, 0, ("0a", "0@", "04", "1a", "1@", "14", "2a", "2@")),
            (0, 1, ("a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7")),
        ):
            with self.subTest(before=before, after=after):
                self.window.before_length.setValue(before)
                self.window.after_length.setValue(after)
                self.assertFalse(self.window.generate_button.isEnabled())
                plan = self.wait_for_preview()
                self.assertEqual(plan.total, 30)
                self.assertEqual(plan.samples, expected)

        self.window.padding_group_checks["3"].setChecked(False)
        self.assertFalse(self.window.generate_button.isEnabled())
        self.wait_for_invalid_preview()
        self.assertIn("group", self.window.status_label.text().lower())

        # Inactive word-padding settings do not prevent ordinary combinations.
        self.window.tabs.setCurrentIndex(0)
        self.assertEqual(self.wait_for_preview().total, 100)
        self.window.tabs.setCurrentIndex(1)
        self.wait_for_invalid_preview()
        self.window.after_length.setValue(0)
        self.assertEqual(self.wait_for_preview().samples, ("a", "@", "4"))
        self.assertFalse(self.window.padding_options.isEnabled())
        self.assertTrue(self.window.padding_options.isHidden())

    def test_padding_and_case_options_can_form_the_requested_dog_example(self):
        self.window.tabs.setCurrentIndex(1)
        self.window.word.setText("Dog")
        self.window.include_case.setChecked(True)
        self.window.before_length.setValue(2)
        self.window.after_length.setValue(2)
        for key, checkbox in self.window.padding_group_checks.items():
            checkbox.setChecked(key in ("1", "2", "3", "4"))
        # Only preview this large Cartesian product; do not create its output.
        with patch.object(gui, "available_space", return_value=1024**4):
            plan = self.wait_for_preview()
        example = "#0d0g%X"
        self.assertEqual(len(plan.pools), len(example))
        self.assertTrue(all(character in pool for character, pool in zip(example, plan.pools)))
        self.assertEqual(plan.settings.padding_groups, ("1", "2", "3", "4"))
        self.assertEqual(plan.samples[0], "AADogAA")
        self.assertGreater(plan.total, 1_000_000)
        self.assertIsNone(self.window._last_output)

    def test_rapid_edits_never_apply_a_stale_preview(self):
        build = gui.build_plan
        old_started = threading.Event()
        old_release = threading.Event()
        latest_started = threading.Event()
        latest_release = threading.Event()
        self.release_events.extend((old_release, latest_release))
        seen_prefixes = []

        def held_build(settings, max_bytes=None):
            seen_prefixes.append(settings.prefix)
            if settings.prefix == "OLD":
                old_started.set()
                old_release.wait(timeout=4)
            elif settings.prefix == "LATEST":
                latest_started.set()
                latest_release.wait(timeout=4)
            return build(settings, max_bytes=max_bytes)

        with patch.object(gui, "build_plan", side_effect=held_build):
            self.window.prefix.setText("OLD")
            self.wait_until(old_started.is_set, "the older preview to start")
            self.window.prefix.setText("INTERMEDIATE")
            self.window.prefix.setText("LATEST")
            self.assertFalse(self.window.generate_button.isEnabled())
            old_release.set()
            self.wait_until(latest_started.is_set, "the latest preview to start")
            self.assertIsNone(self.window._plan)
            self.assertFalse(self.window.generate_button.isEnabled())
            self.assertEqual(self.window.samples.toPlainText(), "")
            latest_release.set()
            plan = self.wait_for_preview()
        self.assertEqual(plan.settings.prefix, "LATEST")
        self.assertEqual(plan.samples[0], "LATEST00")
        self.assertEqual(seen_prefixes, ["OLD", "LATEST"])

    def test_cancel_keeps_a_partial_file_and_restores_controls(self):
        self.wait_for_preview()
        held_save, started, release = self.held_save_function()
        with patch.object(gui, "save_plan", side_effect=held_save):
            self.window.generate_button.click()
            self.wait_until(started.is_set, "the first output line")
            self.window.cancel_button.click()
            self.assertTrue(self.window._generation_thread.cancel_event.is_set())
            self.assertFalse(self.window.cancel_button.isEnabled())
            release.set()
            self.wait_for_generation()
        output = self.window._last_output
        self.assertTrue(output.name.endswith(".partial.txt"))
        self.assertEqual(output.read_bytes(), b"00\n")
        self.assertTrue(self.window.status_label.text().startswith("Cancelled after 1 results."))
        self.assertTrue(self.window.tabs.isEnabled())
        self.assertTrue(self.window.output_card.isEnabled())
        self.assertTrue(self.window.generate_button.isEnabled())

    def test_close_waits_for_background_generation_to_stop(self):
        self.wait_for_preview()
        held_save, started, release = self.held_save_function()
        with patch.object(gui, "save_plan", side_effect=held_save):
            self.window.generate_button.click()
            self.wait_until(started.is_set, "the first output line")
            self.assertFalse(self.window.close())
            self.assertTrue(self.window._closing)
            self.assertTrue(self.window._generation_thread.cancel_event.is_set())
            self.assertTrue(self.window.isVisible())
            release.set()
            self.wait_until(
                lambda: self.window._generation_thread is None and not self.window.isVisible(),
                "the window to close after its worker stops",
            )
        self.assertTrue(self.window._last_output.name.endswith(".partial.txt"))
        self.assertEqual(self.window._last_output.read_bytes(), b"00\n")


if __name__ == "__main__":
    unittest.main()
