r"""Bounded, read-only benchmarks for length and hash searches.

Run each mode separately to keep commands short:
    .venv\Scripts\python.exe tests\benchmark_rules.py --mode length
    .venv\Scripts\python.exe tests\benchmark_rules.py --mode hash

Defaults compare synthetic inputs of 64 and 128 MiB, then scan
a 32 MiB unterminated line. All files live in an automatically removed temp
directory. Timings include tracemalloc overhead; memory excludes OS caching
and untraced native allocations. This is not a hundreds-of-GB validation.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import wordlist_filter as backend


MIB = 1024 * 1024


def digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(MIB):
            digest.update(block)
    return digest.hexdigest()


def make_mixed(path: Path, requested_mib: int) -> tuple[int, int, str]:
    # Both selected rule modes match exactly two of these five entries.
    # The non-ASCII row has 32 code points despite its 64 UTF-8 bytes.
    pattern = (
        hashlib.sha256(b"password").hexdigest().encode("ascii") + b"\n"
        + b"G" * 64 + b"\n"
        + ("é" * 32).encode("utf-8") + b"\n"
        + hashlib.md5(b"password").hexdigest().encode("ascii") + b"\n"
        + b"x" * 27 + b"\n"
    )
    assert len(pattern) == 256
    patterns_per_block = max(1, MIB // len(pattern))
    block = pattern * patterns_per_block
    blocks = (requested_mib * MIB + len(block) - 1) // len(block)
    digest = hashlib.sha256()
    with path.open("wb") as stream:
        for _ in range(blocks):
            stream.write(block)
            digest.update(block)
    matched = blocks * patterns_per_block * 2
    return matched, blocks * patterns_per_block * 3, digest.hexdigest()


def make_huge_line(path: Path, size_mib: int) -> str:
    block = b"x" * MIB
    digest = hashlib.sha256()
    with path.open("wb") as stream:
        for _ in range(size_mib):
            stream.write(block)
            digest.update(block)
    return digest.hexdigest()


def measure(path: Path, rule, name: str, matched: int, kept: int, expected_hash: str) -> dict:
    original = path.stat()
    last_processed = 0
    updates = 0

    def progress(update):
        nonlocal last_processed, updates
        assert last_processed <= update.processed_bytes <= original.st_size
        assert update.total_bytes == original.st_size
        last_processed = update.processed_bytes
        updates += 1

    gc.collect()
    tracemalloc.start()
    start = time.perf_counter()
    try:
        result = backend.search_wordlist(path, rule, threading.Event(), progress)
        elapsed = time.perf_counter() - start
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert not result.cancelled
    assert result.matched_lines == matched, result
    assert result.kept_lines == kept, result
    assert result.processed_bytes == result.total_bytes == original.st_size
    assert last_processed == original.st_size
    assert len(result.samples) == min(20, matched)
    assert all(len(sample.text) <= 256 for sample in result.samples)
    current = path.stat()
    assert (current.st_ino, current.st_size, current.st_mtime_ns) == (original.st_ino, original.st_size, original.st_mtime_ns)
    assert digest_file(path) == expected_hash
    assert list(path.parent.iterdir()) == [path]
    report = {
        "case": name,
        "mode": rule.mode,
        "input_mib": round(original.st_size / MIB, 3),
        "matched_lines": result.matched_lines,
        "kept_lines": result.kept_lines,
        "seconds": round(elapsed, 4),
        "input_mib_per_second": round(original.st_size / MIB / elapsed, 2),
        "peak_python_mib": round(peak / MIB, 3),
        "progress_updates": updates,
        "unchanged_sha256_verified": True,
    }
    print(json.dumps(report), flush=True)
    return report


def positive_integer(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Use a positive integer.")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("length", "hash"), required=True)
    parser.add_argument("--small-mib", type=positive_integer, default=64)
    parser.add_argument("--large-mib", type=positive_integer, default=128)
    parser.add_argument("--huge-line-mib", type=positive_integer, default=32)
    args = parser.parse_args()
    if args.large_mib <= args.small_mib:
        parser.error("Large input must exceed small input.")
    rule = backend.FilterRule(mode=args.mode, length=64)
    reports = []
    with tempfile.TemporaryDirectory(prefix="wordbender-rule-benchmark-") as temporary:
        path = Path(temporary) / "synthetic-wordlist.txt"
        for name, size in (("mixed-small", args.small_mib), ("mixed-large", args.large_mib)):
            matched, kept, digest = make_mixed(path, size)
            reports.append(measure(path, rule, name, matched, kept, digest))
        digest = make_huge_line(path, args.huge_line_mib)
        reports.append(measure(path, rule, "single-huge-line", 0, 1, digest))
    print(json.dumps({
        "mode": args.mode,
        "io_chunk_mib": backend.CHUNK_SIZE / MIB,
        "processing_block_kib": backend.PROCESS_BLOCK_SIZE / 1024,
        "peak_python_growth_large_minus_small_mib": round(reports[1]["peak_python_mib"] - reports[0]["peak_python_mib"], 3),
        "scope": "Synthetic bounded search benchmark; no claim of hundreds-of-GB validation",
    }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
