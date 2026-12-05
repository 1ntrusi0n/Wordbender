"""Qt release-check and download workers; installation is explicitly requested."""

import threading
import time

from PySide6.QtCore import QObject, QThread, Qt, Signal
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from app_info import VERSION, resource_path
from job_progress import format_progress
from wordbender_update import (UpdateCancelled, UpdateProgress, check_for_update, stage_release,
                               installation_directory, launch_helper, commit_update)


class UpdateThread(QThread):
    completed = Signal(object)
    failed = Signal(str)
    progress = Signal(object)

    def __init__(self, release=None, parent=None):
        super().__init__(parent)
        self.release = release
        self.cancel_event = threading.Event()

    def run(self):
        staged = None
        try:
            if self.cancel_event.is_set():
                return
            if self.release is None:
                result = check_for_update(VERSION, self.cancel_event)
            else:
                install = installation_directory()
                if install is None:
                    raise ValueError("Automatic installation requires the Windows portable release.")
                staged = stage_release(self.release, self.cancel_event, self.progress.emit)
                self.progress.emit(UpdateProgress("Preparing restart"))
                request = launch_helper(staged, install, resource_path("update_helper.ps1"), self.cancel_event)
                result = (staged, request)
            self.completed.emit(result)
            staged = None  # The GUI now owns staging and the explicit commit marker.
        except UpdateCancelled:
            pass
        except Exception as error:
            self.failed.emit(str(error))
        finally:
            if staged is not None:
                staged.cleanup()


class UpdateController(QObject):
    changed = Signal()
    idle = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.worker = None
        self.release = None
        self.dialog = None
        self._pending = None
        self._ready = None
        self._phase = None
        self._phase_started = 0.0
        self.installing = False
        self.status = "Checks GitHub for new releases when Wordbender opens."

    @property
    def enabled(self):
        return self.window.preferences.value("autoUpdates", True, type=bool)

    @property
    def busy(self):
        return self.installing or (self.worker is not None and self.worker.release is not None)

    def set_enabled(self, enabled):
        self.window.preferences.setValue("autoUpdates", enabled)
        self.window.preferences.sync()
        if not enabled:
            self.cancel()
            self.release = None
            self.status = "Automatic update checks are off."
        else:
            self.check()
        self.changed.emit()

    def check(self):
        if not self.enabled or self.worker is not None or self.window._closing:
            return
        self.status = "Checking GitHub for updates…"
        self._start(UpdateThread(parent=self))

    def install(self):
        if self.release is None or self.worker is not None or self.window._closing or self.window._jobs_running():
            return
        if installation_directory() is None:
            QMessageBox.information(self.window, "Update available",
                                    "Automatic installation is available in the Windows portable release. "
                                    "For this source checkout, update your Git checkout and dependencies.")
            return
        self._phase = None
        self.dialog = QProgressDialog("Preparing update…", "Cancel", 0, 0, self.window)
        self.dialog.setWindowTitle(f"Update to Wordbender {self.release.version}")
        self.dialog.setWindowModality(Qt.WindowModality.WindowModal)
        self.dialog.setAutoClose(False)
        self.dialog.setAutoReset(False)
        self.dialog.setMinimumDuration(0)
        self.dialog.setMinimumWidth(440)
        self.dialog.canceled.connect(self.cancel)
        self.dialog.show()
        self._start(UpdateThread(self.release, self))

    def _start(self, worker):
        self.worker = worker
        worker.completed.connect(self._completed)
        worker.failed.connect(self._failed)
        worker.progress.connect(self._progress)
        worker.finished.connect(self._finished)
        self.changed.emit()
        worker.start()

    def _progress(self, progress):
        if self.dialog is None or self.worker.cancel_event.is_set():
            return
        if self._phase != progress.phase:
            self._phase = progress.phase
            self._phase_started = time.monotonic()
        detail = format_progress(progress.done, progress.total, time.monotonic() - self._phase_started, "bytes")
        self.dialog.setLabelText(f"{progress.phase}…\n{detail}\nWordbender will restart after installation.")
        self.dialog.setRange(0, 1000 if progress.total else 0)
        if progress.total:
            self.dialog.setValue(min(999, progress.done * 1000 // progress.total))

    def _completed(self, result):
        if self.worker.release is None:
            if self.enabled and not self.window._closing and not self.worker.cancel_event.is_set():
                self.release = result
                self.status = (f"Wordbender {result.version} is available. Use Update in the top right."
                               if result else "You have the latest release.")
        else:
            staged, request = result
            if self.window._closing or self.worker.cancel_event.is_set():
                request.abort()
                staged.cleanup()
            else:
                self._pending = (staged, request)
        self.changed.emit()

    def _failed(self, message):
        self.status = f"Could not {'prepare the update' if self.busy else 'check for updates'}: {message}"
        if self.busy and not self.window._closing:
            QMessageBox.warning(self.window, "Update could not finish", self.status)
        self.changed.emit()

    def _finished(self):
        worker = self.worker
        self.worker = None
        worker.deleteLater()
        if self.dialog is not None:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        if self._pending is not None:
            staged, request = self._pending
            self._pending = None
            if self.window._closing or worker.cancel_event.is_set():
                request.abort()
                staged.cleanup()
            else:
                self._ready = (staged, request)
                self.installing = True
                self.status = "Restarting to install the update…"
                self.window.close()
        self.changed.emit()
        self.idle.emit()

    def commit_install(self):
        """Called only once all workers have stopped and close can be accepted."""
        if self._ready is None:
            return True
        staged, request = self._ready
        self._ready = None
        try:
            commit_update(request)
        except (OSError, ValueError) as error:
            request.abort()
            staged.cleanup()
            self.installing = False
            QMessageBox.warning(self.window, "Update could not start", str(error))
            return False
        return True

    def cancel(self):
        if self.worker is not None:
            self.worker.cancel_event.set()
