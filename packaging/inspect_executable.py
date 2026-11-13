"""Verify PE architecture, GUI subsystem, icon frames, and Windows version data."""

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

import pefile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app_info import APP_NAME, AUTHOR, VERSION


def inspect(path: Path) -> dict:
    with pefile.PE(str(path)) as pe:
        if pe.FILE_HEADER.Machine != 0x8664 or pe.OPTIONAL_HEADER.Subsystem != 2:
            raise AssertionError("Expected an x64 Windows GUI executable.")
        strings = {}
        for group in pe.FileInfo:
            for item in group:
                if item.Key == b"StringFileInfo":
                    for table in item.StringTable:
                        strings.update({key.decode(): value.decode() for key, value in table.entries.items()})
        for key, value in {"ProductName": APP_NAME, "CompanyName": AUTHOR, "FileVersion": VERSION + ".0", "OriginalFilename": APP_NAME + ".exe"}.items():
            if strings.get(key) != value:
                raise AssertionError(f"Incorrect PE version entry {key}: {strings.get(key)!r}")
        images = {}
        groups = []
        for kind in pe.DIRECTORY_ENTRY_RESOURCE.entries:
            if kind.id not in (3, 14):
                continue
            for entry in kind.directory.entries:
                for language in entry.directory.entries:
                    resource = language.data.struct
                    payload = pe.get_data(resource.OffsetToData, resource.Size)
                    if kind.id == 3:
                        images[entry.id] = payload
                    else:
                        groups.append(payload)
        found = {}
        for group in groups:
            _, kind, count = struct.unpack_from("<HHH", group)
            if kind != 1:
                raise AssertionError("Invalid PE icon group.")
            for index in range(count):
                width, height, _, _, _, _, size, resource_id = struct.unpack_from("<BBBBHHIH", group, 6 + 14 * index)
                payload = images[resource_id]
                if len(payload) != size:
                    raise AssertionError("PE icon resource length mismatch.")
                source = ROOT / "icons" / f"icon{width}x{height}.png"
                if not source.is_file() or payload != source.read_bytes():
                    raise AssertionError("PE icon differs from the original supplied PNG.")
                found[width] = hashlib.sha256(payload).hexdigest()
        if set(found) != {16, 48, 64}:
            raise AssertionError(f"Missing PE icon dimensions: {sorted(found)}")
        return {"path": str(path.resolve()), "machine": "AMD64", "subsystem": "Windows GUI", "version": strings, "icon_sha256": found}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    print(json.dumps(inspect(args.executable), indent=2))
