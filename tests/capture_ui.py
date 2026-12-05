"""Capture the real Widgets UI; run separately for each QT_SCALE_FACTOR.

Example: python tests/capture_ui.py --scale 1.5 --output artifacts/ui-150
"""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", default="1")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--width", type=int, default=1140)
    parser.add_argument("--height", type=int, default=860)
    parser.add_argument("--extra-states", action="store_true", help="Also capture limits, validation, long paths, and held-worker fixtures")
    args = parser.parse_args()
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_SCALE_FACTOR"] = args.scale
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication
    import wordbender_gui as gui
    import filter_gui
    import combine_gui
    from wordbender_update import ReleaseInfo
    from wordlist_combine import CombineProgress
    from wordlist_filter import FilterProgress

    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    for filename in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf"):
        font = Path("C:/Windows/Fonts") / filename
        if font.exists():
            QFontDatabase.addApplicationFont(str(font))
    gui.configure_application(app)
    args.output.mkdir(parents=True, exist_ok=True)

    def settle(predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        raise TimeoutError("UI did not become idle")

    captured = []

    def capture(window, name):
        # Process several frames so deferred layout/polish work has settled.
        deadline = time.monotonic() + 0.08
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        if not window.grab().save(str(args.output / (name + ".png"))):
            raise RuntimeError(f"Could not save {name}")
        captured.append(name)

    with tempfile.TemporaryDirectory(prefix="wordbender-capture-") as temporary:
        preferences = QSettings(str(Path(temporary) / "preferences.ini"), QSettings.Format.IniFormat)
        window = gui.MainWindow(settings=preferences)
        # Explicit logical capture dimensions; normal startup clamps to the screen.
        window.resize(args.width, args.height)
        window.show()
        window.output_folder.setText(str(gui.default_output_directory()))
        settle(lambda: window._preview_thread is None and window._plan is not None)
        capture(window, "combinations")
        window.updater.release = ReleaseInfo("99.0.0", "test.zip", "https://github.com/test", 1, "https://github.com/checksum")
        window.updater.changed.emit()
        capture(window, "update-available-held-fixture")
        window.updater.release = None
        window.updater.changed.emit()
        window.nav_buttons[1].click()
        window.word.setText("Coffee\nSummer\nWeekend")
        window.include_case.setChecked(True)
        window.append_numbers.setChecked(True)
        window.number_end.setValue(9)
        window.append_symbols.setChecked(True)
        window.symbols.setText("!?")
        settle(lambda: window._preview_thread is None and window._plan is not None)
        window.content_scroll.verticalScrollBar().setValue(0)
        app.processEvents()
        capture(window, "substitutions")
        if args.extra_states:
            window.append_years.setChecked(True)
            window.use_max_length.setChecked(True)
            window.max_length.setValue(24)
            window.use_max_results.setChecked(True)
            window.max_results.setText("50000")
            settle(lambda: window._preview_thread is None and window._plan is not None)
            window.content_scroll.ensureWidgetVisible(window.append_numbers, 10, 20)
            capture(window, "substitutions-suffixes")
            window.content_scroll.ensureWidgetVisible(window.max_results, 10, 20)
            capture(window, "output-limits")
            window.word.setText("")
            settle(lambda: window._preview_thread is None and window.count_label.text() == "Check your settings")
            window.content_scroll.verticalScrollBar().setValue(0)
            capture(window, "validation-error")
            window.nav_buttons[0].click()
            window.use_max_length.setChecked(False)
            window.max_results.setText("10")
            window.length.setValue(128)
            settle(lambda: window._preview_thread is None and window._plan is not None)
            window.content_scroll.ensureWidgetVisible(window.preview_note, 10, 20)
            capture(window, "huge-capped-availability")
            window.length.setValue(3)
            window.use_max_results.setChecked(False)
            window.output_folder.setText(str(Path(temporary) / "bounded-visual-output"))
            settle(lambda: window._preview_thread is None and window._plan is not None)
            save = gui.save_plan

            def held_save(plan, directory, cancel, progress):
                # Deliberately held visual fixture; progress is illustrative.
                cancel.wait(timeout=1)
                progress(plan.total // 3, plan.total)
                cancel.wait(timeout=10)
                return save(plan, directory, cancel, progress)

            with patch.object(gui, "save_plan", side_effect=held_save):
                window.generate_button.click()
                settle(lambda: window.progress_bar.value() > 0)
                capture(window, "active-generation-held-fixture")
                window.cancel_button.click()
                settle(lambda: window._generation_thread is None)
        window.nav_buttons[2].click()
        source = Path(temporary) / "sample-wordlist.txt"
        source.write_text("Coffee\n" + "a" * 32 + "\nSummer2026\n" + "B" * 64 + "\n", encoding="utf-8")
        window.filter_panel.source_file.setText(str(source))
        window.filter_panel.rule_mode.setCurrentIndex(2)
        window.filter_panel.search_button.click()
        settle(lambda: not window.filter_panel.is_running())
        app.processEvents()
        window.content_scroll.verticalScrollBar().setValue(0)
        capture(window, "cleanup")
        if args.extra_states:
            window.filter_panel.source_file.setText(
                str(Path(temporary) / ("very-long-dictionary-folder-name-" * 4) / "large-wordlist.txt")
            )
            window.filter_panel.source_file.setCursorPosition(0)
            capture(window, "long-wordlist-path")
            window.filter_panel.source_file.setText(str(source))
            search = filter_gui.search_wordlist

            def held_search(path, rule, cancel, progress):
                # Illustrative large counters; the only real source is 4 lines.
                cancel.wait(timeout=1)
                progress(FilterProgress(64 * 1024**2, 256 * 1024**2, 750000, 250000))
                cancel.wait(timeout=10)
                return search(path, rule, cancel, progress)

            with patch.object(filter_gui, "search_wordlist", side_effect=held_search):
                window.filter_panel.search_button.click()
                settle(lambda: window.filter_panel.progress_bar.value() > 0)
                capture(window, "active-cleanup-held-fixture")
                window.filter_panel.cancel_button.click()
                settle(lambda: not window.filter_panel.is_running())

            second = Path(temporary) / "second-wordlist.txt"
            second.write_text("apple\nBanana\n", encoding="utf-8")
            window.nav_buttons[3].click()
            panel = window.combine_panel
            panel.add_files([source, second])
            combine = combine_gui.combine_wordlists
            def held_combine(paths, destination, **kwargs):
                kwargs["cancel"].wait(timeout=1)
                kwargs["progress"](CombineProgress("reading", 64 * 1024**2, 256 * 1024**2, 1000000, 0, 250000))
                kwargs["cancel"].wait(timeout=10)
                return combine(paths, destination, **kwargs)
            with patch.object(combine_gui, "combine_wordlists", side_effect=held_combine):
                panel._begin(Path(temporary) / "combined.txt")
                settle(lambda: panel.progress_bar.value() > 0)
                capture(window, "active-combine-held-fixture")
                panel.cancel_button.click()
                settle(lambda: not panel.is_running())

        def capture_about():
            dialog = app.activeModalWidget()
            if dialog is not None:
                dialog.grab().save(str(args.output / "about.png"))
                captured.append("about")
                dialog.accept()

        QTimer.singleShot(80, capture_about)
        window.about_button.click()
        window.close()
        settle(lambda: window._preview_thread is None and not window.filter_panel.is_running())
        window.close()
    (args.output / "manifest.json").write_text(json.dumps({
        "scale_factor": args.scale, "logical_width": args.width, "logical_height": args.height,
        "states": captured,
        "visual_fixture_note": "Held-fixture images use illustrative progress or an available-release fixture. All other states use the real backend and bounded temporary files. Responsiveness is verified separately.",
    }, indent=2) + "\n", encoding="utf-8")
    print(f"Captured scale {args.scale} at {args.width}x{args.height}: {args.output}")


if __name__ == "__main__":
    main()
