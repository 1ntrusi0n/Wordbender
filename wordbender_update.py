"""Public GitHub release checks and verified staging for the Windows portable app.

Installation happens in the bundled PowerShell helper after the GUI exits. This
module never modifies the running installation or a source checkout.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile


REPOSITORY = "1ntrusi0n/Wordbender"
RELEASES_URL = f"https://github.com/{REPOSITORY}/releases"
LATEST_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_EXPANDED = 2 * 1024 * 1024 * 1024
MAX_ENTRIES = 20000
MANAGED = {"Wordbender.exe", "_internal", "README.md", "THIRD_PARTY_NOTICES.md",
           "THIRD_PARTY_NOTICES", "VALIDATION.md"}
DIRECTORIES = {"_internal", "THIRD_PARTY_NOTICES"}
_HOSTS = {"api.github.com", "github.com", "release-assets.githubusercontent.com",
          "objects.githubusercontent.com"}
_VERSION = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)\Z", re.ASCII)
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)


class UpdateCancelled(Exception):
    pass


@dataclass(frozen=True)
class ReleaseInfo:
    version: str
    archive_name: str
    archive_url: str
    archive_size: int
    checksum_url: str
    digest: str | None = None


@dataclass(frozen=True)
class UpdateProgress:
    phase: str
    done: int = 0
    total: int | None = None


@dataclass(frozen=True)
class StagedUpdate:
    directory: Path
    application: Path
    version: str

    def cleanup(self):
        # Only directories created by this module are accepted for cleanup.
        directory = self.directory.absolute()
        if directory.parent != Path(tempfile.gettempdir()).resolve() or not directory.name.startswith("wordbender-update-"):
            raise ValueError("Invalid update staging directory")
        assert_no_links(directory)
        if directory.exists():
            shutil.rmtree(directory)


@dataclass(frozen=True)
class HelperSession:
    request: Path
    process: subprocess.Popen

    def abort(self):
        """Stop only our uncommitted, waiting helper before discarding staging."""
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled("Update canceled")


def version_tuple(value):
    match = _VERSION.fullmatch(value) if isinstance(value, str) else None
    if match is None or len(value) > 50:
        raise ValueError("Unsupported release version")
    return tuple(int(part) for part in match.groups())


def _safe_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in _HOSTS or
            parsed.username or parsed.password or parsed.port not in (None, 443) or parsed.fragment):
        raise ValueError("Update downloads must use GitHub HTTPS URLs")
    return url


class _GitHubRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        _safe_url(newurl)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def _open(url):
    request = Request(_safe_url(url), headers={"User-Agent": "Wordbender-Updater",
                                            "Accept": "application/vnd.github+json"})
    return build_opener(_GitHubRedirects()).open(request, timeout=10)


def _read(url, limit, cancel=None):
    _check_cancel(cancel)
    result = bytearray()
    with _open(url) as response:
        while True:
            _check_cancel(cancel)
            block = response.read(min(64 * 1024, limit + 1 - len(result)))
            if not block:
                break
            result.extend(block)
            if len(result) > limit:
                raise ValueError("Update metadata is too large")
    _check_cancel(cancel)
    return bytes(result)


def parse_release(data, current_version):
    if not isinstance(data, dict):
        raise ValueError("Invalid release metadata")
    if data.get("draft") or data.get("prerelease"):
        return None
    tag = data.get("tag_name", "")
    # Unknown tag formats are not installable stable releases.
    try:
        candidate = version_tuple(tag)
    except ValueError:
        return None
    if candidate <= version_tuple(current_version):
        return None
    version = ".".join(map(str, candidate))
    name = f"Wordbender-{version}-windows-x64.zip"
    assets = data.get("assets", [])
    selected = {}
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") in (name, "SHA256SUMS.txt"):
            if asset["name"] in selected:
                raise ValueError("Release contains ambiguous update assets")
            selected[asset["name"]] = asset
    if set(selected) != {name, "SHA256SUMS.txt"}:
        raise ValueError("Release does not include the Windows update and checksums")
    archive = selected[name]
    size = archive.get("size")
    if type(size) is not int or not 0 < size <= MAX_ARCHIVE:
        raise ValueError("Invalid update download size")
    urls = []
    for asset in (archive, selected["SHA256SUMS.txt"]):
        url = _safe_url(asset.get("browser_download_url", ""))
        if not url.startswith(f"https://github.com/{REPOSITORY}/releases/download/"):
            raise ValueError("Update asset belongs to another repository")
        urls.append(url)
    digest = archive.get("digest")
    if digest is not None:
        if not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
            raise ValueError("Unsupported release digest")
        digest = digest[7:].lower()
    return ReleaseInfo(version, name, urls[0], size, urls[1], digest)


def check_for_update(current_version, cancel=None):
    return parse_release(json.loads(_read(LATEST_URL, 2 * 1024 * 1024, cancel)), current_version)


def checksum_for(payload, name):
    matches = []
    for line in payload.decode("utf-8-sig", errors="strict").splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line)
        if match and match[2] == name:
            matches.append(match[1].lower())
    if len(matches) != 1:
        raise ValueError("The release checksum is missing or ambiguous")
    return matches[0]


def _archive_entries(archive):
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
        raise ValueError("Update archive exceeds extraction limits")
    seen, kinds = set(), {}
    for entry in entries:
        name = entry.orig_filename
        if name != entry.filename:
            raise ValueError("Archive contains a normalized or truncated path")
        parts = name.rstrip("/").split("/")
        if ("\\" in name or "\x00" in name or not parts or parts[0] != "Wordbender" or
                any(not part or part in (".", "..") or part.endswith((".", " ")) or
                    re.search(r'[<>:"|?*\x00-\x1f]', part) or _DEVICE.match(part) for part in parts)):
            raise ValueError(f"Unsafe update archive path: {name!r}")
        if len(parts) == 1 and not entry.is_dir():
            raise ValueError("Invalid archive root")
        if len(parts) > 1 and (parts[1] not in MANAGED or
                (len(parts) > 2 and parts[1] not in DIRECTORIES) or
                (len(parts) == 2 and entry.is_dir() != (parts[1] in DIRECTORIES))):
            raise ValueError(f"Unexpected application file: {name!r}")
        mode = entry.external_attr >> 16
        if (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR) or
                (bool(mode & stat.S_IFDIR) and not entry.is_dir()) or
                entry.flag_bits & 1 or entry.external_attr & 0x400):
            raise ValueError("Links, special files, and encrypted files are not allowed")
        key = "/".join(parts).casefold()
        if key in seen:
            raise ValueError("Duplicate archive path")
        seen.add(key)
        is_directory = entry.is_dir()
        if key in kinds and kinds[key] != is_directory:
            raise ValueError("Archive file/directory conflict")
        kinds[key] = is_directory
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index]).casefold()
            if kinds.get(parent) is False:
                raise ValueError("Archive file/directory conflict")
            kinds[parent] = True
    for required in ("wordbender/wordbender.exe", "wordbender/_internal/build-manifest.json"):
        if kinds.get(required) is not False:
            raise ValueError("Update archive is missing required application files")
    return entries


def _validate_manifest(payload, version):
    manifest = json.loads(payload)
    if (manifest.get("application") != "Wordbender" or manifest.get("version") != version or
            manifest.get("architecture") != "x64" or
            not manifest.get("distribution", "").startswith("PyInstaller onedir")):
        raise ValueError("Update build manifest does not match the release")


def validate_archive(path, version):
    with zipfile.ZipFile(path) as archive:
        _archive_entries(archive)
        manifest = archive.getinfo("Wordbender/_internal/build-manifest.json")
        if manifest.file_size > 1024 * 1024:
            raise ValueError("Build manifest is too large")
        _validate_manifest(archive.read(manifest), version)


def stage_release(release, cancel, progress):
    directory = Path(tempfile.mkdtemp(prefix="wordbender-update-")).resolve()
    staged = StagedUpdate(directory, directory / "Wordbender", release.version)
    try:
        progress(UpdateProgress("Verifying release"))
        expected = checksum_for(_read(release.checksum_url, 1024 * 1024, cancel), release.archive_name)
        if release.digest is not None and expected != release.digest:
            raise ValueError("GitHub and release checksums disagree")
        path = directory / "download.zip"
        digest = hashlib.sha256()
        count = 0
        with _open(release.archive_url) as response, path.open("xb") as output:
            while True:
                _check_cancel(cancel)
                block = response.read(256 * 1024)
                if not block:
                    break
                count += len(block)
                if count > min(release.archive_size, MAX_ARCHIVE):
                    raise ValueError("Update download exceeds its advertised size")
                output.write(block)
                digest.update(block)
                progress(UpdateProgress("Downloading update", count, release.archive_size))
        _check_cancel(cancel)
        if count != release.archive_size or digest.hexdigest() != expected:
            raise ValueError("The update download failed its size or SHA-256 check")
        progress(UpdateProgress("Checking update"))
        validate_archive(path, release.version)
        _check_cancel(cancel)
        with zipfile.ZipFile(path) as archive:
            entries = _archive_entries(archive)
            total = sum(entry.file_size for entry in entries)
            written = 0
            for entry in entries:
                _check_cancel(cancel)
                target = directory.joinpath(*entry.filename.rstrip("/").split("/"))
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as output:
                    while block := source.read(256 * 1024):
                        _check_cancel(cancel)
                        written += len(block)
                        if written > MAX_EXPANDED:
                            raise ValueError("Update extraction exceeds its size limit")
                        output.write(block)
                        progress(UpdateProgress("Preparing update", written, total))
        _check_cancel(cancel)
        path.unlink()
        return staged
    except BaseException:
        staged.cleanup()
        raise


def assert_no_links(path):
    for ancestor in (path, *path.parents):
        if ancestor.is_symlink() or ancestor.is_junction():
            raise ValueError("Update paths cannot contain links or junctions")


def installation_directory():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).absolute()
    if executable.name != "Wordbender.exe" or not (executable.parent / "_internal").is_dir():
        return None
    return executable.parent


def launch_helper(staged, install_dir, helper_source, cancel):
    """Prepare a waiting helper. The GUI must commit apply.flag before closing."""
    assert_no_links(install_dir)
    assert_no_links(staged.directory)
    helper = staged.directory / "update_helper.ps1"
    shutil.copyfile(helper_source, helper)
    request = staged.directory / "request.json"
    request.write_text(json.dumps({"install_dir": str(install_dir), "staged_dir": str(staged.application),
                                  "parent_pid": os.getpid(), "expected_version": staged.version,
                                  "request_dir": str(staged.directory)}), encoding="utf-8")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    _check_cancel(cancel)
    process = subprocess.Popen([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                "-File", str(helper), "-RequestPath", str(request)],
                               creationflags=subprocess.CREATE_NO_WINDOW,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        status_path = staged.directory / "status.json"
        while time.monotonic() < deadline:
            _check_cancel(cancel)
            if status_path.exists():
                status = json.loads(status_path.read_text(encoding="utf-8-sig"))
                if status["state"] == "ready":
                    return HelperSession(request, process)
                if status["state"] == "failed":
                    raise RuntimeError(status.get("error") or "Could not prepare the updater")
            if process.poll() is not None:
                raise RuntimeError("The updater exited before it was ready")
            cancel.wait(0.1)
        raise RuntimeError("The updater did not become ready in time")
    except BaseException:
        # This is our own helper, still waiting without permission to apply.
        process.terminate()
        process.wait(timeout=10)
        raise


def commit_update(request):
    if isinstance(request, HelperSession):
        if request.process.poll() is not None:
            raise OSError("The update helper exited. Please try Update again.")
        status = json.loads((request.request.parent / "status.json").read_text(encoding="utf-8-sig"))
        if status.get("state") != "ready":
            raise OSError(status.get("error") or "The update helper is not ready")
        request = request.request
    flag = request.parent / "apply.flag"
    with flag.open("x", encoding="ascii") as stream:
        stream.write("apply")
        stream.flush()
        os.fsync(stream.fileno())


def update_result(request):
    """Read our helper's outcome; never delete a caller-supplied command-line path."""
    request = Path(request).absolute()
    if (request.name != "request.json" or request.parent.parent != Path(tempfile.gettempdir()).resolve() or
            not request.parent.name.startswith("wordbender-update-")):
        raise ValueError("Invalid update result path")
    assert_no_links(request)
    status = json.loads((request.parent / "status.json").read_text(encoding="utf-8-sig"))
    if status.get("state") not in ("complete", "failed"):
        raise ValueError("The update has not finished")
    return status
