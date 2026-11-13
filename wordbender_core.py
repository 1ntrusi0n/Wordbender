"""Validated, streaming generation for the Wordbender desktop interface.

The original command-line module remains the source of the character pools,
substitution rules, and exact UTF-8 estimates. No Qt dependency is needed here.
"""

from __future__ import annotations

import itertools
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from math import prod
from pathlib import Path
from typing import Callable, Iterator

from generate_Words import (
    ASCII_GROUPS,
    MENU,
    build_substitution_pools,
    filename_part,
    international_characters,
    unique_characters,
)


DEFAULT_MAX_BYTES = 1024**4  # Bound accidental estimates to one TiB.
MAX_TEXT_LENGTH = 128
PREVIEW_LINES = 8
PROGRESS_INTERVAL = 0.1
MAX_SEEDS = 1000
MAX_SUFFIX_CHOICES = 10_000
MAX_OPTIONAL_LIMIT = 2**63 - 1


@dataclass(frozen=True)
class GenerationSettings:
    mode: str = "combinations"
    groups: tuple[str, ...] = ("2",)
    length: int = 3
    prefix: str = ""
    suffix: str = ""
    word: str = ""
    include_case: bool = False
    include_accents: bool = False
    before_length: int = 0
    after_length: int = 0
    padding_groups: tuple[str, ...] = ("1", "2", "3", "4")
    words: tuple[str, ...] = ()
    append_numbers: bool = False
    number_start: int = 0
    number_end: int = 99
    append_years: bool = False
    year_start: int = field(default_factory=lambda: datetime.now().year - 6)
    year_end: int = field(default_factory=lambda: datetime.now().year)
    append_symbols: bool = False
    symbols: str = "!@#$?"
    min_length: int | None = None
    max_length: int | None = None
    max_results: int | None = None


@dataclass(frozen=True)
class GenerationSegment:
    """One seed's ordered product, with an optional prefix of its results."""

    seed: str
    pools: tuple[str, ...]
    suffixes: tuple[str, ...]
    available_count: int
    total: int
    size_bytes: int


@dataclass(frozen=True)
class GenerationPlan:
    settings: GenerationSettings
    total: int
    size_bytes: int
    samples: tuple[str, ...]
    stem: str
    characters: str = ""
    pools: tuple[str, ...] = ()
    segments: tuple[GenerationSegment, ...] = ()
    available_count: int = 0
    capped: bool = False


@dataclass(frozen=True)
class GenerationResult:
    path: Path | None
    written: int
    cancelled: bool


class GenerationError(Exception):
    """An output failure, with the retained file available to the interface."""

    def __init__(self, message: str, partial_path: Path | None = None) -> None:
        super().__init__(message)
        self.partial_path = partial_path


def _validate_text(value: str, label: str, *, required: bool = False) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    if required and not value:
        raise ValueError(f"Enter a word or text to substitute.")
    if len(value) > MAX_TEXT_LENGTH:
        raise ValueError(f"{label} must contain at most {MAX_TEXT_LENGTH} characters.")
    if value and not value.isprintable():
        raise ValueError(f"{label} cannot contain line breaks, tabs, or control characters.")


def _character_selection(
    groups: tuple[str, ...], label: str = "character"
) -> tuple[tuple[str, ...], str, str]:
    """Normalize a selection and preserve the original character group order."""
    if not isinstance(groups, (tuple, list)) or not groups:
        raise ValueError(f"Select at least one {label} group.")
    if any(key not in ("1", "2", "3", "4", "5") for key in groups):
        raise ValueError(f"Choose {label} groups 1 through 5.")
    ordered = tuple(sorted(set(groups), key=int))
    characters = unique_characters(
        "".join(
            international_characters() if key == "5" else ASCII_GROUPS[key]
            for key in ordered
        )
    )
    tag = "all" if len(ordered) == 5 else "_".join(MENU[key][1] for key in ordered)
    return ordered, characters, tag


def _lines(plan: GenerationPlan) -> Iterator[str]:
    if not plan.total:
        return
    if plan.settings.mode == "substitutions":
        if plan.segments:
            for segment in plan.segments:
                if not segment.total:
                    continue
                # Repeated padding positions can share a large Unicode pool.
                # Convert each distinct pool once, rather than once per position.
                choices_by_pool = {pool: tuple(pool) for pool in set(segment.pools)}
                dimensions = tuple(choices_by_pool[pool] for pool in segment.pools)
                if segment.suffixes != ("",):
                    dimensions += (segment.suffixes,)
                choices = itertools.product(*dimensions)
                if segment.total < segment.available_count:
                    choices = itertools.islice(choices, segment.total)
                for values in choices:
                    yield "".join(values)
        else:
            # Retain compatibility with plans constructed by existing callers.
            for choices in itertools.product(*plan.pools):
                yield "".join(choices)
    else:
        settings = plan.settings
        choices = itertools.product(plan.characters, repeat=settings.length)
        if plan.capped:
            choices = itertools.islice(choices, plan.total)
        for values in choices:
            yield settings.prefix + "".join(values) + settings.suffix


def _seed_words(settings: GenerationSettings) -> tuple[str, ...]:
    if not isinstance(settings.words, (tuple, list)):
        raise ValueError("Keywords must be supplied as separate lines of text.")
    if not settings.words:
        _validate_text(settings.word, "Word or text", required=True)
        return (settings.word,)
    seeds: dict[str, None] = {}
    for word in settings.words:
        _validate_text(word, "Each keyword")
        if word:
            seeds[word] = None
            if len(seeds) > MAX_SEEDS:
                raise ValueError(f"Enter at most {MAX_SEEDS:,} distinct keywords.")
    if not seeds:
        raise ValueError("Enter a word or text to substitute.")
    return tuple(seeds)


def _validate_range(start: int, end: int, label: str, low: int, high: int) -> None:
    if any(isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high
           for value in (start, end)):
        raise ValueError(f"{label} must be whole numbers from {low:,} to {high:,}.")
    if start > end:
        raise ValueError(f"The {label.lower()} start must not exceed its end.")


def _suffix_catalog(settings: GenerationSettings) -> tuple[str, ...]:
    """Build at most 10,000 distinct literal suffixes, in display order."""
    bases = {"": None}

    def add(target: dict[str, None], value: str) -> None:
        target[value] = None
        if len(target) > MAX_SUFFIX_CHOICES:
            raise ValueError(
                f"Choose smaller suffix ranges or fewer symbols: at most "
                f"{MAX_SUFFIX_CHOICES:,} distinct suffix choices are allowed, including no suffix."
            )

    if settings.append_numbers:
        _validate_range(settings.number_start, settings.number_end, "Number range", 0, 2**31 - 1)
        if settings.number_end - settings.number_start + 1 >= MAX_SUFFIX_CHOICES:
            raise ValueError(
                f"Choose a smaller number range: at most {MAX_SUFFIX_CHOICES - 1:,} "
                "numbers fit alongside the no-suffix choice."
            )
        for number in range(settings.number_start, settings.number_end + 1):
            add(bases, str(number))
    if settings.append_years:
        _validate_range(settings.year_start, settings.year_end, "Year range", 1, 9999)
        for year in range(settings.year_start, settings.year_end + 1):
            add(bases, f"{year:04d}")
    symbols = ""
    if settings.append_symbols:
        _validate_text(settings.symbols, "Suffix symbols")
        symbols = unique_characters(settings.symbols)
    suffixes: dict[str, None] = {}
    for base in bases:
        add(suffixes, base)
        for symbol in symbols:
            add(suffixes, base + symbol)
    return tuple(suffixes)


def _validate_optional_limits(settings: GenerationSettings) -> None:
    for label, value in (
        ("Minimum final length", settings.min_length),
        ("Maximum final length", settings.max_length),
        ("Maximum results", settings.max_results),
    ):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int)
            or not 1 <= value <= MAX_OPTIONAL_LIMIT
        ):
            raise ValueError(f"{label} must be a whole number from 1 to {MAX_OPTIONAL_LIMIT:,}, or off.")
    if settings.min_length is not None and settings.max_length is not None:
        if settings.min_length > settings.max_length:
            raise ValueError("Minimum final length must not exceed maximum final length.")


def _product_bytes(
    pools: tuple[str, ...], suffixes: tuple[str, ...], count: int,
    pool_byte_sums: dict[str, int], suffix_byte_prefix: tuple[int, ...],
) -> int:
    """UTF-8 bytes for the first ``count`` mixed-radix results, including LF.

    Each dimension repeats whole cycles of its choices, followed by complete
    choice blocks and at most one partial block. Summing their byte widths
    measures even a capped, enormous product without generating its lines.
    """
    total_bytes = count  # One LF per result.
    following_count = 1
    for dimension in (suffixes, *reversed(pools)):
        size = len(dimension)
        cycles, remainder = divmod(count, size * following_count)
        complete_choices, tail = divmod(remainder, following_count)
        if isinstance(dimension, str):
            if dimension not in pool_byte_sums:
                pool_byte_sums[dimension] = len(dimension.encode("utf-8"))
            width_sum = pool_byte_sums[dimension]
            prefix_width = len(dimension[:complete_choices].encode("utf-8"))
            tail_width = len(dimension[complete_choices].encode("utf-8")) if tail else 0
        else:
            width_sum = suffix_byte_prefix[-1]
            prefix_width = suffix_byte_prefix[complete_choices]
            tail_width = (suffix_byte_prefix[complete_choices + 1] - prefix_width) if tail else 0
        total_bytes += following_count * (cycles * width_sum + prefix_width) + tail * tail_width
        following_count *= size
    return total_bytes


def _substitution_plan(settings: GenerationSettings, limit: int) -> GenerationPlan:
    seeds = _seed_words(settings)
    if settings.words:
        settings = replace(settings, words=seeds)
    if any(not isinstance(value, bool) for value in (
        settings.include_case, settings.include_accents, settings.append_numbers,
        settings.append_years, settings.append_symbols,
    )):
        raise ValueError("Case, accent, and suffix options must be on or off.")
    for label, length in (
        ("Characters before the word", settings.before_length),
        ("Characters after the word", settings.after_length),
    ):
        if isinstance(length, bool) or not isinstance(length, int) or not 0 <= length <= MAX_TEXT_LENGTH:
            raise ValueError(f"{label} must be a whole number from 0 to {MAX_TEXT_LENGTH}.")
    suffixes = _suffix_catalog(settings)
    stem = (f"substitutions_{filename_part(seeds[0])}" if len(seeds) == 1
            else f"substitutions_{len(seeds)}_keywords")
    if settings.include_case:
        stem += "_case"
    if settings.include_accents:
        stem += "_accents"
    padding = ""
    if settings.before_length or settings.after_length:
        groups, padding, tag = _character_selection(settings.padding_groups, "padding character")
        settings = replace(settings, padding_groups=groups)
        stem += f"_before{settings.before_length}_after{settings.after_length}_{tag}"
    if settings.append_numbers:
        stem += f"_numbers{settings.number_start}-{settings.number_end}"
    if settings.append_years:
        stem += f"_years{settings.year_start}-{settings.year_end}"
    if settings.append_symbols:
        stem += "_symbols"
    for label, value in (("min", settings.min_length), ("max", settings.max_length), ("limit", settings.max_results)):
        if value is not None:
            stem += f"_{label}{value}"

    segments: list[GenerationSegment] = []
    available_count = total = size_bytes = 0
    pool_byte_sums: dict[str, int] = {}
    eligible_by_length: dict[int, tuple[tuple[str, ...], tuple[int, ...]]] = {}
    legacy_pools: tuple[str, ...] = ()
    for seed in seeds:
        pools = (
            (padding,) * settings.before_length
            + build_substitution_pools(seed, settings.include_case, settings.include_accents)
            + (padding,) * settings.after_length
        )
        if len(seeds) == 1:
            legacy_pools = pools
        base_length = len(pools)
        if base_length not in eligible_by_length:
            eligible = tuple(suffix for suffix in suffixes if (
                (settings.min_length is None or base_length + len(suffix) >= settings.min_length)
                and (settings.max_length is None or base_length + len(suffix) <= settings.max_length)
            ))
            widths = [0]
            for suffix in eligible:
                widths.append(widths[-1] + len(suffix.encode("utf-8")))
            eligible_by_length[base_length] = eligible, tuple(widths)
        eligible, suffix_widths = eligible_by_length[base_length]
        if not eligible:
            continue
        available = prod(map(len, pools)) * len(eligible)
        take = available if settings.max_results is None else min(available, max(0, settings.max_results - total))
        segment_bytes = _product_bytes(pools, eligible, take, pool_byte_sums, suffix_widths) if take else 0
        available_count += available
        total += take
        size_bytes += segment_bytes
        if size_bytes > limit:
            raise _size_error(limit)
        segments.append(GenerationSegment(seed, pools, eligible, available, take, segment_bytes))
    return GenerationPlan(
        settings, total, size_bytes, (), stem, pools=legacy_pools,
        segments=tuple(segments), available_count=available_count,
        capped=total < available_count,
    )


def _size_error(limit: int) -> ValueError:
    return ValueError(
        f"This output exceeds the {limit:,}-byte limit. Use a maximum result count, "
        "a shorter length or text, or fewer character or substitution options."
    )


def build_plan(
    settings: GenerationSettings, max_bytes: int | None = None
) -> GenerationPlan:
    """Validate active settings and estimate output without enumerating it.

    ``None`` uses a one-TiB limit. The GUI can supply the destination's free
    space instead. Inactive mode fields do not prevent generation.
    """
    if not isinstance(settings, GenerationSettings):
        raise ValueError("Generation settings are required.")
    if settings.mode not in ("combinations", "substitutions"):
        raise ValueError("Choose character combinations or word substitutions.")
    limit = DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("The output size limit must be a nonnegative number of bytes.")
    _validate_optional_limits(settings)

    if settings.mode == "substitutions":
        plan = _substitution_plan(settings, limit)
    else:
        if (
            isinstance(settings.length, bool)
            or not isinstance(settings.length, int)
            or not 1 <= settings.length <= MAX_TEXT_LENGTH
        ):
            raise ValueError(f"Generated length must be a whole number from 1 to {MAX_TEXT_LENGTH}.")
        _validate_text(settings.prefix, "Prefix")
        _validate_text(settings.suffix, "Suffix")
        groups, characters, tag = _character_selection(settings.groups)
        settings = replace(settings, groups=groups)
        final_length = settings.length + len(settings.prefix) + len(settings.suffix)
        eligible = (
            (settings.min_length is None or final_length >= settings.min_length)
            and (settings.max_length is None or final_length <= settings.max_length)
        )
        available_count = len(characters) ** settings.length if eligible else 0
        total = available_count if settings.max_results is None else min(available_count, settings.max_results)
        size_bytes = (
            _product_bytes((characters,) * settings.length, ("",), total, {}, (0, 0))
            + total * len((settings.prefix + settings.suffix).encode("utf-8"))
        ) if total else 0
        if settings.prefix and settings.suffix:
            stem = f"mask_{filename_part(settings.prefix)}_to_{filename_part(settings.suffix)}"
        elif settings.prefix:
            stem = f"mask_{filename_part(settings.prefix)}"
        elif settings.suffix:
            stem = f"mask_before_{filename_part(settings.suffix)}"
        else:
            stem = "combinations"
        stem += f"_{tag}_{settings.length}"
        for label, value in (("min", settings.min_length), ("max", settings.max_length), ("limit", settings.max_results)):
            if value is not None:
                stem += f"_{label}{value}"
        if size_bytes > limit:
            raise _size_error(limit)
        plan = GenerationPlan(
            settings, total, size_bytes, (), stem, characters,
            available_count=available_count, capped=total < available_count,
        )
    return replace(plan, samples=tuple(itertools.islice(_lines(plan), PREVIEW_LINES)))


def _safe_stem(stem: str) -> str:
    # Plans normally originate in build_plan, but never let a supplied label
    # escape the selected directory or use Windows device names.
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", str(stem)).strip("_-")[:160]
    safe = safe or "wordlist"
    if safe.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}:
        safe = "wordlist_" + safe
    return safe


def _numbered_path(directory: Path, stem: str, number: int, *, partial: bool) -> Path:
    suffix = f"_{number}" if number else ""
    ending = ".partial.txt" if partial else ".txt"
    return directory / f"{stem}{suffix}{ending}"


def _publish_partial(partial_path: Path, directory: Path, stem: str) -> Path:
    """Publish without replacing an existing path, including racing writers."""
    number = 0
    while True:
        output_path = _numbered_path(directory, stem, number, partial=False)
        try:
            if os.name == "nt":
                # Unlike POSIX rename, Windows rename refuses an existing path.
                os.rename(partial_path, output_path)
            else:
                # link is an atomic no-overwrite operation on the same volume.
                os.link(partial_path, output_path)
                partial_path.unlink()
            return output_path
        except FileExistsError:
            number += 1


def save_plan(
    plan: GenerationPlan,
    directory: Path,
    cancel: threading.Event,
    progress: Callable[[int, int], None],
) -> GenerationResult:
    """Stream LF-delimited UTF-8 output and retain cancelled/failed partials.

    Each output starts with an exclusively reserved ``.partial.txt`` name.
    Completion promotes it to an unused ``.txt`` name without overwriting.
    The destination directory must already exist.
    """
    if cancel.is_set():
        return GenerationResult(None, 0, True)

    partial_path: Path | None = None
    written = 0
    try:
        directory = Path(directory).resolve(strict=True)
        if not directory.is_dir():
            raise GenerationError("Choose an existing output folder.")
        free_bytes = shutil.disk_usage(directory).free
        if plan.size_bytes > free_bytes:
            raise GenerationError(
                f"The output needs {plan.size_bytes:,} bytes, but the folder has "
                f"only {free_bytes:,} bytes free. Choose another folder or reduce the output."
            )

        progress(0, plan.total)
        if cancel.is_set():
            return GenerationResult(None, 0, True)
        stem = _safe_stem(plan.stem)
        number = 0
        while True:
            if cancel.is_set():
                return GenerationResult(None, 0, True)
            candidate = _numbered_path(directory, stem, number, partial=True)
            try:
                output = candidate.open("x", encoding="utf-8", newline="\n", buffering=65536)
                partial_path = candidate
                break
            except FileExistsError:
                number += 1

        last_progress = time.monotonic()
        with output:
            for line in _lines(plan):
                if cancel.is_set():
                    break
                output.write(line + "\n")
                written += 1
                now = time.monotonic()
                if written == 1 or now - last_progress >= PROGRESS_INTERVAL:
                    progress(written, plan.total)
                    last_progress = now

        progress(written, plan.total)
        # A final progress callback may request cancellation too.
        if cancel.is_set():
            return GenerationResult(partial_path, written, True)
        output_path = _publish_partial(partial_path, directory, stem)
        return GenerationResult(output_path, written, False)
    except GenerationError:
        raise
    except Exception as error:
        detail = str(error) or type(error).__name__
        if partial_path is None:
            message = f"Could not create the output file: {detail}"
        else:
            message = (
                f"Generation stopped after {written:,} lines: {detail}. "
                f"Output written so far is saved in {partial_path.name}."
            )
        raise GenerationError(message, partial_path=partial_path) from error
