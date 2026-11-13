r"""Manual synthetic performance check for the streaming wordlist filter.

Run from the project root:
    .venv\Scripts\python.exe tests\benchmark_filter.py

Creates only temporary files. Defaults compare 8 MiB and 128 MiB inputs at a
fixed 4 MiB chunk size, then filter retained and removed 32 MiB single lines.
Measures filter time and peak Python allocations, not whole-process RSS or OS
filesystem cache. These bounded cases do not represent a hundreds-of-GB test.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import tracemalloc
from dataclasses import dataclass

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import wordlist_filter


MIB = 1024 * 1024
PREFIX = "$2a$08$"
ENCODED_PREFIX = PREFIX.encode("ascii")


@dataclass(frozen=True)
class ExpectedOutput:
    input_bytes: int
    output_bytes: int
    kept_lines: int
    removed_lines: int
    sha256: str


def make_mixed_lines(path: Path, size_mib: int) -> ExpectedOutput:
    """Write 64-byte rows with exact-prefix and near-match cases."""
    width = 64

    def row(start: bytes, ending: bytes) -> bytes:
        return start + b"x" * (width - len(start) - len(ending)) + ending

    first = row(b"plain:", b"\n")
    removed = row(ENCODED_PREFIX, b"\r\n")
    different_prefix = row(b"$2a$09$", b"\r\n")
    leading_space = row(b" " + ENCODED_PREFIX, b"\n")
    repeats = MIB // (4 * width)
    block = (first + removed + different_prefix + leading_space) * repeats
    kept_block = (first + different_prefix + leading_space) * repeats
    assert len(block) == MIB
    digest = hashlib.sha256()
    with path.open("wb") as stream:
        for _ in range(size_mib):
            stream.write(block)
            digest.update(kept_block)
    size = size_mib * MIB
    return ExpectedOutput(
        input_bytes=size,
        output_bytes=size * 3 // 4,
        kept_lines=size // width * 3 // 4,
        removed_lines=size // width // 4,
        sha256=digest.hexdigest(),
    )


def make_huge_line(path: Path, size_mib: int, *, matching: bool) -> ExpectedOutput:
    """Write one line much larger than the read chunk, without a final LF."""
    size = size_mib * MIB
    beginning = ENCODED_PREFIX if matching else b"keep:"
    block = b"x" * MIB
    digest = hashlib.sha256()
    with path.open("wb") as stream:
        stream.write(beginning)
        if not matching:
            digest.update(beginning)
        remaining = size - len(beginning)
        while remaining:
            part = block[: min(remaining, len(block))]
            stream.write(part)
            if not matching:
                digest.update(part)
            remaining -= len(part)
    return ExpectedOutput(
        input_bytes=size,
        output_bytes=0 if matching else size,
        kept_lines=0 if matching else 1,
        removed_lines=1 if matching else 0,
        sha256=digest.hexdigest(),
    )


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(MIB):
            digest.update(block)
    return digest.hexdigest()


def run_case(name: str, path: Path, expected: ExpectedOutput) -> dict:
    last_processed = 0
    progress_updates = 0

    def progress(update):
        nonlocal last_processed, progress_updates
        assert update.total_bytes == expected.input_bytes
        assert last_processed <= update.processed_bytes <= expected.input_bytes
        last_processed = update.processed_bytes
        progress_updates += 1

    gc.collect()
    tracemalloc.start()
    started = time.perf_counter()
    try:
        result = wordlist_filter.filter_wordlist(path, PREFIX, threading.Event(), progress)
        elapsed = time.perf_counter() - started
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert not result.cancelled, result
    assert result.path.resolve() == path.resolve(), result
    assert result.processed_bytes == expected.input_bytes, result
    assert result.total_bytes == expected.input_bytes, result
    assert result.kept_lines == expected.kept_lines, result
    assert result.removed_lines == expected.removed_lines, result
    assert path.stat().st_size == expected.output_bytes
    assert file_digest(path) == expected.sha256, f"Incorrect output for {name}"
    assert last_processed == expected.input_bytes
    assert list(path.parent.iterdir()) == [path], "Unexpected leftover temporary output"

    report = {
        "case": name,
        "input_mib": round(expected.input_bytes / MIB, 3),
        "output_mib": round(expected.output_bytes / MIB, 3),
        "kept_lines": result.kept_lines,
        "removed_lines": result.removed_lines,
        "seconds": round(elapsed, 4),
        "input_mib_per_second": round(expected.input_bytes / MIB / elapsed, 2),
        "peak_python_mib": round(peak_bytes / MIB, 3),
        "progress_updates": progress_updates,
        "sha256_verified": True,
    }
    print(json.dumps(report), flush=True)
    return report


def positive_integer(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Use a positive number of MiB.")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--small-mib", type=positive_integer, default=8)
    parser.add_argument("--large-mib", type=positive_integer, default=128)
    parser.add_argument("--huge-line-mib", type=positive_integer, default=32)
    parser.add_argument("--chunk-mib", type=positive_integer, default=4)
    args = parser.parse_args()
    if args.large_mib <= args.small_mib:
        parser.error("--large-mib must exceed --small-mib")
    if args.huge_line_mib <= args.chunk_mib:
        parser.error("--huge-line-mib must exceed --chunk-mib")

    previous_chunk_size = wordlist_filter.CHUNK_SIZE
    wordlist_filter.CHUNK_SIZE = args.chunk_mib * MIB
    reports = []
    try:
        with tempfile.TemporaryDirectory(prefix="wordbender-filter-benchmark-") as temporary:
            path = Path(temporary) / "synthetic-wordlist.txt"
            for name, size in (("mixed-small", args.small_mib), ("mixed-large", args.large_mib)):
                expected = make_mixed_lines(path, size)
                reports.append(run_case(name, path, expected))
            for matching in (False, True):
                expected = make_huge_line(path, args.huge_line_mib, matching=matching)
                name = "single-line-removed" if matching else "single-line-retained"
                reports.append(run_case(name, path, expected))
    finally:
        wordlist_filter.CHUNK_SIZE = previous_chunk_size

    print(json.dumps({
        "chunk_mib": args.chunk_mib,
        "peak_python_growth_large_minus_small_mib": round(
            reports[1]["peak_python_mib"] - reports[0]["peak_python_mib"], 3
        ),
        "largest_input_mib": max(report["input_mib"] for report in reports),
        "memory_scope": "Python tracemalloc allocations; excludes OS cache and untraced native allocations",
        "scope": "Synthetic bounded benchmark; no claim of hundreds-of-GB validation",
    }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
