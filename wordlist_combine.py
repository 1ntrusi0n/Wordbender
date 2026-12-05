"""Combine wordlists with disk-backed ordering and atomic output publication."""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterable


READ_SIZE = 1024 * 1024
PROGRESS_INTERVAL = 0.1


class CombineError(Exception):
    """The combination could not be completed safely."""


@dataclass(frozen=True)
class CombineProgress:
    phase: str
    processed_bytes: int
    total_bytes: int
    read_lines: int
    written_lines: int
    duplicates: int
    total_lines: int = 0


@dataclass(frozen=True)
class CombineResult:
    path: Path | None
    read_lines: int
    written_lines: int
    duplicates: int
    cancelled: bool


@dataclass(frozen=True)
class _Source:
    path: Path
    signature: tuple[int, ...]
    size: int


class _Cancelled(Exception):
    pass


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _sources(paths: Iterable[str | os.PathLike[str]]) -> list[_Source]:
    if isinstance(paths, (str, bytes, os.PathLike)):
        raise CombineError("Select at least two distinct input files.")
    result = []
    identities = set()
    for supplied in paths:
        path = Path(supplied).expanduser().absolute()
        try:
            info = path.stat()
        except OSError as error:
            raise CombineError(f"Cannot access input '{path}': {error}") from error
        if not stat.S_ISREG(info.st_mode):
            raise CombineError(f"Input is not a regular file: {path}")
        identity = (info.st_dev, info.st_ino)
        if identity in identities:
            continue
        identities.add(identity)
        result.append(_Source(path, _signature(info), info.st_size))
    if len(result) < 2:
        raise CombineError("Select at least two distinct input files.")
    return result


def _destination_signature(path: Path):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    target = path.stat()
    if not stat.S_ISREG(target.st_mode):
        raise CombineError(f"Output is not a regular file: {path}")
    if _signature(entry) != _signature(path.lstat()):
        raise CombineError(f"Output changed while it was being checked: {path}")
    return _signature(entry), _signature(target)


def _verify_source(source: _Source):
    try:
        current = source.path.stat()
    except OSError as error:
        raise CombineError(f"Input became unavailable while combining: {source.path}") from error
    if _signature(current) != source.signature:
        raise CombineError(f"Input changed while combining: {source.path}")


def _open_source(path: Path) -> BinaryIO:
    # A source replaced by a FIFO must not block before its descriptor is checked.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _input_start(handle: BinaryIO, path: Path) -> int:
    prefix = handle.read(4)
    if prefix.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff", b"\xff\xfe", b"\xfe\xff")):
        raise CombineError(f"UTF-16 and UTF-32 inputs are not supported: {path}. Save this file as UTF-8 first.")
    start = 3 if prefix.startswith(b"\xef\xbb\xbf") else 0
    handle.seek(start)
    return start


def _entries(handle, check_cancel, consume):
    # Bound each read for cancellation even when a single entry is very long.
    # A complete entry is needed for exact uniqueness and casefold ordering.
    pieces = []
    while True:
        check_cancel()
        raw = handle.readline(READ_SIZE)
        if not raw:
            if pieces:
                yield b"".join(pieces)
            return
        consume(len(raw))
        if raw.endswith(b"\n"):
            if pieces:
                pieces.append(raw)
                raw = b"".join(pieces)
                pieces.clear()
            entry = raw[:-1]
            yield entry[:-1] if entry.endswith(b"\r") else entry
        else:
            pieces.append(raw)


def combine_wordlists(
    source_paths: Iterable[str | os.PathLike[str]],
    destination: str | os.PathLike[str],
    *,
    unique: bool = True,
    sort: bool = True,
    cancel: threading.Event,
    progress: Callable[[CombineProgress], None],
    overwrite: bool = False,
) -> CombineResult:
    """Merge entries without changing sources; publish only a complete output.

    Unique compares exact bytes. Sorted uses Unicode casefolding and stable
    first-seen order for equal keys. Whitespace and invalid UTF-8 bytes survive.
    Canceled results have path=None; their written count is staged work only.
    Existing output requires overwrite=True and must remain unchanged meanwhile.
    """
    read_lines = written_lines = duplicates = processed_bytes = total_bytes = total_lines = 0
    last_progress = 0.0
    last_phase = None
    sqlite_cancelled = False
    temporary_output = temporary_database = None
    output = database = None

    def result(path, cancelled):
        return CombineResult(path, read_lines, written_lines, duplicates, cancelled)

    def check_cancel():
        if cancel.is_set():
            raise _Cancelled

    def emit(phase, *, force=False):
        nonlocal last_progress, last_phase
        now = time.monotonic()
        if force or phase != last_phase or now - last_progress >= PROGRESS_INTERVAL:
            progress(CombineProgress(phase, processed_bytes, total_bytes, read_lines,
                                     written_lines, duplicates, total_lines))
            last_progress = now
            last_phase = phase

    def consume(size):
        nonlocal processed_bytes
        processed_bytes += size
        emit("reading")
        check_cancel()

    def sqlite_progress():
        nonlocal sqlite_cancelled
        if cancel.is_set():
            sqlite_cancelled = True
            return 1
        return 0

    try:
        check_cancel()
        sources = _sources(source_paths)
        target = Path(destination).expanduser().absolute()
        if not target.parent.is_dir():
            raise CombineError(f"Output folder does not exist: {target.parent}")
        original_destination = _destination_signature(target)
        if original_destination is not None:
            if any(os.path.samefile(source.path, target) for source in sources):
                raise CombineError("The output must not replace an input file.")
            if not overwrite:
                raise CombineError(f"Output already exists: {target}")
        total_bytes = sum(source.size for source in sources)
        emit("reading", force=True)
        check_cancel()

        descriptor, name = tempfile.mkstemp(prefix=".wordbender-combine-", suffix=".tmp", dir=target.parent)
        temporary_output = Path(name)
        try:
            output = os.fdopen(descriptor, "wb")
        except BaseException:
            os.close(descriptor)
            raise

        if unique or sort:
            descriptor, name = tempfile.mkstemp(prefix=".wordbender-combine-", suffix=".sqlite3", dir=target.parent)
            temporary_database = Path(name)
            os.close(descriptor)
            database = sqlite3.connect(str(temporary_database))
            database.set_progress_handler(sqlite_progress, 1000)
            database.execute("PRAGMA journal_mode=OFF")
            database.execute("PRAGMA synchronous=OFF")
            database.execute("PRAGMA temp_store=FILE")
            database.execute("PRAGMA cache_size=-4096")
            database.execute("PRAGMA mmap_size=0")
            database.execute("CREATE TABLE entries (ordinal INTEGER PRIMARY KEY, value BLOB NOT NULL, sort_key BLOB)")
            if unique:
                database.execute("CREATE UNIQUE INDEX entries_unique ON entries(value)")
            if sort:
                # Maintaining this index bounds memory and keeps sort work on the
                # destination volume, rather than an OS temporary volume.
                database.execute("CREATE INDEX entries_order ON entries(sort_key, ordinal)")

        insert_sql = ("INSERT OR IGNORE" if unique else "INSERT") + " INTO entries(ordinal, value, sort_key) VALUES (?, ?, ?)"
        for source in sources:
            check_cancel()
            with _open_source(source.path) as handle:
                opened = _signature(os.fstat(handle.fileno()))
                # Windows path and descriptor APIs can use different ctime
                # meanings. Compare ctime only within the same API.
                if opened[:-1] != source.signature[:-1]:
                    raise CombineError(f"Input changed before combining: {source.path}")
                _verify_source(source)
                processed_bytes += _input_start(handle, source.path)
                for entry in _entries(handle, check_cancel, consume):
                    check_cancel()
                    ordinal = read_lines
                    read_lines += 1
                    if database is None:
                        output.write(entry)
                        output.write(b"\n")
                        written_lines += 1
                    else:
                        key = (entry.decode("utf-8", "surrogateescape").casefold().encode("utf-8", "surrogatepass")
                               if sort else None)
                        cursor = database.execute(insert_sql, (ordinal, entry, key))
                        if cursor.rowcount == 0:
                            duplicates += 1
                        cursor.close()
                        if read_lines % 8192 == 0:
                            database.commit()
                if _signature(os.fstat(handle.fileno())) != opened:
                    raise CombineError(f"Input changed while combining: {source.path}")
            _verify_source(source)
            emit("reading", force=True)
            check_cancel()

        total_lines = read_lines - duplicates
        if database is not None:
            emit("ordering", force=True)
            check_cancel()
            database.commit()
            order = "sort_key, ordinal" if sort else "ordinal"
            cursor = database.execute(f"SELECT value FROM entries ORDER BY {order}")
            try:
                emit("writing", force=True)
                check_cancel()
                for (entry,) in cursor:
                    check_cancel()
                    output.write(entry)
                    output.write(b"\n")
                    written_lines += 1
                    emit("writing")
            finally:
                cursor.close()
            database.close()
            database = None

        emit("writing", force=True)
        check_cancel()
        output.flush()
        os.fsync(output.fileno())
        output.close()
        output = None
        for source in sources:
            check_cancel()
            _verify_source(source)
        check_cancel()
        if _destination_signature(target) != original_destination:
            raise CombineError(f"Output changed while combining; it was left untouched: {target}")
        if original_destination is not None:
            os.replace(temporary_output, target)
        elif os.name == "nt":
            # Windows rename refuses an existing path, including racing writers.
            os.rename(temporary_output, target)
        else:
            os.link(temporary_output, target)
        return result(target, False)
    except _Cancelled:
        return result(None, True)
    except Exception as error:
        if sqlite_cancelled:
            return result(None, True)
        if isinstance(error, CombineError):
            raise
        raise CombineError(f"Could not combine wordlists: {error}") from error
    finally:
        if database is not None:
            database.close()
        if output is not None:
            try:
                output.close()
            except OSError:
                pass
        temporary_paths = [temporary_output, temporary_database]
        if temporary_database is not None:
            temporary_paths.extend(Path(str(temporary_database) + suffix) for suffix in ("-journal", "-wal", "-shm"))
        cleanup_errors = []
        for path in temporary_paths:
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError as error:
                    cleanup_errors.append(f"{path}: {error}")
        if cleanup_errors:
            raise CombineError("Could not remove temporary work: " + "; ".join(cleanup_errors))
