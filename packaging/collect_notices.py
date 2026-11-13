"""Refresh vendored runtime notices from this environment and Qt's tagged source.

Run manually when dependency pins change. Normal builds use the checked-in files
and do not need network access after package installation.
"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from html.parser import HTMLParser
from importlib import metadata
import json
from pathlib import Path, PurePosixPath
import sys
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
DESTINATION = ROOT / "THIRD_PARTY_NOTICES"
QT_TAG = "v6.12.0"
RAW_ROOT = f"https://raw.githubusercontent.com/qt/qtbase/{QT_TAG}/"


class LicenseBlocks(HTMLParser):
    """Extract the verbatim preformatted license blocks from Qt attribution pages."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag == "pre":
            self.depth += 1

    def handle_endtag(self, tag):
        if tag == "pre":
            self.depth -= 1
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)


def fetch(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "Wordbender-license-collection/0.1.0"})
    with urlopen(request, timeout=30) as response:
        return response.read()


def main() -> None:
    DESTINATION.mkdir(exist_ok=True)
    manifest = []

    def save(relative: str, data: bytes, origin: str) -> None:
        path = DESTINATION / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        manifest.append({"file": relative, "source": origin, "sha256": hashlib.sha256(data).hexdigest()})

    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    save("Python-LICENSE.txt", python_license.read_bytes(), "CPython 3.15.1 Windows distribution: LICENSE.txt; https://www.python.org/downloads/release/python-3151/")
    for package in ("PySide6", "PySide6_Essentials", "shiboken6", "pyinstaller"):
        distribution = metadata.distribution(package)
        for file in distribution.files or ():
            if "licenses/" in str(file).replace("\\", "/") and not str(file).endswith("/"):
                actual = Path(distribution.locate_file(file))
                if actual.is_file():
                    name = "PyInstaller-COPYING.txt" if package == "pyinstaller" and actual.name == "COPYING.txt" else f"{package}/{actual.name}"
                    save(name, actual.read_bytes(), f"{package} {distribution.version} wheel: {file}")

    tree = json.loads(fetch(f"https://api.github.com/repos/qt/qtbase/git/trees/{QT_TAG}?recursive=1"))
    paths = {item["path"] for item in tree["tree"] if item["type"] == "blob"}
    selected = {path for path in paths if path.startswith("LICENSES/")}
    attribution_paths = sorted(path for path in paths if path.startswith("src/") and path.endswith("qt_attribution.json") and not any(part in path for part in ("/test", "/wayland/", "/platforms/cocoa/")))
    with ThreadPoolExecutor(max_workers=8) as executor:
        records = list(executor.map(lambda path: (path, fetch(RAW_ROOT + path)), attribution_paths))
    for path, data in records:
        save("Qt/" + path, data, RAW_ROOT + path)
        # Some upstream attribution records contain literal newlines in strings.
        entries = json.loads(data, strict=False)
        if isinstance(entries, dict):
            entries = [entries]
        for entry in entries:
            names = entry.get("LicenseFile", [])
            if isinstance(names, str):
                names = [names]
            for name in names:
                # LicenseFile is normally relative to the attribution file.
                candidates = [str(PurePosixPath(path).parent / name)]
                if entry.get("Path"):
                    candidates.append(str(PurePosixPath(path).parent / entry["Path"] / name))
                for candidate in candidates:
                    # Normalize parent components without touching the local filesystem.
                    import posixpath
                    candidate = posixpath.normpath(candidate)
                    if candidate in paths:
                        selected.add(candidate)
                        break
                else:
                    raise RuntimeError(f"Unresolved upstream license file {name!r} in {path}")
    with ThreadPoolExecutor(max_workers=8) as executor:
        for path, data in executor.map(lambda path: (path, fetch(RAW_ROOT + path)), sorted(selected)):
            save("Qt/" + path, data, RAW_ROOT + path)
    openssl_url = "https://raw.githubusercontent.com/openssl/openssl/openssl-3.5.9/LICENSE.txt"
    save("OpenSSL-LICENSE.txt", fetch(openssl_url), openssl_url)
    for name in ("llvmpipe", "llvm"):
        url = f"https://doc.qt.io/qt-6.12/qt-attribution-{name}.html"
        parser = LicenseBlocks()
        parser.feed(fetch(url).decode("utf-8"))
        text = "".join(parser.parts).strip()
        if len(text) < 500:
            raise RuntimeError(f"No complete license blocks found in {url}")
        save(f"Qt-{name}-LICENSE.txt", (f"License blocks reproduced from {url}\n\n" + text + "\n").encode("utf-8"), url)
    (DESTINATION / "sources.json").write_text(json.dumps(sorted(manifest, key=lambda item: item["file"]), indent=2) + "\n", encoding="utf-8")
    print(f"Stored {len(manifest)} original license/attribution files with source URLs and SHA-256 hashes.")


if __name__ == "__main__":
    main()
