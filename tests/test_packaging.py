"""Check packaged-resource assumptions and bounded source-mode release smoke tests."""

import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import app_info
import packaged_smoke


ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("wordbender_build_support", ROOT / "packaging" / "prepare_build.py")
build_support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_support)


class PackagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def test_identity_and_version_resource_agree(self):
        self.assertEqual(app_info.APP_NAME, "Wordbender")
        self.assertEqual(app_info.AUTHOR, "1ntrusi0n")
        self.assertEqual(app_info.VERSION, "0.3.0")
        self.assertEqual(app_info.REPOSITORY_URL, "https://github.com/1ntrusi0n/Wordbender")
        resource = build_support.version_resource()
        compile(resource, "version_info.txt", "eval")
        self.assertIn("filevers=(0, 3, 0, 0)", resource)
        self.assertIn("StringStruct('ProductName', 'Wordbender')", resource)
        self.assertIn("StringStruct('CompanyName', '1ntrusi0n')", resource)

    def test_ico_contains_the_original_png_bytes_and_real_dimensions(self):
        payload = (ROOT / "icons" / "Wordbender.ico").read_bytes()
        self.assertEqual(payload, build_support.make_icon(ROOT / "icons"))
        self.assertEqual(struct.unpack_from("<HHH", payload), (0, 1, 3))
        for index, size in enumerate((16, 48, 64)):
            width, height, colors, reserved, planes, bpp, length, offset = struct.unpack_from("<BBBBHHII", payload, 6 + 16 * index)
            self.assertEqual((width, height, planes, bpp), (size, size, 1, 32))
            self.assertEqual(payload[offset:offset + length], (ROOT / "icons" / f"icon{size}x{size}.png").read_bytes())
        icon = app_info.application_icon()
        self.assertEqual({size.width() for size in icon.availableSizes()}, {16, 48, 64})
        self.assertFalse(icon.pixmap(48, 48).isNull())

    def test_resources_are_independent_of_the_working_directory(self):
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                self.assertEqual(app_info.resource_path("icons", "icon16x16.png"), ROOT / "icons" / "icon16x16.png")
                self.assertFalse(app_info.application_icon().isNull())
            finally:
                os.chdir(previous)

    def test_default_output_uses_documents_without_creating_a_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            documents = Path(temporary) / "Documents with spaces"
            with patch.object(app_info.QStandardPaths, "writableLocation", return_value=str(documents)):
                self.assertEqual(app_info.default_output_directory(), documents / "Wordbender" / "output")
            self.assertFalse(documents.exists())
        with patch.object(app_info.QStandardPaths, "writableLocation", return_value=""):
            self.assertEqual(app_info.default_output_directory(), Path.home() / "Documents" / "Wordbender" / "output")

    def test_pinned_build_dependencies_and_spec_are_complete(self):
        pins = build_support.requirement_pins(ROOT / "requirements-build.txt")
        self.assertEqual(pins["PySide6"], "6.12.0")
        self.assertEqual(pins["pyinstaller"], "6.22.3")
        self.assertTrue({"shiboken6", "pyinstaller-hooks-contrib", "pefile", "altgraph", "packaging", "pywin32-ctypes", "setuptools"}.issubset(pins))
        compile((ROOT / "Wordbender.spec").read_text(encoding="utf-8"), "Wordbender.spec", "exec")
        compile((ROOT / "packaging" / "hooks" / "hook-PySide6.QtGui.py").read_text(encoding="utf-8"), "QtGui hook", "exec")
        hashes = build_support.source_hashes()
        for relative in ("wordbender_gui.py", "wordbender_core.py", "wordbender_update.py", "update_helper.ps1", "theme.py", "packaged_smoke.py", "Wordbender.spec", "icons/Wordbender.ico", "icons/chevron-down.png"):
            self.assertEqual(hashes[relative], hashlib.sha256((ROOT / relative).read_bytes()).hexdigest())

    def test_vendored_license_inventory_matches_the_files(self):
        root = ROOT / "THIRD_PARTY_NOTICES"
        manifest = json.loads((root / "sources.json").read_text(encoding="utf-8"))
        names = {entry["file"] for entry in manifest}
        self.assertTrue({"Python-LICENSE.txt", "PyInstaller-COPYING.txt", "Qt/LICENSES/LGPL-3.0-only.txt", "Qt/LICENSES/GPL-3.0-only.txt"}.issubset(names))
        for entry in manifest:
            with self.subTest(file=entry["file"]):
                self.assertEqual(hashlib.sha256((root / entry["file"]).read_bytes()).hexdigest(), entry["sha256"])

    @unittest.skipUnless(sys.platform == "win32", "Windows module evidence")
    def test_windows_module_inventory_identifies_the_running_runtime(self):
        modules = packaged_smoke.loaded_windows_modules()
        names = {Path(path).name.lower() for path in modules}
        self.assertIn("python315.dll", names)
        self.assertIn("qt6core.dll", names)
        self.assertIn("qt6widgets.dll", names)
        self.assertTrue(all(Path(path).is_absolute() for path in modules))

    def test_smoke_mode_uses_test_preferences_and_retains_verified_outputs(self):
        import wordbender_gui

        with tempfile.TemporaryDirectory() as temporary:
            report_path = Path(temporary) / "external working folder" / "report.json"
            # A smoke run must pass its own INI store; no real user preferences.
            with patch.object(wordbender_gui, "QSettings", side_effect=AssertionError("Smoke test touched user settings")):
                status = packaged_smoke.run_smoke_test(report_path, self.app)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(status, 0, report.get("error", report.get("cleanup_error")))
            self.assertTrue(report["success"])
            self.assertIn("gui_multiple_keywords_suffixes_and_shared_limits", report["checks"])
            self.assertIn("gui_combine_unique_sorted_and_persistent_output", report["checks"])
            self.assertIn("worker_shutdown_output_persistence_and_isolated_preferences", report["checks"])
            self.assertGreaterEqual(len(report["persistent_outputs"]), 7)
            for artifact in report["persistent_outputs"]:
                path = Path(artifact["path"])
                self.assertTrue(path.is_relative_to(Path(temporary)))
                self.assertEqual(path.stat().st_size, artifact["size"])
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), artifact["sha256"])


if __name__ == "__main__":
    unittest.main()
