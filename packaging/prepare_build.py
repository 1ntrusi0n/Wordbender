"""Validate the pinned Windows toolchain and produce release metadata/artifacts."""

from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
from pathlib import Path
import platform
import shutil
import struct
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app_info import APP_NAME, AUTHOR, REPOSITORY_URL, VERSION


def requirement_pins(path: Path) -> dict[str, str]:
    pins = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r "):
            pins.update(requirement_pins(path.parent / line[3:].strip()))
        else:
            name, version = line.split("==", 1)
            pins[name] = version
    return pins


def verify_environment() -> dict[str, str]:
    if sys.platform != "win32" or sys.version_info[:3] != (3, 15, 1) or struct.calcsize("P") != 8:
        raise RuntimeError("This release requires Windows with Python 3.15.1 x64.")
    pins = requirement_pins(ROOT / "requirements-build.txt")
    for name, expected in pins.items():
        actual = metadata.version(name)
        if actual != expected:
            raise RuntimeError(f"{name}: expected {expected}, found {actual}. Install requirements-build.txt.")
    return pins


def make_icon(directory: Path) -> bytes:
    """Wrap the original PNG frames in an ICO container without resampling."""
    sizes = (16, 48, 64)
    images = [(size, (directory / f"icon{size}x{size}.png").read_bytes()) for size in sizes]
    offset = 6 + 16 * len(images)
    entries = []
    for size, png in images:
        if png[:8] != b"\x89PNG\r\n\x1a\n" or struct.unpack(">II", png[16:24]) != (size, size):
            raise ValueError(f"Expected an unchanged {size}x{size} PNG icon.")
        entries.append(struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    return struct.pack("<HHH", 0, 1, len(images)) + b"".join(entries) + b"".join(png for _, png in images)


def version_resource() -> str:
    version_tuple = tuple(int(piece) for piece in VERSION.split(".")) + (0,)
    values = {
        "CompanyName": AUTHOR,
        "FileDescription": APP_NAME,
        "FileVersion": VERSION + ".0",
        "InternalName": APP_NAME,
        "OriginalFilename": APP_NAME + ".exe",
        "ProductName": APP_NAME,
        "ProductVersion": VERSION,
        "Comments": REPOSITORY_URL,
    }
    strings = ",\n                ".join(f"StringStruct({key!r}, {value!r})" for key, value in values.items())
    return f"""# Generated from app_info.py; do not edit.
VSVersionInfo(
    ffi=FixedFileInfo(filevers={version_tuple!r}, prodvers={version_tuple!r},
        mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
    kids=[StringFileInfo([StringTable('040904B0', [
                {strings}
    ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
"""


def source_hashes() -> dict[str, str]:
    """Snapshot runtime source and assets so mid-build edits cannot ship unnoticed."""
    paths = set(ROOT.glob("*.py")) | {ROOT / "Wordbender.spec", ROOT / "update_helper.ps1"}
    paths.update(path for path in (ROOT / "icons").rglob("*") if path.is_file())
    paths.update((ROOT / "packaging" / "hooks").glob("*.py"))
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(paths)}


def prepare() -> None:
    packages = verify_environment()
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    (ROOT / "icons" / "Wordbender.ico").write_bytes(make_icon(ROOT / "icons"))
    (build / "version_info.txt").write_text(version_resource(), encoding="utf-8")
    manifest = {
        "application": APP_NAME,
        "version": VERSION,
        "author": AUTHOR,
        "repository": REPOSITORY_URL,
        "python": platform.python_version(),
        "architecture": "x64",
        "build_platform": platform.platform(),
        "packages": packages,
        "distribution": "PyInstaller onedir; windowed; dynamically linked Qt",
        "source_sha256": source_hashes(),
    }
    (build / "build-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    required_licenses = ("Python-LICENSE.txt", "Qt/LICENSES/LGPL-3.0-only.txt", "Qt/LICENSES/GPL-3.0-only.txt", "PyInstaller-COPYING.txt")
    for relative in required_licenses:
        if not (ROOT / "THIRD_PARTY_NOTICES" / relative).is_file():
            raise RuntimeError(f"Missing bundled license: {relative}")
    print(f"Validated Python 3.15.1 x64 and {len(packages)} pinned dependencies; metadata ready.")


def archive() -> Path:
    bundle = ROOT / "dist" / APP_NAME
    if not (bundle / f"{APP_NAME}.exe").is_file():
        raise RuntimeError("The onedir executable is missing. Build Wordbender.spec first.")
    manifest = json.loads((bundle / "_internal" / "build-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("source_sha256") != source_hashes():
        raise RuntimeError("Runtime source/assets changed after build preparation. Rebuild before creating the release ZIP.")
    for filename in ("README.md", "THIRD_PARTY_NOTICES.md", "VALIDATION.md"):
        if filename == "VALIDATION.md" and not (ROOT / filename).is_file():
            continue
        shutil.copyfile(ROOT / filename, bundle / filename)
    archive_path = bundle.parent / f"{APP_NAME}-{VERSION}-windows-x64.zip"
    # Stable entry order/timestamps; this does not promise byte-identical PE builds.
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for file in sorted(bundle.rglob("*")):
            if file.is_file():
                entry = zipfile.ZipInfo(file.relative_to(bundle.parent).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_DEFLATED
                entry.external_attr = 0o100644 << 16
                with file.open("rb") as source, output.open(entry, "w", force_zip64=True) as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
    with archive_path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    (bundle.parent / "SHA256SUMS.txt").write_text(f"{digest}  {archive_path.name}\n", encoding="ascii")
    print(f"Created {archive_path} ({archive_path.stat().st_size:,} bytes)")
    print(f"SHA-256: {digest}")
    return archive_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "archive"))
    args = parser.parse_args()
    if args.command == "prepare":
        prepare()
    else:
        archive()
