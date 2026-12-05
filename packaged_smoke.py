"""Bounded integration checks invoked by Wordbender.exe --smoke-test REPORT.json.

The caller chooses a test-report folder. Fixtures are created in a unique child
there and deliberately retained so a parent process can verify output survives
application exit. No existing input files or the user's Documents folder change.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import platform
import os
import re
import sys
import tempfile
import threading
import time
import traceback

from PySide6 import __version__ as pyside_version
from PySide6.QtCore import QCoreApplication, QEvent, QLibraryInfo, QSettings, QTimer, qVersion
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel

from app_info import APP_NAME, AUTHOR, VERSION, application_icon, default_output_directory, resource_path
from wordbender_core import GenerationSettings, build_plan, save_plan
from wordlist_filter import FilterRule, filter_matching, search_wordlist


def loaded_windows_modules() -> list[str]:
    """Return the actual loaded DLL paths, rather than their search locations."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    kernel32.GetModuleFileNameW.restype = wintypes.DWORD
    psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    psapi.EnumProcessModules.restype = wintypes.BOOL
    process = kernel32.GetCurrentProcess()
    capacity = 256
    while True:
        handles = (wintypes.HMODULE * capacity)()
        needed = wintypes.DWORD()
        if not psapi.EnumProcessModules(process, handles, ctypes.sizeof(handles), ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value <= ctypes.sizeof(handles):
            break
        capacity = needed.value // ctypes.sizeof(wintypes.HMODULE) + 16
    paths = []
    for handle in handles[:needed.value // ctypes.sizeof(wintypes.HMODULE)]:
        buffer = ctypes.create_unicode_buffer(32768)
        count = kernel32.GetModuleFileNameW(handle, buffer, len(buffer))
        if not count:
            raise ctypes.WinError(ctypes.get_last_error())
        if count >= len(buffer):
            raise RuntimeError("A loaded module path exceeds the Windows path limit.")
        paths.append(buffer.value)
    return sorted(set(paths), key=str.casefold)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _wait(app: QApplication, predicate, description: str, timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    raise TimeoutError(f"Timed out waiting for {description}.")


def run_smoke_test(report_path: Path, app: QApplication | None = None) -> int:
    """Write a JSON report and return 0 on success or 1 on any failed check."""
    report_path = Path(report_path).expanduser().resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    app = app or QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    report = {
        "application": APP_NAME,
        "version": VERSION,
        "author": AUTHOR,
        "success": False,
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "working_directory": str(Path.cwd()),
        "resource_directory": str(resource_path()),
        "python": platform.python_version(),
        "qt": qVersion(),
        "pyside": pyside_version,
        "qt_platform": app.platformName(),
        "qt_plugin_directory": QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath),
        "default_output_directory": str(default_output_directory()),
        "checks": [],
        "persistent_outputs": [],
        "screenshots": [],
    }
    started = time.monotonic()
    window = None
    fixture_root = Path(tempfile.mkdtemp(prefix="Wordbender smoke \u00e9 ", dir=report_path.parent))
    report["fixture_directory"] = str(fixture_root)

    def passed(name: str) -> None:
        report["checks"].append(name)

    def persistent(path: Path) -> None:
        report["persistent_outputs"].append({
            "path": str(path), "size": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })

    def capture(name: str) -> None:
        # QLabel word wrapping can post a second layout pass after status updates.
        # Capture the settled native layout, rather than its first intermediate frame.
        settle_until = time.monotonic() + 0.2
        while time.monotonic() < settle_until:
            app.processEvents()
            time.sleep(0.005)
        path = fixture_root / f"packaged-{name}.png"
        _require(window.grab().save(str(path)), "Could not save packaged GUI evidence.")
        report["screenshots"].append(str(path))
        report["device_pixel_ratio"] = window.devicePixelRatioF()

    try:
        icon = application_icon()
        for size in (16, 48, 64):
            _require(not icon.pixmap(size, size).isNull(), f"Missing {size}px application icon.")
            _require(resource_path("icons", f"icon{size}x{size}.png").is_file(), "Icon resource path is wrong.")
        _require(resource_path("icons", "Wordbender.ico").is_file(), "Missing Windows icon resource.")
        if report["frozen"]:
            _require(resource_path("THIRD_PARTY_NOTICES.md").is_file(), "Missing packaged dependency notices.")
            _require(resource_path("THIRD_PARTY_NOTICES", "Python-LICENSE.txt").is_file(), "Missing Python license.")
        output_default = default_output_directory().resolve()
        _require(not output_default.is_relative_to(resource_path().resolve()), "Default output must be outside bundled resources.")
        default_existed = output_default.exists()
        passed("icons_and_durable_default_output")

        from wordbender_gui import MainWindow

        preferences_path = fixture_root / "smoke preferences.ini"
        preferences = QSettings(str(preferences_path), QSettings.Format.IniFormat)
        window = MainWindow(settings=preferences)
        _require(window.windowTitle() == APP_NAME, "Wrong window title.")
        _require(Path(window.output_folder.text()) == default_output_directory(), "Window does not use the durable output default.")
        window.output_folder.setText(str(fixture_root / "generated \U0001f4a1"))
        for key, checkbox in window.group_checks.items():
            checkbox.setChecked(key == "3")
        window.length.setValue(2)
        window.prefix.setText("\u00e9-")
        window.suffix.setText("\U0001f642")
        window.show()

        from wordbender_update import ReleaseInfo
        from job_progress import format_progress
        _require(resource_path("update_helper.ps1").is_file(), "Missing updater helper resource.")
        _require(window.updater.enabled and window.updater.worker is None, "Unexpected update preference or live network check.")
        _require("500 entries/s" in format_progress(1000, 4000, 2), "Missing throughput formatter.")
        _require("6s left" in format_progress(1000, 4000, 2), "Missing time remaining estimate.")
        about_evidence = []
        def inspect_about():
            dialog = window.findChild(QDialog)
            if dialog is not None:
                checkbox = dialog.findChild(QCheckBox, "autoUpdates")
                credit = dialog.findChild(QLabel, "logoCredit")
                about_evidence.append(bool(checkbox and checkbox.isChecked() and credit and "https://icons8.com/" in credit.text()))
                dialog.grab().save(str(fixture_root / "packaged-about.png"))
                dialog.accept()
        QTimer.singleShot(100, inspect_about)
        window._about()
        _require(about_evidence == [True], "About update preference or Icons8 credit is missing.")
        window.updater.release = ReleaseInfo("99.0.0", "test.zip", "https://github.com/test", 1, "https://github.com/checksum")
        window.updater.changed.emit()
        window.resize(560, 500)
        app.processEvents()
        _require(window.update_button.isVisible() and window.update_button.parentWidget().rect().contains(window.update_button.geometry()), "Update button is clipped at narrow width.")
        capture("update-narrow")
        window.updater.release = None
        window.updater.changed.emit()
        window.resize(1140, 860)
        passed("updater_resources_about_credit_and_progress_estimates")

        def preview():
            _wait(app, lambda: window._plan is not None and window._preview_thread is None and window.generate_button.isEnabled(), "a valid GUI preview")
            return window._plan

        def generate():
            previous = window._last_output
            window.generate_button.click()
            _wait(app, lambda: window._generation_thread is None and window._last_output is not None and window._last_output != previous, "GUI generation")
            return window._last_output

        plan = preview()
        expected = "".join(f"\u00e9-{number:02d}\U0001f642\n" for number in range(100)).encode("utf-8")
        _require(plan.total == 100 and plan.size_bytes == len(expected), "Wrong masked preview.")
        output = generate()
        _require(output.read_bytes() == expected, "Masked GUI generation changed UTF-8 or line endings.")
        persistent(output)
        capture("combinations")
        passed("gui_preview_and_masked_generation")

        window.tabs.setCurrentIndex(1)
        window.word.setText("a")
        window.before_length.setValue(1)
        window.after_length.setValue(1)
        for key, checkbox in window.padding_group_checks.items():
            checkbox.setChecked(key == "3")
        plan = preview()
        expected = "".join(first + middle + last + "\n" for first in "0123456789" for middle in "a@4" for last in "0123456789").encode("utf-8")
        _require(plan.total == 300, "Wrong padded substitution count.")
        output = generate()
        _require(output.read_bytes() == expected, "Padded substitutions differ from the preview.")
        persistent(output)
        window.before_length.setValue(0)
        window.after_length.setValue(0)
        window.word.setText("\U0001f642" * 128)
        _require(preview().total == 1, "Unicode word was truncated or rejected.")
        output = generate()
        _require(output.read_bytes() == ("\U0001f642" * 128 + "\n").encode("utf-8"), "Non-BMP Unicode output was truncated.")
        persistent(output)
        passed("gui_padded_substitutions_and_unicode_word")

        window.word.setText("\U0001f642\n\U0001f4a1")
        window.append_numbers.setChecked(True)
        window.number_start.setValue(1)
        window.number_end.setValue(2)
        window.append_years.setChecked(True)
        window.year_start.setValue(2026)
        window.year_end.setValue(2026)
        window.append_symbols.setChecked(True)
        window.symbols.setText("!")
        window.use_min_length.setChecked(True)
        window.min_length.setValue(2)
        window.use_max_length.setChecked(True)
        window.max_length.setValue(5)
        window.use_max_results.setChecked(True)
        window.max_results.setText("8")
        expected_lines = ["\U0001f642!", "\U0001f6421", "\U0001f6421!", "\U0001f6422", "\U0001f6422!", "\U0001f6422026", "\U0001f4a1!", "\U0001f4a11"]
        plan = preview()
        _require(plan.total == 8 and plan.capped and list(plan.samples) == expected_lines, "Keyword/suffix/length-limit preview disagrees with expected order.")
        output = generate()
        _require(output.read_bytes() == ("\n".join(expected_lines) + "\n").encode("utf-8"), "Capped multi-keyword generation is incorrect.")
        persistent(output)
        capture("substitutions")
        window.tabs.setCurrentIndex(0)
        window.prefix.setText("")
        window.suffix.setText("")
        _require(preview().total == 8, "Shared result cap did not apply to combinations.")
        output = generate()
        _require(output.read_bytes() == b"00\n01\n02\n03\n04\n05\n06\n07\n", "Shared limits changed the combination order.")
        persistent(output)
        passed("gui_multiple_keywords_suffixes_and_shared_limits")

        cancel = threading.Event()
        plan = build_plan(GenerationSettings(groups=("3",), length=4))

        def stop_generation(written, total):
            if written:
                cancel.set()

        result = save_plan(plan, fixture_root, cancel, stop_generation)
        _require(result.cancelled and result.written == 1 and result.path is not None, "Generation cancellation failed.")
        _require(result.path.name.endswith(".partial.txt") and result.path.read_bytes() == b"0000\n", "Partial output was not retained safely.")
        persistent(result.path)
        passed("generation_cancellation_retains_partial")

        source = fixture_root / "wordlist caf\u00e9 \U0001f4a1.txt"
        original = b"\xef\xbb\xbf$2a$08$literal\r\n" + b"a" * 32 + b"\n" + "\u00e9\U0001f642\r\nkeep\n".encode("utf-8")
        source.write_bytes(original)
        prefix_rule = FilterRule(prefix="$2a$08$")
        search = search_wordlist(source, prefix_rule, threading.Event(), lambda progress: None)
        _require(search.matched_lines == 1 and search.samples[0].line_number == 1 and source.read_bytes() == original, "Prefix search mutated input or found the wrong line.")
        hash_search = search_wordlist(source, FilterRule(mode="hash", hash_types=("hex32",)), threading.Event(), lambda progress: None)
        _require(hash_search.matched_lines == 1 and hash_search.samples[0].line_number == 2, "Hash candidate search failed.")
        length_search = search_wordlist(source, FilterRule(mode="length", length=2), threading.Event(), lambda progress: None)
        _require(length_search.matched_lines == 1 and length_search.samples[0].text == "\u00e9\U0001f642", "Length search counted bytes instead of characters.")
        filtered = filter_matching(source, prefix_rule, threading.Event(), lambda progress: None)
        _require(filtered.removed_lines == search.matched_lines and filtered.kept_lines == 3, "Removal disagreed with search.")
        _require(source.read_bytes() == b"\xef\xbb\xbf" + original.split(b"\n", 1)[1], "Removal changed retained bytes.")
        persistent(source)
        passed("prefix_hash_length_search_and_safe_removal")

        source = fixture_root / "cancel filtering.txt"
        source.write_bytes(original)
        cancel = threading.Event()

        def stop_filter(progress):
            if progress.processed_bytes:
                cancel.set()

        filtered = filter_matching(source, prefix_rule, cancel, stop_filter)
        _require(filtered.cancelled and source.read_bytes() == original, "Cancelled removal changed the source.")
        cancel.set()
        cancelled_search = search_wordlist(source, prefix_rule, cancel, lambda progress: None)
        _require(cancelled_search.cancelled and source.read_bytes() == original, "Cancelled search changed the source.")
        _require(not tuple(fixture_root.glob("*.tmp")), "A cancelled filter left a temporary file.")
        passed("filter_and_search_cancellation_preserve_input")

        window.tabs.setCurrentIndex(2)
        panel = window.filter_panel
        panel.source_file.setText(str(source))
        panel.rule_mode.setCurrentIndex(0)
        panel.filter_prefix.setText("$2a$08$")
        _require(panel.search_button.isEnabled(), "GUI search is unavailable for a valid fixture.")
        panel.search_button.click()
        _wait(app, lambda: not panel.is_running(), "GUI wordlist search")
        _require(panel.match_preview.toPlainText() == "1: $2a$08$literal", "GUI search preview does not match the source.")
        _require(source.read_bytes() == original, "GUI search changed its input.")
        capture("cleanup")
        passed("gui_wordlist_search_preview")

        window.tabs.setCurrentIndex(3)
        panel = window.combine_panel
        first = fixture_root / "combine first.txt"
        second = fixture_root / "combine second.txt"
        first.write_bytes(b"\xef\xbb\xbfzebra\r\nApple\napple\napple\n")
        second.write_bytes("banana\nApple\nÉclair".encode("utf-8"))
        original_sources = (first.read_bytes(), second.read_bytes())
        panel.add_files([first, second])
        _require(panel.unique_check.isChecked() and panel.sorted_check.isChecked(), "Combine defaults are incorrect.")
        combined = fixture_root / "combined café.txt"
        panel._begin(combined)
        _wait(app, lambda: not panel.is_running(), "GUI wordlist combination")
        _require(combined.read_bytes() == "Apple\napple\nbanana\nzebra\nÉclair\n".encode("utf-8"), "Combined entries or sort order are incorrect.")
        _require((first.read_bytes(), second.read_bytes()) == original_sources, "Combining changed a source.")
        _require(panel.open_folder_button.isEnabled(), "The combined output location is unavailable.")
        persistent(combined)
        capture("combine")
        window.resize(700, 600)
        capture("combine-narrow")
        _require(not panel.start_button.visibleRegion().isEmpty(), "Combine action is clipped in a narrow window.")
        _require(not window.content_scroll.isAncestorOf(panel.footer), "Combine controls scroll out of view.")
        passed("gui_combine_unique_sorted_and_persistent_output")

        modules = loaded_windows_modules()
        report["loaded_modules"] = modules
        relevant = [path for path in modules if Path(path).name.lower().startswith(("python", "qt6", "pyside6", "shiboken6")) or Path(path).name.lower() in ("qwindows.dll", "qoffscreen.dll")]
        report["runtime_modules"] = relevant
        crt_modules = [path for path in modules if re.match(r"(?:vcruntime|msvcp|concrt)\d", Path(path).name.lower())]
        report["visual_cpp_runtime_modules"] = crt_modules
        windows_directory = Path(os.environ.get("SystemRoot", "C:/Windows")).resolve()
        report["windows_system_modules"] = [path for path in modules if Path(path).resolve().is_relative_to(windows_directory)]
        if report["frozen"] and sys.platform == "win32":
            bundle = Path(sys.executable).resolve().parent
            for name in ("python315.dll", "qt6core.dll", "qt6gui.dll", "qt6widgets.dll"):
                _require(any(Path(path).name.lower() == name for path in relevant), f"Missing loaded module evidence for {name}.")
            _require(all(Path(path).resolve().is_relative_to(bundle) for path in relevant), "Python or Qt loaded from outside the application bundle.")
            if app.platformName() == "windows":
                _require(any(Path(path).name.lower() == "qwindows.dll" for path in relevant), "Missing native qwindows.dll evidence.")
            _require(all(Path(path).resolve().is_relative_to(bundle) for path in crt_modules), "A Visual C++ redistributable DLL loaded from outside the bundle.")
            report["bundled_dlls"] = sorted(str(path.relative_to(bundle)) for path in bundle.rglob("*.dll"))
            passed("bundled_python_and_qt_module_paths")
            passed("bundled_visual_cpp_runtime_paths")

        remembered_output = window.output_folder.text()
        window.close()
        _wait(app, lambda: window._preview_thread is None and window._generation_thread is None and not window.filter_panel.is_running() and not window.combine_panel.is_running(), "all Qt workers to stop")
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        window = None
        preferences.sync()
        window = MainWindow(settings=QSettings(str(preferences_path), QSettings.Format.IniFormat))
        _require(window.output_folder.text() == remembered_output, "The chosen output folder was not remembered by a new window.")
        window.close()
        _wait(app, lambda: window._preview_thread is None and window._generation_thread is None and not window.filter_panel.is_running() and not window.combine_panel.is_running(), "the reopened window to stop")
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        window = None
        _require(output_default.exists() == default_existed, "The smoke test unexpectedly created the default output folder.")
        for artifact in report["persistent_outputs"]:
            _require(Path(artifact["path"]).is_file(), "Generated output disappeared when the window closed.")
        preferences.sync()
        report["preferences"] = {"path": str(preferences_path), "sha256": hashlib.sha256(preferences_path.read_bytes()).hexdigest(), "output_directory": remembered_output}
        passed("worker_shutdown_output_persistence_and_isolated_preferences")
        report["success"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if window is not None:
            try:
                window.close()
                _wait(app, lambda: window._preview_thread is None and window._generation_thread is None and not window.filter_panel.is_running() and not window.combine_panel.is_running(), "worker cleanup")
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            except Exception:
                report["cleanup_error"] = traceback.format_exc()
                report["success"] = False
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if report["success"] else 1
