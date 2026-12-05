"""Update preferences, job locks, background checks, and safe GUI shutdown."""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QSettings, QThread
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel

import update_gui
import wordbender_gui as gui
from wordbender_update import ReleaseInfo, StagedUpdate


RELEASE = ReleaseInfo("9.0.0", "Wordbender-9.0.0-windows-x64.zip", "https://github.com/test", 100,
                      "https://github.com/checksums")


class UpdateGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        gui.configure_application(cls.app)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        settings = QSettings(str(self.directory / "preferences.ini"), QSettings.Format.IniFormat)
        self.window = gui.MainWindow(settings=settings)
        self.window.show()
        self.controller = self.window.updater
        self.errors = []
        hook = patch("sys.excepthook", side_effect=lambda kind, value, tb: self.errors.append(value))
        hook.start()
        self.addCleanup(hook.stop)

    def wait(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        self.fail("GUI worker timed out")

    def tearDown(self):
        self.window.close()
        self.wait(lambda: self.window._preview_thread is None and self.controller.worker is None)
        self.window.close()
        self.assertFalse(any(worker.isRunning() for worker in self.window.findChildren(QThread)))
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertEqual(self.errors, [])

    def test_default_and_about_credit_and_opt_out_persist(self):
        self.assertTrue(self.controller.enabled)
        self.assertFalse(self.window.preferences.contains("autoUpdates"))
        observed = []
        def inspect(dialog):
            check = dialog.findChild(QCheckBox, "autoUpdates")
            observed.append(check.isChecked())
            credit = dialog.findChild(QLabel, "logoCredit")
            self.assertIn('href="https://icons8.com/"', credit.text())
            self.assertTrue(credit.openExternalLinks())
            check.setChecked(False)
            return 0
        with patch.object(QDialog, "exec", inspect):
            self.window._about()
        self.assertEqual(observed, [True])
        self.assertFalse(self.controller.enabled)
        saved = QSettings(self.window.preferences.fileName(), QSettings.Format.IniFormat)
        self.assertFalse(saved.value("autoUpdates", True, type=bool))
        with patch.object(update_gui, "check_for_update", side_effect=AssertionError("Opt out must skip network")):
            self.controller.check()
            self.assertIsNone(self.controller.worker)

    def test_background_check_shows_button_and_job_locks_it(self):
        with patch.object(update_gui, "check_for_update", return_value=RELEASE) as check:
            self.controller.check()
            self.wait(lambda: self.controller.worker is None)
            check.assert_called_once()
        self.assertTrue(self.window.update_button.isVisible())
        self.assertTrue(self.window.update_button.isEnabled())
        with patch.object(self.window.filter_panel, "is_running", return_value=True):
            self.window._sync_navigation()
            self.assertFalse(self.window.update_button.isEnabled())
        self.window._sync_navigation()
        self.assertTrue(self.window.update_button.isEnabled())
        self.controller.set_enabled(False)
        self.assertFalse(self.window.update_button.isVisible())

    def test_latest_and_failed_checks_are_quiet(self):
        with patch.object(update_gui, "check_for_update", return_value=None), patch.object(update_gui.QMessageBox, "warning") as warning:
            self.controller.check()
            self.wait(lambda: self.controller.worker is None)
            self.assertFalse(self.window.update_button.isVisible())
            warning.assert_not_called()
        with patch.object(update_gui, "check_for_update", side_effect=OSError("offline")), patch.object(update_gui.QMessageBox, "warning") as warning:
            self.controller.check()
            self.wait(lambda: self.controller.worker is None)
            self.assertIn("offline", self.controller.status)
            warning.assert_not_called()

    def test_close_cancels_background_check_and_waits(self):
        started = threading.Event()
        def check(version, cancel):
            started.set()
            cancel.wait(5)
            return RELEASE
        with patch.object(update_gui, "check_for_update", side_effect=check):
            self.controller.check()
            self.wait(started.is_set)
            self.window.close()
            self.wait(lambda: self.controller.worker is None and not self.window.isVisible())
        self.assertIsNone(self.controller.release)

    def test_source_update_does_not_start_installer(self):
        self.controller.release = RELEASE
        with patch.object(update_gui, "installation_directory", return_value=None), patch.object(update_gui.QMessageBox, "information") as message:
            self.controller.install()
            message.assert_called_once()
        self.assertIsNone(self.controller.worker)

    def test_download_cancellation_unlocks_controls_and_never_commits(self):
        self.controller.release = RELEASE
        started = threading.Event()
        def stage(release, cancel, progress):
            started.set()
            cancel.wait(5)
            raise update_gui.UpdateCancelled()
        with patch.object(update_gui, "installation_directory", return_value=self.directory), \
             patch.object(update_gui, "stage_release", side_effect=stage), \
             patch.object(update_gui, "commit_update") as commit:
            self.controller.install()
            self.wait(started.is_set)
            self.assertFalse(self.window.tabs.isEnabled())
            self.assertFalse(self.window.combine_panel.footer.isEnabled())
            self.assertTrue(all(not b.isEnabled() for b in self.window.nav_buttons))
            self.controller.cancel()
            self.wait(lambda: self.controller.worker is None)
            self.assertTrue(self.window.tabs.isEnabled())
            self.assertTrue(self.window.combine_panel.footer.isEnabled())
            commit.assert_not_called()

    def test_ready_helper_commits_before_closing(self):
        self.controller.release = RELEASE
        staging = Path(tempfile.mkdtemp(prefix="wordbender-update-"))
        staged = StagedUpdate(staging, staging / "Wordbender", RELEASE.version)
        self.addCleanup(staged.cleanup)
        request = staging / "request.json"
        with patch.object(update_gui, "installation_directory", return_value=self.directory), \
             patch.object(update_gui, "stage_release", return_value=staged), \
             patch.object(update_gui, "launch_helper", return_value=request), \
             patch.object(update_gui, "commit_update") as commit:
            self.controller.install()
            self.wait(lambda: self.controller.worker is None and not self.window.isVisible())
            commit.assert_called_once_with(request)
        self.assertTrue(self.controller.installing)

    def test_narrow_header_contains_update_and_about(self):
        self.controller.release = RELEASE
        self.controller.changed.emit()
        for width in (560, 700, 1140):
            self.window.resize(width, 600)
            self.app.processEvents()
            for widget in (self.window.update_button, self.window.about_button):
                self.assertTrue(widget.isVisible())
                self.assertTrue(widget.parentWidget().rect().contains(widget.geometry()))

    def test_job_status_displays_rates_and_estimates(self):
        from wordlist_filter import FilterProgress
        from wordlist_combine import CombineProgress
        fake_worker = SimpleNamespace(cancel_event=threading.Event())
        self.window._generation_started = time.monotonic() - 2
        with patch.object(self.window, "_generation_thread", fake_worker):
            self.window._generation_progress(1000, 4000)
            self.assertIn("entries/s", self.window.status_label.text())
            self.assertIn("left", self.window.status_label.text())
        panel = self.window.filter_panel
        for searching in (True, False):
            panel._searching = searching
            panel._started = time.monotonic() - 2
            panel._progress(FilterProgress(2048, 8192, 50, 20))
            self.assertIn("/s", panel.status_label.text())
            self.assertIn("left", panel.status_label.text())
        panel = self.window.combine_panel
        with patch.object(panel, "_worker", fake_worker):
            for phase in ("reading", "writing"):
                panel._phase = phase
                panel._phase_started = time.monotonic() - 2
                panel._progress(CombineProgress(phase, 2048, 8192, 1000, 250, 0, 1000))
                self.assertIn("/s", panel.status_label.text())
                self.assertIn("left", panel.status_label.text())
            panel._progress(CombineProgress("ordering", 8192, 8192, 1000, 0, 0, 1000))
            self.assertIn("Estimating", panel.status_label.text())

    def test_failed_commit_keeps_application_open(self):
        from unittest.mock import Mock
        self.controller.release = RELEASE
        staging = Path(tempfile.mkdtemp(prefix="wordbender-update-"))
        staged = StagedUpdate(staging, staging / "Wordbender", RELEASE.version)
        self.addCleanup(staged.cleanup)
        helper = Mock()
        with patch.object(update_gui, "installation_directory", return_value=self.directory), \
             patch.object(update_gui, "stage_release", return_value=staged), \
             patch.object(update_gui, "launch_helper", return_value=helper), \
             patch.object(update_gui, "commit_update", side_effect=OSError("Helper exited")), \
             patch.object(update_gui.QMessageBox, "warning") as warning:
            self.controller.install()
            self.wait(lambda: self.controller.worker is None)
            helper.abort.assert_called_once()
            warning.assert_called_once()
        self.assertTrue(self.window.isVisible())
        self.assertFalse(self.window._closing)
        self.assertFalse(staging.exists())


if __name__ == "__main__":
    unittest.main()
