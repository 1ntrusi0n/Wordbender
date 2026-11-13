"""Search and remove matching lines from large wordlists with bounded memory.

Work is written to a unique file beside the source. The source is replaced
only after a successful, uncancelled scan and a check for concurrent changes.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable


CHUNK_SIZE = 4 * 1024 * 1024
PROCESS_BLOCK_SIZE = 256 * 1024
SHORT_LINE_BLOCK_SIZE = 64 * 1024
PROGRESS_INTERVAL = 0.1
MAX_PREFIX_LENGTH = 4096
MAX_LINE_LENGTH = 1_000_000
SAMPLE_LIMIT = 20
SAMPLE_CHARACTERS = 256
SAMPLE_BYTES = 4 * (SAMPLE_CHARACTERS + 1)
HASH_TYPES = ("hex32", "hex40", "hex64", "hex128", "bcrypt")
UTF8_BOM = b"\xef\xbb\xbf"
_SURROGATE_DISPLAY = dict.fromkeys(range(0xDC80, 0xDD00), 0xFFFD)


@dataclass(frozen=True)
class FilterRule:
    mode: str = "prefix"
    prefix: str = ""
    length: int = 32
    hash_types: tuple[str, ...] = HASH_TYPES


@dataclass(frozen=True)
class MatchSample:
    line_number: int
    text: str
    truncated: bool


@dataclass(frozen=True)
class SearchResult:
    path: Path
    processed_bytes: int
    total_bytes: int
    matched_lines: int
    kept_lines: int
    cancelled: bool
    samples: tuple[MatchSample, ...]


@dataclass(frozen=True)
class FilterProgress:
    processed_bytes: int
    total_bytes: int
    kept_lines: int
    removed_lines: int


@dataclass(frozen=True)
class FilterResult:
    path: Path
    processed_bytes: int
    total_bytes: int
    kept_lines: int
    removed_lines: int
    cancelled: bool


class FilterError(Exception):
    def __init__(self, message: str, temp_path: Path | None = None) -> None:
        super().__init__(message)
        self.temp_path = temp_path


def validate_prefix(prefix: str) -> bytes:
    """Validate literal text without trimming spaces or inspecting any file."""
    if not isinstance(prefix, str) or not prefix:
        raise ValueError("Enter the literal text that unwanted lines start with.")
    if len(prefix) > MAX_PREFIX_LENGTH:
        raise ValueError(f"The starting text must contain at most {MAX_PREFIX_LENGTH:,} characters.")
    if any(character in prefix for character in ("\r", "\n", "\0")):
        raise ValueError("The starting text cannot contain line breaks or NUL characters.")
    try:
        return prefix.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("The starting text must contain valid Unicode characters.") from error


def validate_rule(rule: FilterRule) -> None:
    """Check only the fields used by the selected rule; never scan a file."""
    if not isinstance(rule, FilterRule):
        raise ValueError("Choose a wordlist matching rule.")
    if rule.mode == "prefix":
        validate_prefix(rule.prefix)
    elif rule.mode == "length":
        if isinstance(rule.length, bool) or not isinstance(rule.length, int) or not 0 <= rule.length <= MAX_LINE_LENGTH:
            raise ValueError(f"Line length must be a whole number from 0 to {MAX_LINE_LENGTH:,}.")
    elif rule.mode == "hash":
        if not isinstance(rule.hash_types, (tuple, list)) or not rule.hash_types:
            raise ValueError("Select at least one hash candidate format.")
        if any(value not in HASH_TYPES for value in rule.hash_types):
            raise ValueError("Choose supported hexadecimal or bcrypt candidate formats.")
    else:
        raise ValueError("Choose starting text, exact line length, or hash candidate formats.")


class _SampledEngine:
    def __init__(self, output: BinaryIO | None, collect_samples: bool = False) -> None:
        self.output = output
        self.write = output.write if output is not None else lambda data: None
        self.collect_samples = collect_samples
        self.samples: list[MatchSample] = []
        self.kept_lines = 0
        self.removed_lines = 0

    def _want_sample(self) -> bool:
        return self.collect_samples and len(self.samples) < SAMPLE_LIMIT

    def _byte_sample(self, data: bytes, content_size: int, line_number: int) -> None:
        head = data[: min(content_size, SAMPLE_BYTES)]
        text = head.decode("utf-8", errors="surrogateescape")
        truncated = content_size > len(head) or len(text) > SAMPLE_CHARACTERS
        self.samples.append(MatchSample(
            line_number, text[:SAMPLE_CHARACTERS].translate(_SURROGATE_DISPLAY), truncated
        ))

    def _batch_samples(self, data, pattern) -> None:
        if not self._want_sample():
            return
        binary = isinstance(data, bytes)
        newline, carriage_return = (b"\n", b"\r") if binary else ("\n", "\r")
        line_number = self.kept_lines + self.removed_lines + 1
        previous = 0
        for match in pattern.finditer(data):
            start, end = match.span()
            line_number += data.count(newline, previous, start)
            previous = start
            end -= 1  # The regex includes the LF terminator.
            if end > start and data[end - 1 : end] == carriage_return:
                end -= 1
            if binary:
                self._byte_sample(data[start : min(end, start + SAMPLE_BYTES)], end - start, line_number)
            else:
                self.samples.append(MatchSample(
                    line_number,
                    data[start : min(end, start + SAMPLE_CHARACTERS)].translate(_SURROGATE_DISPLAY),
                    end - start > SAMPLE_CHARACTERS,
                ))
            if not self._want_sample():
                break


class _ChunkFilter(_SampledEngine):
    """Batch normal lines in C; stream long lines once their prefix is known."""

    def __init__(self, output: BinaryIO | None, prefix: bytes, collect_samples: bool = False) -> None:
        super().__init__(output, collect_samples)
        self.prefix = prefix
        self.pattern = re.compile(b"(?m)^" + re.escape(prefix) + b"[^\n]*\n")
        self.pending = b""  # Only an undecided prefix, never a whole long line.
        self.removing: bool | None = None
        self.sample_head = b""
        self.sample_size = 0
        self.sample_ending = b""

    def _extend_sample(self, data: bytes) -> None:
        if self._want_sample():
            remaining = SAMPLE_BYTES - len(self.sample_head)
            if remaining:
                self.sample_head += data[:remaining]
            self.sample_size += len(data)
            self.sample_ending = (self.sample_ending + data[-2:])[-2:]

    def _finish_sample(self, terminated: bool) -> None:
        if self._want_sample():
            size = self.sample_size
            if terminated:
                size -= 1 + (self.sample_ending == b"\r\n")
            self._byte_sample(self.sample_head, size, self.kept_lines + self.removed_lines + 1)
        self.sample_head = b""
        self.sample_size = 0
        self.sample_ending = b""

    def feed(self, data: bytes) -> None:
        if self.pending:
            data = self.pending + data
            self.pending = b""

        if self.removing is not None:
            end = data.find(b"\n")
            if end < 0:
                if not self.removing:
                    self.write(data)
                else:
                    self._extend_sample(data)
                return
            if self.removing:
                self._extend_sample(data[: end + 1])
                self._finish_sample(terminated=True)
                self.removed_lines += 1
            else:
                self.write(data[: end + 1])
                self.kept_lines += 1
            self.removing = None
            data = data[end + 1 :]

        last_newline = data.rfind(b"\n")
        if last_newline >= 0:
            complete = data if last_newline == len(data) - 1 else data[: last_newline + 1]
            self._batch_samples(complete, self.pattern)
            filtered, removed = self.pattern.subn(b"", complete)
            self.write(filtered)
            self.removed_lines += removed
            self.kept_lines += complete.count(b"\n") - removed
            data = data[last_newline + 1 :]

        if not data:
            return
        if data.startswith(self.prefix):
            self.removing = True
            self._extend_sample(data)
        elif self.prefix.startswith(data):
            self.pending = data
        else:
            self.removing = False
            self.write(data)

    def finish(self) -> None:
        if self.pending:
            self.write(self.pending)
            self.pending = b""
            self.kept_lines += 1
        elif self.removing is True:
            self._finish_sample(terminated=False)
            self.removed_lines += 1
        elif self.removing is False:
            self.kept_lines += 1
        self.removing = None


class _WholeLineFilter(_SampledEngine):
    """Bound candidate lines; batch exact-length and hash matches in C."""

    def __init__(self, output: BinaryIO | None, rule: FilterRule, collect_samples: bool = False) -> None:
        super().__init__(output, collect_samples)
        self.rule = rule
        self.pending = bytearray()
        self.keeping = False
        if rule.mode == "length":
            # CR is excluded only when immediately before an LF. A lone CR
            # at EOF is content, and an extra CR before CRLF is content too.
            self.pattern = re.compile(
                rf"(?m)^(?:[^\n]{{{rule.length}}}\r\n|[^\n]{{{rule.length}}}(?<!\r)\n)"
            )
            self.final_pattern = None
            self.max_candidate_bytes = 4 * rule.length + 1
        else:
            expressions = []
            maximum = 0
            for key in dict.fromkeys(rule.hash_types):
                if key == "bcrypt":
                    expressions.append(rb"\$2[abxy]\$(?:0[4-9]|[12][0-9]|3[01])\$[./A-Za-z0-9]{53}")
                    maximum = max(maximum, 60)
                else:
                    length = int(key[3:])
                    expressions.append(rb"[0-9A-Fa-f]{" + str(length).encode("ascii") + b"}")
                    maximum = max(maximum, length)
            body = b"(?:" + b"|".join(expressions) + b")"
            self.pattern = re.compile(b"(?m)^" + body + b"\r?\n")
            self.final_pattern = re.compile(body)
            self.max_candidate_bytes = maximum + 1

    def _complete(self, data: bytes) -> None:
        if self.rule.mode == "length":
            text = data.decode("utf-8", errors="surrogateescape")
            self._batch_samples(text, self.pattern)
            filtered, removed = self.pattern.subn("", text)
            if self.output is not None:
                self.write(filtered.encode("utf-8", errors="surrogateescape"))
        else:
            self._batch_samples(data, self.pattern)
            filtered, removed = self.pattern.subn(b"", data)
            self.write(filtered)
        self.removed_lines += removed
        self.kept_lines += data.count(b"\n") - removed

    def feed(self, data: bytes) -> None:
        if self.keeping:
            end = data.find(b"\n")
            if end < 0:
                self.write(data)
                return
            self.write(data[: end + 1])
            self.kept_lines += 1
            self.keeping = False
            data = data[end + 1 :]

        if self.pending:
            end = data.find(b"\n")
            if end < 0:
                if len(self.pending) + len(data) <= self.max_candidate_bytes:
                    self.pending.extend(data)
                else:
                    self.write(self.pending)
                    self.write(data)
                    self.pending.clear()
                    self.keeping = True
                return
            if len(self.pending) + end > self.max_candidate_bytes:
                self.write(self.pending)
                self.write(data[: end + 1])
                self.kept_lines += 1
            else:
                self.pending.extend(data[: end + 1])
                self._complete(bytes(self.pending))
            self.pending.clear()
            data = data[end + 1 :]

        last_newline = data.rfind(b"\n")
        if last_newline >= 0:
            complete = data if last_newline == len(data) - 1 else data[: last_newline + 1]
            self._complete(complete)
            data = data[last_newline + 1 :]
        if len(data) > self.max_candidate_bytes:
            self.write(data)
            self.keeping = True
        else:
            self.pending.extend(data)

    def finish(self) -> None:
        if self.keeping:
            self.kept_lines += 1
        elif self.pending:
            data = bytes(self.pending)
            if self.rule.mode == "length":
                matched = len(data.decode("utf-8", errors="surrogateescape")) == self.rule.length
            else:
                matched = self.final_pattern.fullmatch(data) is not None
            if matched:
                if self._want_sample():
                    self._byte_sample(data, len(data), self.kept_lines + self.removed_lines + 1)
                self.removed_lines += 1
            else:
                self.write(data)
                self.kept_lines += 1
        self.pending.clear()
        self.keeping = False


def _signature(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _regular_source(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise FilterError("Choose the original wordlist file; symbolic links are not supported.")
    if not stat.S_ISREG(info.st_mode):
        raise FilterError("Choose a regular wordlist file.")
    return info


def _assert_unchanged(path: Path, original: os.stat_result) -> None:
    current = _regular_source(path)
    if _signature(current) != _signature(original):
        raise FilterError(
            "The wordlist changed while scanning. It was not replaced. "
            "Close other programs editing it and try again."
        )


def _remove_temp(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        # Copying a read-only source's permissions can make Windows refuse
        # cleanup after a failed replacement. Only change our own temp file.
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        path.unlink(missing_ok=True)


def filter_wordlist(
    path: Path,
    prefix: str,
    cancel: threading.Event,
    progress: Callable[[FilterProgress], None],
) -> FilterResult:
    """Compatibility wrapper for the original literal-prefix filter API."""
    return filter_matching(path, FilterRule(prefix=prefix), cancel, progress)


def filter_matching(
    path: Path,
    rule: FilterRule,
    cancel: threading.Event,
    progress: Callable[[FilterProgress], None],
) -> FilterResult:
    """Remove matched lines and atomically replace the source on success."""
    return _run_wordlist(path, rule, cancel, progress, remove=True)


def search_wordlist(
    path: Path,
    rule: FilterRule,
    cancel: threading.Event,
    progress: Callable[[FilterProgress], None],
) -> SearchResult:
    """Count matches and preview the first 20 without changing any files.

    In progress updates, ``removed_lines`` counts matched candidates. Samples
    are capped at 256 characters; invalid UTF-8 bytes display as replacement
    characters. Exact-length rules count those bytes individually.
    """
    return _run_wordlist(path, rule, cancel, progress, remove=False)


def _run_wordlist(
    path: Path,
    rule: FilterRule,
    cancel: threading.Event,
    progress: Callable[[FilterProgress], None],
    *,
    remove: bool,
) -> FilterResult | SearchResult:
    """Share source verification and bounded scanning for search and removal.

    Retained bytes are never normalized. UTF-8 BOMs remain in the
    file and do not count as part of its first entry. UTF-16/32 BOMs are rejected.
    Cancellation and errors leave the source untouched and remove the temp file.
    """
    validate_rule(rule)
    # Do not resolve symlinks before checking the actual selected file.
    source_path = Path(os.path.abspath(os.path.expanduser(os.fspath(path))))
    temporary: Path | None = None
    failure: Exception | None = None
    result: FilterResult | SearchResult | None = None
    try:
        original = _regular_source(source_path)
        total = original.st_size
        processed = 0
        progress(FilterProgress(0, total, 0, 0))
        if cancel.is_set():
            if not remove:
                return SearchResult(source_path, 0, total, 0, 0, True, ())
            return FilterResult(source_path, 0, total, 0, 0, True)
        if remove:
            free_bytes = shutil.disk_usage(source_path.parent).free
            if free_bytes < total:
                raise FilterError(
                    f"Filtering needs up to {total:,} bytes of temporary space in this folder, "
                    f"but only {free_bytes:,} bytes are free. Free space or move the wordlist "
                    "to a drive with more room and try again."
                )

        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        source_fd = os.open(source_path, flags)
        with os.fdopen(source_fd, "rb", buffering=0) as source:
            opened = os.fstat(source.fileno())
            # Windows can report different ctime meanings through path and fd
            # APIs. Compare ctime only between snapshots from the same API.
            if _signature(opened)[:4] != _signature(original)[:4]:
                raise FilterError("The wordlist changed before scanning began. Try again.")
            _assert_unchanged(source_path, original)
            header = source.read(4)
            if header.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")):
                raise FilterError(
                    "UTF-16 and UTF-32 wordlists are not supported. Convert the file to UTF-8 first."
                )
            if remove:
                temp_fd, temp_name = tempfile.mkstemp(
                    prefix=f".{source_path.name[:80]}.filter-", suffix=".tmp", dir=source_path.parent
                )
                temporary = Path(temp_name)
                output_context = os.fdopen(temp_fd, "wb", buffering=1024 * 1024)
            else:
                output_context = nullcontext(None)
            with output_context as output:
                if rule.mode == "prefix":
                    engine = _ChunkFilter(output, validate_prefix(rule.prefix), collect_samples=not remove)
                else:
                    engine = _WholeLineFilter(output, rule, collect_samples=not remove)
                block_size = PROCESS_BLOCK_SIZE
                if rule.mode == "length" and rule.length <= 3:
                    # Dense empty/short lines can yield a match per byte and
                    # otherwise monopolize the GIL during regex substitution.
                    block_size = min(block_size, SHORT_LINE_BLOCK_SIZE)
                processed = len(header)
                if header.startswith(UTF8_BOM):
                    if output is not None:
                        output.write(UTF8_BOM)
                    engine.feed(header[len(UTF8_BOM) :])
                else:
                    engine.feed(header)
                last_progress = time.monotonic()
                if processed:
                    progress(FilterProgress(processed, total, engine.kept_lines, engine.removed_lines))
                while not cancel.is_set():
                    chunk = source.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    # Regex substitution holds Python's GIL. Small processing
                    # blocks keep Qt and cancellation responsive even when a
                    # large I/O chunk contains millions of very short lines.
                    for offset in range(0, len(chunk), block_size):
                        if cancel.is_set():
                            break
                        block = chunk if len(chunk) <= block_size else chunk[offset : offset + block_size]
                        engine.feed(block)
                        processed += len(block)
                        now = time.monotonic()
                        if now - last_progress >= PROGRESS_INTERVAL:
                            progress(FilterProgress(processed, total, engine.kept_lines, engine.removed_lines))
                            last_progress = now
                if not cancel.is_set():
                    engine.finish()
                    if _signature(os.fstat(source.fileno())) != _signature(opened):
                        raise FilterError("The wordlist changed while scanning. It was not replaced.")
                    _assert_unchanged(source_path, original)
                    progress(FilterProgress(processed, total, engine.kept_lines, engine.removed_lines))
                    if remove and not cancel.is_set() and engine.removed_lines:
                        output.flush()
                        temporary.chmod(stat.S_IMODE(original.st_mode))
                        os.fsync(output.fileno())

        # All source and destination handles are closed before replacement.
        cancelled = cancel.is_set()
        if not cancelled:
            _assert_unchanged(source_path, original)
            if remove and engine.removed_lines:
                if cancel.is_set():
                    cancelled = True
                else:
                    os.replace(temporary, source_path)
                    temporary = None
        if remove:
            result = FilterResult(
                source_path, processed, total, engine.kept_lines, engine.removed_lines, cancelled
            )
        else:
            result = SearchResult(
                source_path, processed, total, engine.removed_lines, engine.kept_lines,
                cancelled, tuple(engine.samples),
            )
    except Exception as error:
        failure = error
    finally:
        if temporary is not None:
            try:
                _remove_temp(temporary)
            except Exception as cleanup_error:
                detail = f" {failure}" if failure is not None else ""
                failure = FilterError(
                    f"The original wordlist was not replaced.{detail} "
                    f"Could not remove the temporary file: {cleanup_error}. "
                    f"You can remove it manually: {temporary}",
                    temp_path=temporary,
                )
    if failure is not None:
        if isinstance(failure, FilterError):
            raise failure
        raise FilterError(f"The original wordlist was not replaced: {failure}") from failure
    assert result is not None
    return result
