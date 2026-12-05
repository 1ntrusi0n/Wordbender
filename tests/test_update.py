"""Release validation, hostile archives, downloads, and real Windows installation."""

import copy
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import warnings
import zipfile

import wordbender_update as update


VERSION = "0.3.0"
NAME = f"Wordbender-{VERSION}-windows-x64.zip"
MANIFEST = {"application": "Wordbender", "version": VERSION, "architecture": "x64",
            "distribution": "PyInstaller onedir; windowed; dynamically linked Qt"}


def release_data(version=VERSION):
    name = f"Wordbender-{version}-windows-x64.zip"
    base = f"https://github.com/{update.REPOSITORY}/releases/download/v{version}/"
    return {"tag_name": "v" + version, "draft": False, "prerelease": False, "assets": [
        {"name": name, "browser_download_url": base + name, "size": 4096},
        {"name": "SHA256SUMS.txt", "browser_download_url": base + "SHA256SUMS.txt", "size": 100}]}


def archive_bytes(additional=(), *, manifest=None):
    stream = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("Wordbender/Wordbender.exe", b"MZ-test")
            archive.writestr("Wordbender/_internal/build-manifest.json", json.dumps(manifest or MANIFEST))
            archive.writestr("Wordbender/_internal/runtime.dll", b"new-runtime")
            for name, content in additional:
                if isinstance(name, str):
                    raw_name = name
                    name = zipfile.ZipInfo(name)
                    name.filename = raw_name
                archive.writestr(name, content)
    return stream.getvalue()


class ReleaseTests(unittest.TestCase):
    def test_versions_are_compared_numerically(self):
        self.assertEqual(update.parse_release(release_data(), "0.2.99").version, VERSION)
        self.assertIsNotNone(update.parse_release(release_data("0.10.0"), "0.9.9"))
        for version in (VERSION, "0.10.0", "1.0.0"):
            self.assertIsNone(update.parse_release(release_data(), version))

    def test_only_stable_numeric_releases(self):
        for tag in ("v0.3.0-rc.1", "latest", "v1", "v0.3.00", "v0.3.0junk", "v0.3.0\n"):
            data = release_data()
            data["tag_name"] = tag
            self.assertIsNone(update.parse_release(data, "0.2.0"))
        for flag in ("draft", "prerelease"):
            data = release_data()
            data[flag] = True
            self.assertIsNone(update.parse_release(data, "0.2.0"))

    def test_missing_or_ambiguous_assets(self):
        for indices in ([], [0], [1], [0, 1, 0]):
            data = release_data()
            data["assets"] = [data["assets"][index] for index in indices]
            with self.assertRaises(ValueError):
                update.parse_release(data, "0.2.0")

    def test_asset_size_digest_and_repository_validation(self):
        for field, value in (("size", -1), ("size", True), ("size", update.MAX_ARCHIVE + 1),
                             ("digest", "md5:123"), ("browser_download_url", "http://github.com/update.zip"),
                             ("browser_download_url", "https://github.com/other/repo/releases/download/v1/file.zip")):
            data = release_data()
            data["assets"][0][field] = value
            with self.assertRaises(ValueError):
                update.parse_release(data, "0.2.0")

    def test_redirects_are_restricted_to_github_https(self):
        for url in ("file:///C:/secret", "http://github.com/", "https://github.com.evil.test/",
                    "https://user@github.com/file", "https://github.com:123/file"):
            with self.assertRaises(ValueError):
                update._safe_url(url)
        self.assertEqual(update._safe_url("https://release-assets.githubusercontent.com/a"),
                         "https://release-assets.githubusercontent.com/a")

    def test_checksum_entry_is_exact_and_unambiguous(self):
        digest = "a" * 64
        self.assertEqual(update.checksum_for(f"{digest}  {NAME}\n".encode(), NAME), digest)
        for payload in (b"", f"{digest}  other.zip\n".encode(), (f"{digest}  {NAME}\n" * 2).encode()):
            with self.assertRaises(ValueError):
                update.checksum_for(payload, NAME)

    def test_source_runs_are_never_installations(self):
        with patch.object(sys, "frozen", False, create=True):
            self.assertIsNone(update.installation_directory())


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "update.zip"
        self.path.write_bytes(archive_bytes())
        update.validate_archive(self.path, VERSION)

    def test_unsafe_names(self):
        for name in ("../escape.exe", "/escape.exe", "C:/escape.exe", "Wordbender/../../escape",
                     r"Wordbender\_internal\file", "Wordbender/_internal/CON.txt", "Wordbender/_internal/COM1.dll",
                     "Wordbender/_internal/NUL", "Wordbender/_internal/file:stream", "Wordbender/_internal/name.",
                     "Wordbender/_internal/name ", "Wordbender/_internal//file", "Wordbender/user-output.txt"):
            with self.subTest(name=name):
                self.path.write_bytes(archive_bytes([(name, b"bad")]))
                with self.assertRaises(ValueError):
                    update.validate_archive(self.path, VERSION)

    def test_collisions_and_links(self):
        link = zipfile.ZipInfo("Wordbender/_internal/link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for additional in ([(link, b"../../outside")], [("Wordbender/Wordbender.exe", b"duplicate")],
                           [("Wordbender/_internal/RUNTIME.DLL", b"duplicate")],
                           [("Wordbender/_internal/config", b"file"), ("Wordbender/_internal/config/settings", b"child")]):
            self.path.write_bytes(archive_bytes(additional))
            with self.assertRaises(ValueError):
                update.validate_archive(self.path, VERSION)

    def test_manifest_and_size_limits(self):
        for field, value in (("version", "0.1.0"), ("architecture", "arm64"),
                             ("application", "Other"), ("distribution", "untrusted layout")):
            manifest = {**MANIFEST, field: value}
            self.path.write_bytes(archive_bytes(manifest=manifest))
            with self.assertRaises(ValueError):
                update.validate_archive(self.path, VERSION)
        self.path.write_bytes(archive_bytes())
        with patch.object(update, "MAX_EXPANDED", 10), self.assertRaises(ValueError):
            update.validate_archive(self.path, VERSION)
        with patch.object(update, "MAX_ENTRIES", 1), self.assertRaises(ValueError):
            update.validate_archive(self.path, VERSION)


class DownloadTests(unittest.TestCase):
    def run_download(self, payload, *, checksum=None, event=None, progress=None, advertised_size=None):
        digest = checksum or hashlib.sha256(payload).hexdigest()
        data = release_data()
        data["assets"][0]["size"] = advertised_size or len(payload)
        release = update.parse_release(data, "0.2.0")
        directories = []
        real_mkdtemp = tempfile.mkdtemp
        def make(**kwargs):
            directory = real_mkdtemp(**kwargs)
            directories.append(Path(directory))
            return directory
        def response(url):
            return io.BytesIO(f"{digest}  {NAME}\n".encode() if url.endswith("SHA256SUMS.txt") else payload)
        with patch.object(update.tempfile, "mkdtemp", side_effect=make), patch.object(update, "_open", side_effect=response):
            try:
                result = update.stage_release(release, event or threading.Event(), progress or (lambda p: None))
            except Exception:
                self.assertTrue(directories and all(not directory.exists() for directory in directories))
                raise
        self.addCleanup(result.cleanup)
        return result

    def test_valid_download_extracts_verified_package(self):
        progress = []
        staged = self.run_download(archive_bytes(), progress=progress.append)
        self.assertEqual((staged.application / "Wordbender.exe").read_bytes(), b"MZ-test")
        self.assertFalse((staged.directory / "download.zip").exists())
        self.assertIn("Downloading update", {p.phase for p in progress})
        self.assertIn("Preparing update", {p.phase for p in progress})

    def test_bad_checksum_archive_or_length_leaves_no_staging(self):
        for payload, kwargs in ((archive_bytes(), {"checksum": "0" * 64}),
                                (archive_bytes(), {"advertised_size": 1}),
                                (archive_bytes(), {"advertised_size": 100000}),
                                (archive_bytes([("../escape", b"bad")]), {})):
            with self.assertRaises(ValueError):
                self.run_download(payload, **kwargs)

    def test_cancel_before_network_and_during_download_or_extraction(self):
        event = threading.Event()
        event.set()
        with patch.object(update, "_open", side_effect=AssertionError("Unexpected network")):
            with self.assertRaises(update.UpdateCancelled):
                update.stage_release(update.parse_release(release_data(), "0.2.0"), event, lambda p: None)
        for phase in ("Downloading update", "Preparing update"):
            event = threading.Event()
            def progress(p):
                if p.phase == phase:
                    event.set()
            with self.assertRaises(update.UpdateCancelled):
                self.run_download(archive_bytes(), event=event, progress=progress)


@unittest.skipUnless(sys.platform == "win32", "Windows updater helper")
class HelperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="wordbender-helper-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.install = self.root / "installed app & test"
        self.stage = self.root / "stage $ test"
        self.package = self.stage / "Wordbender"
        for root, content in ((self.install, b"old"), (self.package, b"new")):
            (root / "_internal").mkdir(parents=True)
            (root / "Wordbender.exe").write_bytes(content)
            (root / "_internal" / "runtime.dll").write_bytes(content)
            (root / "_internal" / "build-manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
        (self.install / "my-wordlist.txt").write_bytes(b"user data")
        (self.install / "README.md").write_bytes(b"old readme")
        self.request = self.stage / "request.json"
        self.request.write_text(json.dumps({"install_dir": str(self.install), "staged_dir": str(self.package),
                                           "parent_pid": 0, "expected_version": VERSION,
                                           "request_dir": str(self.stage)}), encoding="utf-8")
        self.helper = Path(__file__).resolve().parent.parent / "update_helper.ps1"

    def run_helper(self, commit=True):
        if commit:
            update.commit_update(self.request)
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                 "-File", str(self.helper), "-RequestPath", str(self.request), "-NoRestart"],
                                capture_output=True, text=True, timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
        status = json.loads((self.stage / "status.json").read_text(encoding="utf-8-sig"))
        return result, status

    def assert_original(self):
        self.assertEqual((self.install / "Wordbender.exe").read_bytes(), b"old")
        self.assertEqual((self.install / "_internal" / "runtime.dll").read_bytes(), b"old")
        self.assertEqual((self.install / "README.md").read_bytes(), b"old readme")
        self.assertEqual((self.install / "my-wordlist.txt").read_bytes(), b"user data")
        self.assertFalse(list(self.install.glob(".wordbender-update-backup-*")))

    def test_success_replaces_only_managed_files(self):
        result, status = self.run_helper()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(status["state"], "complete")
        self.assertEqual((self.install / "Wordbender.exe").read_bytes(), b"new")
        self.assertEqual((self.install / "_internal" / "runtime.dll").read_bytes(), b"new")
        self.assertEqual((self.install / "my-wordlist.txt").read_bytes(), b"user data")
        self.assertFalse((self.install / "README.md").exists())
        self.assertFalse(list(self.install.glob(".wordbender-update-backup-*")))

    def test_missing_commit_marker_preserves_installation(self):
        result, status = self.run_helper(commit=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(status["state"], "failed")
        self.assert_original()

    def test_invalid_manifest_preserves_installation(self):
        path = self.package / "_internal" / "build-manifest.json"
        path.write_text(json.dumps({**MANIFEST, "version": "0.1.0"}), encoding="utf-8")
        result, status = self.run_helper()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(status["state"], "failed")
        self.assert_original()

    def test_copy_failure_restores_previous_files(self):
        import ctypes
        from ctypes import wintypes
        create = ctypes.windll.kernel32.CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        close = ctypes.windll.kernel32.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        handle = create(str(self.package / "_internal" / "runtime.dll"), 0x80000000, 0, None, 3, 0, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        try:
            result, status = self.run_helper()
        finally:
            close(handle)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(status["state"], "failed")
        self.assert_original()

    def test_helper_waits_for_parent_exit_before_replacing_files(self):
        parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        helper = None
        try:
            data = json.loads(self.request.read_text())
            data["parent_pid"] = parent.pid
            self.request.write_text(json.dumps(data), encoding="utf-8")
            helper = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                       "-File", str(self.helper), "-RequestPath", str(self.request), "-NoRestart"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic() + 20
            status_path = self.stage / "status.json"
            while not status_path.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(json.loads(status_path.read_text())["state"], "ready")
            update.commit_update(self.request)
            self.assert_original()
            self.assertIsNone(helper.poll())
            parent.terminate()
            parent.wait(timeout=10)
            self.assertEqual(helper.wait(timeout=30), 0)
            self.assertEqual(json.loads(status_path.read_text())["state"], "complete")
            self.assertEqual((self.install / "Wordbender.exe").read_bytes(), b"new")
        finally:
            for process in (parent, helper):
                if process is not None and process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
